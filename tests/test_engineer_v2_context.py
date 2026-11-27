"""RaceFacts built from a snapshot. No network, no database, no pit decision."""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["F1_RADIO_PLANNER"] = "rules"
os.environ["F1_PG_ENABLED"] = "0"

from telemetry.engineer_v2.context import RaceContextBuilder, frame_inputs, load_mock_session
from telemetry.engineer_v2.contract import SOURCE_GAP_TREND, SOURCE_PACE_DELTA

BACKEND = Path(__file__).resolve().parents[1]
PACKAGE = BACKEND / "telemetry" / "engineer_v2"
PLAYER_LAP_MS = 79131
AHEAD_LAP_MS = 77693
BEHIND_LAP_MS = 77915

_BANNED_IMPORTS = (
    "telemetry.pit_window",
    "telemetry.strategy_sim",
    "telemetry.decision_engine",
    "telemetry.pg_sink",
    "telemetry.analytics_db",
    "psycopg",
    "psycopg2",
    "sqlalchemy",
    "mysql",
    "MySQLdb",
    "openai",
    "elevenlabs",
    "urllib.request",
    "urllib.error",
    "requests",
    "httpx",
    "http.client",
    "socket",
)

# HTTP client imports are banned in the offline conversation stack. Only the named
# live-integration modules may import them (package 2 OpenAI provider, PR #39).
_NETWORK_BANNED = frozenset(
    {
        "openai",
        "elevenlabs",
        "urllib.request",
        "urllib.error",
        "requests",
        "httpx",
        "http.client",
        "socket",
    }
)
_NETWORK_IMPORT_ALLOWLIST = frozenset(
    {
        "llm_openai.py",
    }
)
# Offline E0 replay eval (scripts-driven); not on the live turn path.
_STRATEGY_SIM_ALLOWLIST = frozenset(
    {
        "e0_forecast_eval.py",
        "tools_registry.py",  # plan_for_pit lazy-imports strategy_sim behind a tool handler
    }
)
_DECISION_STRATEGY_DB_BANNED = frozenset(
    {
        "telemetry.pit_window",
        "telemetry.strategy_sim",
        "telemetry.decision_engine",
        "telemetry.pg_sink",
        "telemetry.analytics_db",
        "psycopg",
        "psycopg2",
        "sqlalchemy",
        "mysql",
        "MySQLdb",
    }
)
_OFFLINE_CORE_MODULES = frozenset(
    {
        "conversation.py",
        "llm.py",
        "context.py",
        "contract.py",
        "cli.py",
        "tts_log.py",
        "__init__.py",
    }
)


def _import_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def _hits_banned(modules: set[str], banned: frozenset[str]) -> list[str]:
    found: list[str] = []
    for module in modules:
        for name in banned:
            if module == name or module.startswith(name + "."):
                found.append(module)
                break
    return found


def _frames():
    return load_mock_session()["frames"]


def _build(index, previous=None):
    telemetry, brief, shadow = frame_inputs(_frames()[index])
    return RaceContextBuilder().build(telemetry, brief, shadow, previous)


class RaceFactsTests(unittest.TestCase):
    def test_missing_telemetry_is_unknown(self) -> None:
        facts = RaceContextBuilder().build({}, {})
        self.assertIsNone(facts.position)
        self.assertIsNone(facts.gap_ahead_s)
        self.assertIsNone(facts.gap_behind_s)
        self.assertIsNone(facts.ers_pct)
        self.assertIsNone(facts.penalties)
        self.assertIsNone(facts.warnings)
        self.assertIsNone(facts.fuel_surplus_laps)
        self.assertIsNone(facts.weather)
        self.assertIsNone(facts.action)
        self.assertFalse(facts.decision_fresh)
        for name in (
            "position",
            "gap_ahead_s",
            "gap_behind_s",
            "ers_pct",
            "penalties",
            "warnings",
            "fuel_surplus_laps",
            "weather",
            "action",
            "tyre_compound",
            "damage",
        ):
            self.assertIn(name, facts.unknown, name)
        self.assertEqual(facts.intro_allowed_facts, ())

    def test_stale_decision_is_hidden(self) -> None:
        telemetry, brief, shadow = frame_inputs(_frames()[2])
        stale = dict(brief)
        stale["updated_utc"] = (datetime.now(timezone.utc) - timedelta(minutes=10)).strftime(
            "%Y-%m-%dT%H:%M:%S+00:00"
        )
        facts = RaceContextBuilder().build(telemetry, stale, shadow)
        self.assertFalse(facts.decision_fresh)
        self.assertIsNone(facts.action)
        self.assertIsNone(facts.reason)
        self.assertIsNone(facts.box_source)
        self.assertIsNone(facts.pit_window)
        self.assertIsNone(facts.target_lap)
        self.assertIsNone(facts.call_reason)
        self.assertIsNone(facts.radio_action)
        self.assertIsNone(facts.completed_lap)
        self.assertGreater(facts.decision_age_s, 180)
        self.assertIn("action", facts.unknown)
        self.assertIn("pit_window", facts.unknown)
        blob = json.dumps(facts.public())
        self.assertNotIn("STAY_OUT", blob)
        self.assertNotIn("Staying out", blob)
        self.assertNotIn("phase5_strategy_sim", blob)
        self.assertEqual(facts.position.value, 6)
        self.assertEqual(facts.gap_ahead_s.value, 2.5)

    def test_sentinel_stale_token_is_hidden(self) -> None:
        telemetry, brief, shadow = frame_inputs(_frames()[2])
        stale = dict(brief)
        stale["updated_utc"] = "stale"
        facts = RaceContextBuilder().build(telemetry, stale, shadow)
        self.assertFalse(facts.decision_fresh)
        self.assertIsNone(facts.action)
        self.assertIsNone(facts.pit_window)

    def test_pre_udp_identity_is_empty(self) -> None:
        facts = _build(0)
        self.assertIsNone(facts.session_uid)
        self.assertEqual(facts.lifecycle_phase, "idle")
        self.assertFalse(facts.bound_to_session)
        self.assertIsNone(facts.track_id)
        self.assertIsNone(facts.track_name)
        self.assertEqual(facts.intro_allowed_facts, ())
        self.assertIn("session_uid", facts.unknown)
        self.assertIn("track_name", facts.unknown)
        self.assertNotIn("Catalunya", json.dumps(facts.public()))

    def test_manual_circuit_allows_only_the_circuit_name(self) -> None:
        facts = _build(1)
        self.assertEqual(facts.lifecycle_phase, "pre_race_provisional")
        self.assertFalse(facts.bound_to_session)
        self.assertIsNone(facts.session_uid)
        self.assertEqual(facts.track_id, 4)
        self.assertEqual(facts.track_name, "Catalunya")
        self.assertEqual(facts.intro_allowed_facts, ("track_name",))
        self.assertIsNone(facts.weather)
        self.assertIsNone(facts.position)
        self.assertIsNone(facts.fuel_surplus_laps)
        self.assertIsNone(facts.action)
        self.assertFalse(facts.decision_fresh)
        for name in ("weather", "position", "action", "fuel_surplus_laps", "ers_pct", "penalties"):
            self.assertIn(name, facts.unknown, name)

    def test_track_id_without_a_name_does_not_invent_a_circuit(self) -> None:
        telemetry = {
            "session_lifecycle": {
                "phase": "pre_race_provisional",
                "user_choice": {"track_id": 4, "source": "manual"},
            }
        }
        facts = RaceContextBuilder().build(telemetry, {})
        self.assertEqual(facts.track_id, 4)
        self.assertIsNone(facts.track_name)
        self.assertEqual(facts.intro_allowed_facts, ())
        self.assertNotIn("Catalunya", json.dumps(facts.public()))

    def test_pace_delta_uses_last_lap_times(self) -> None:
        facts = _build(2)
        self.assertEqual(facts.session_uid, "-7110261100000000001")
        self.assertTrue(facts.bound_to_session)
        self.assertEqual(facts.track_name, "Catalunya")
        self.assertEqual(facts.position.value, 6)
        self.assertEqual(facts.position.source, "observed_udp")
        self.assertEqual(facts.gap_ahead_s.value, 2.5)
        self.assertEqual(facts.gap_ahead_s.unit, "s")
        self.assertEqual(facts.gap_behind_s.value, 2.0)
        self.assertEqual(facts.live_lap.value, 19)
        self.assertEqual(facts.completed_lap.value, 18)
        self.assertEqual(facts.completed_lap.source, "phase5_brief")
        self.assertEqual(facts.total_laps.value, 66)
        self.assertEqual(facts.tyre_compound.value, "medium")
        self.assertEqual(facts.tyre_wear.value, 27.5)
        self.assertEqual(facts.tyre_age.value, 12)
        self.assertEqual(facts.fuel_surplus_laps.value, 18.4)
        self.assertEqual(facts.ers_pct.value, 62.0)
        self.assertEqual(facts.ers_pct.unit, "pct")
        self.assertEqual(facts.ers_pct.source, "live_udp")
        self.assertEqual(facts.penalties.value, 0)
        self.assertEqual(facts.warnings.value, 0)
        self.assertEqual(facts.damage.value["front_wing_damage"], 0)
        self.assertEqual(facts.weather.value["condition"], "Clear")
        self.assertEqual(facts.safety_car.value, "none")
        self.assertTrue(facts.decision_fresh)
        self.assertLess(facts.decision_age_s, 180)
        self.assertEqual(facts.action, "STAY_OUT")
        self.assertEqual(facts.box_source, "phase5_strategy_sim")
        self.assertEqual(facts.call_reason, "in_or_before_window")
        self.assertEqual(facts.target_lap, 28)
        self.assertEqual(facts.pit_window["first_lap"], 26)
        self.assertEqual(facts.pit_window["last_lap"], 32)
        self.assertEqual(facts.radio_action, "STAY_OUT")
        self.assertEqual(facts.player_last_lap_ms.value, PLAYER_LAP_MS)
        behind = facts.car_behind
        self.assertEqual(behind.name, "Car Behind")
        self.assertEqual(behind.position, 7)
        self.assertEqual(behind.last_lap_ms.value, BEHIND_LAP_MS)
        self.assertEqual(behind.pace_delta_per_lap_ms.value, BEHIND_LAP_MS - PLAYER_LAP_MS)
        self.assertEqual(behind.pace_delta_per_lap_ms.source, SOURCE_PACE_DELTA)
        self.assertEqual(behind.pace_delta_per_lap_ms.unit, "ms")
        ahead = facts.car_ahead
        self.assertEqual(ahead.name, "Car Ahead")
        self.assertEqual(ahead.last_lap_ms.value, AHEAD_LAP_MS)
        self.assertEqual(ahead.pace_delta_per_lap_ms.value, AHEAD_LAP_MS - PLAYER_LAP_MS)
        self.assertEqual(ahead.pace_delta_per_lap_ms.source, SOURCE_PACE_DELTA)
        self.assertIn("track_name", facts.intro_allowed_facts)
        self.assertNotIn("action", facts.unknown)
        self.assertNotIn("ers_pct", facts.unknown)
        self.assertNotIn("penalties", facts.unknown)

    def test_gap_trend_from_the_previous_facts(self) -> None:
        earlier = _build(2)
        later = _build(3, previous=earlier)
        self.assertEqual(later.gap_ahead_s.value, 1.5)
        self.assertEqual(later.gap_behind_s.value, 2.0)
        self.assertEqual(later.gap_ahead_trend_s.value, -1.0)
        self.assertEqual(later.gap_ahead_trend_s.source, SOURCE_GAP_TREND)
        self.assertEqual(later.gap_behind_trend_s.value, 0.0)
        self.assertEqual(later.gap_behind_trend_s.source, SOURCE_GAP_TREND)
        self.assertEqual(later.safety_car.value, "sc")
        self.assertEqual(later.safety_car.source, "live_udp")
        self.assertEqual(later.car_behind.pace_delta_per_lap_ms.value, BEHIND_LAP_MS - PLAYER_LAP_MS)
        self.assertIsNone(earlier.gap_ahead_trend_s)
        self.assertNotIn("gap_ahead_trend_s", earlier.unknown)

    def test_stale_progress_hides_gaps_and_penalties(self) -> None:
        telemetry, brief, shadow = frame_inputs(_frames()[2])
        telemetry = json.loads(json.dumps(telemetry))
        telemetry["cars_progress_session_time"] = telemetry["session_time"] - 30
        facts = RaceContextBuilder().build(telemetry, brief, shadow)
        self.assertIsNone(facts.position)
        self.assertIsNone(facts.gap_ahead_s)
        self.assertIsNone(facts.gap_behind_s)
        self.assertIsNone(facts.penalties)
        self.assertIsNone(facts.warnings)
        self.assertIn("position", facts.unknown)
        self.assertIn("gap_ahead_s", facts.unknown)
        self.assertIn("penalties", facts.unknown)
        self.assertEqual(facts.action, "STAY_OUT")
        self.assertEqual(facts.ers_pct.value, 62.0)

    def test_zero_fuel_is_not_an_empty_tank(self) -> None:
        telemetry, brief, shadow = frame_inputs(_frames()[2])
        telemetry = json.loads(json.dumps(telemetry))
        telemetry["fuel"]["remaining_laps"] = 0
        facts = RaceContextBuilder().build(telemetry, brief, shadow)
        self.assertIsNone(facts.fuel_surplus_laps)
        self.assertIn("fuel_surplus_laps", facts.unknown)

    def test_estimated_gap_is_not_quoted(self) -> None:
        telemetry, brief, _shadow = frame_inputs(_frames()[2])
        telemetry = json.loads(json.dumps(telemetry))
        for row in telemetry["cars_progress"]:
            row["delta_source"] = "estimated_from_distance"
            row["position_source"] = "estimated_from_distance"
        facts = RaceContextBuilder().build(telemetry, brief)
        self.assertIsNone(facts.position)
        self.assertIsNone(facts.gap_ahead_s)
        self.assertIsNone(facts.gap_behind_s)
        self.assertIn("position", facts.unknown)
        self.assertIn("gap_ahead_s", facts.unknown)
        public = facts.public()
        for name in ("gap_ahead_s", "gap_behind_s", "position"):
            self.assertIsNone(public.get(name), name)
        gap_blob = json.dumps(
            {name: public.get(name) for name in ("gap_ahead_s", "gap_behind_s", "position")}
        )
        self.assertNotIn("2.5", gap_blob)
        self.assertNotIn("2500", gap_blob)

    def test_fixture_is_labelled_synthetic(self) -> None:
        data = load_mock_session()
        self.assertTrue(data["synthetic"])
        self.assertIn("SYNTHETIC MOCK DATA", data["label"])
        self.assertEqual([frame["id"] for frame in data["frames"]], [
            "pre_udp",
            "manual_confirm",
            "green_p6_gap_2_5",
            "safety_car_gap_1_5",
        ])
        self.assertEqual(data["frames"][3]["feed"], {"kind": "track", "importance": 5, "text": "Safety car"})
        self.assertEqual(data["frames"][2]["telemetry"]["cars_progress"][1]["delta_to_car_in_front_ms"], 2500)
        self.assertEqual(data["frames"][3]["telemetry"]["cars_progress"][1]["delta_to_car_in_front_ms"], 1500)
        self.assertNotIn("replay", json.dumps(data["schema"]))

    def test_import_graph_has_no_decision_network_or_database(self) -> None:
        banned_all = set(_BANNED_IMPORTS)
        for path in PACKAGE.rglob("*.py"):
            modules = _import_modules(path)
            if path.name in _NETWORK_IMPORT_ALLOWLIST:
                hits = _hits_banned(modules, _DECISION_STRATEGY_DB_BANNED)
                self.assertEqual(hits, [], f"{path.name} must not import decision/db modules: {hits}")
                continue
            if path.name in _STRATEGY_SIM_ALLOWLIST:
                continue
            for module in modules:
                for name in banned_all:
                    self.assertFalse(
                        module == name or module.startswith(name + "."),
                        f"{path.name} imports {module}",
                    )
        for name in sorted(_OFFLINE_CORE_MODULES):
            path = PACKAGE / name
            if not path.is_file():
                continue
            hits = _hits_banned(_import_modules(path), _NETWORK_BANNED)
            self.assertEqual(hits, [], f"{name} must stay offline (no network imports): {hits}")
        llm_openai = PACKAGE / "llm_openai.py"
        self.assertTrue(llm_openai.is_file(), "llm_openai.py is the only allowlisted network module")
        openai_imports = _import_modules(llm_openai)
        self.assertTrue(
            _hits_banned(openai_imports, _NETWORK_BANNED),
            "llm_openai.py must import a network client for Chat Completions",
        )
        self.assertEqual(
            _hits_banned(openai_imports, _DECISION_STRATEGY_DB_BANNED),
            [],
        )
        env = dict(os.environ)
        env["F1_RADIO_PLANNER"] = "rules"
        env["F1_PG_ENABLED"] = "0"
        script = (
            "import json, sys\n"
            "from telemetry.engineer_v2.context import RaceContextBuilder\n"
            "RaceContextBuilder().build({}, {})\n"
            "banned = " + repr(_BANNED_IMPORTS) + "\n"
            "loaded = [name for name in banned if name in sys.modules or any(key == name or key.startswith(name + '.') for key in sys.modules)]\n"
            "json.dump(loaded, sys.stdout)\n"
        )
        completed = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(BACKEND),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        loaded = json.loads(completed.stdout or "[]")
        self.assertEqual(loaded, [], loaded)

    def test_source_does_not_call_a_decision(self) -> None:
        tree = ast.parse((PACKAGE / "context.py").read_text(encoding="utf-8"))
        banned_calls = {("pit_window", "decide"), ("strategy_sim", "simulate"), ("decision_engine", "decide")}
        found = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            owner = node.func.value
            if isinstance(owner, ast.Name) and (owner.id, node.func.attr) in banned_calls:
                found.append(f"{owner.id}.{node.func.attr}")
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
