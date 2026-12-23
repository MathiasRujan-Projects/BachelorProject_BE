"""Phase 8 shadow and Phase 10 pre-race boundaries.

These checks stay on the read path. They do not change a pit call, and they
do not rewrite the session-identity rule used when no UDP session is present.

Shadow file bytes that are not valid UTF-8 still raise in
``load_shadow_row`` (``telemetry/voice_talkback/context.py``). That loader is
outside this task, so the shadow-file cases here use well-formed text.
"""
from __future__ import annotations

import ast
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from telemetry.prerace_strategy import _read_snapshot, build_prerace, handoff, load_snapshot, save_snapshot
from telemetry.strategy_model import StrategyPrior
from telemetry.strategy_sim import COMPOUND_CHANGE_NOT_REQUIRED
from telemetry.voice_talkback.context import RaceContext, build_context, load_shadow_row
from telemetry.voice_talkback.query import answer
from telemetry.voice_talkback.v2.orchestrator import answer_v2
from telemetry.voice_talkback.v2.tools import (
    collect_tools,
    prerace_strategy_snapshot,
    shadow_strategy_evidence,
)

ROOT = Path(__file__).resolve().parents[1]
OPERATIONAL = (
    ROOT / "telemetry" / "decision_engine.py",
    ROOT / "telemetry" / "strategy_model.py",
    ROOT / "telemetry" / "strategy_sim.py",
)
FORBIDDEN_MODULES = frozenset(
    {
        "telemetry.shadow_strategy_worker",
        "telemetry.shadow_undercut",
        "telemetry.shadow_undercut_eval",
        "telemetry.opponent_strategy_shadow",
        "telemetry.pit_rejoin_shadow",
        "telemetry.weather_strategy_shadow",
        "telemetry.strategy_planner",
        "telemetry.strategy_snapshot",
        "telemetry.prerace_strategy",
    }
)
FORBIDDEN_TEXT = (
    "shadow_strategy",
    "shadow_undercut",
    "opponent_strategy_shadow",
    "pit_rejoin_shadow",
    "weather_strategy_shadow",
    "strategy_planner",
    "prerace_snapshot",
    "load_snapshot",
    "build_prerace",
    "save_snapshot",
)
FORBIDDEN_CALLS = frozenset(
    {
        "save_snapshot",
        "search_plans",
        "build_prerace",
        "decide",
        "handoff",
        "write_text",
        "write_bytes",
        "mkdir",
        "trace_live",
    }
)


def _ctx(**kwargs) -> RaceContext:
    defaults = {
        "session_uid": "42",
        "action": "STAY_OUT",
        "decision_fresh": True,
        "completed_lap": 10,
        "live_lap": 11,
        "shadow_state": "missing",
        "strategy": {"available": True, "call": "STAY_OUT", "plan": "one stop", "call_reason": "pace"},
    }
    defaults.update(kwargs)
    return RaceContext(**defaults)


def _envelope(session_uid: object = "42", **current_updates: object) -> dict:
    current = {
        "status": "ready",
        "version": "phase10_prerace_v1",
        "time_basis": "anchor",
        "generated_utc": "2024-06-01 12:00:00 UTC",
        "operational_promoted": False,
        "margin_to_next_ms": 1500.0,
        "tied": False,
        "session": {"session_uid": session_uid},
        "recommended": {"stops": 1, "pit_laps": [20], "compounds": ["SOFT"]},
    }
    current.update(current_updates)
    return {"original": current, "current": current, "game_plans": [], "evolution": []}


def _dump(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _bind(path: Path):
    return patch("telemetry.prerace_strategy.snapshot_path", return_value=path)


def _assert_not_operational(test: unittest.TestCase, report) -> None:
    test.assertFalse({"action", "call", "call_reason"} & set(report.result))
    test.assertNotIn(report.result.get("action"), ("BOX", "STAY_OUT"))
    test.assertNotEqual(report.result.get("call"), "BOX")
    test.assertNotEqual(report.result.get("call"), "STAY_OUT")


class OperationalDependencyTests(unittest.TestCase):
    """decision_engine, strategy_model, and strategy_sim stay off shadow and pre-race outputs."""

    def test_operational_modules_do_not_import_shadow_or_prerace_outputs(self) -> None:
        for path in OPERATIONAL:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name, FORBIDDEN_MODULES, path.name)
                        self.assertFalse(alias.name.startswith("telemetry.shadow_"), path.name)
                elif isinstance(node, ast.ImportFrom):
                    module = node.module or ""
                    imported = [alias.name for alias in node.names]
                    if module == "telemetry.prerace_strategy" and path.name == "strategy_sim.py":
                        self.assertEqual(imported, ["describe_stints"])
                        continue
                    self.assertNotIn(module, FORBIDDEN_MODULES, f"{path.name} imports {module}")
                    self.assertFalse(module.startswith("telemetry.shadow_"), path.name)
            for text in FORBIDDEN_TEXT:
                self.assertNotIn(text, source, f"{path.name} references {text}")
            if path.name == "strategy_sim.py":
                self.assertEqual(source.count("prerace_strategy"), 1)
                self.assertIn("from telemetry.prerace_strategy import describe_stints", source)
            else:
                self.assertNotIn("prerace_strategy", source)
                self.assertNotIn("describe_stints", source)

    def test_describe_stints_is_only_used_to_format_a_brief(self) -> None:
        """The one prerace import formats lap ranges. It does not choose BOX or STAY_OUT."""
        source = (ROOT / "telemetry" / "strategy_sim.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        users = []
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef):
                continue
            for child in ast.walk(node):
                if isinstance(child, ast.Name) and child.id == "describe_stints":
                    users.append(node.name)
                elif isinstance(child, ast.ImportFrom) and any(alias.name == "describe_stints" for alias in child.names):
                    users.append(node.name)
        self.assertEqual(set(users), {"brief_strategy"})

    def test_tool_adapters_only_read_the_snapshot_helper(self) -> None:
        source = (ROOT / "telemetry" / "voice_talkback" / "v2" / "tools.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        modules = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.append(node.module)
                if node.module == "telemetry.prerace_strategy":
                    self.assertEqual([alias.name for alias in node.names], ["load_snapshot"])
        for name in modules:
            self.assertNotIn("decision_engine", name)
            self.assertNotIn("strategy_model", name)
            self.assertNotIn("strategy_sim", name)
            self.assertNotIn("strategy_planner", name)
            self.assertFalse(name.startswith("telemetry.shadow_"))
        functions = {
            node.name: node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name in {"shadow_strategy_evidence", "prerace_strategy_snapshot"}
        }
        self.assertEqual(set(functions), {"shadow_strategy_evidence", "prerace_strategy_snapshot"})
        for name, fn in functions.items():
            calls = set()
            for node in ast.walk(fn):
                if isinstance(node, ast.Call):
                    func = node.func
                    if isinstance(func, ast.Name):
                        calls.add(func.id)
                    elif isinstance(func, ast.Attribute):
                        calls.add(func.attr)
            self.assertTrue(calls.isdisjoint(FORBIDDEN_CALLS), f"{name} calls {calls & FORBIDDEN_CALLS}")
        shadow_calls = set()
        for node in ast.walk(functions["shadow_strategy_evidence"]):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                shadow_calls.add(node.func.id)
        self.assertNotIn("load_snapshot", shadow_calls)


class SnapshotLoadTests(unittest.TestCase):
    def test_a_stable_valid_file_round_trips(self) -> None:
        payload = _envelope(track_name="São Paulo")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "prerace_snapshot.json"
            _dump(path, payload)
            loaded = load_snapshot(path=path)
            self.assertEqual(loaded, payload)
            self.assertEqual(loaded, json.loads(path.read_text(encoding="utf-8")))
            self.assertEqual(loaded, _read_snapshot(path))
            crlf = path.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8")
            path.write_bytes(crlf)
            self.assertEqual(load_snapshot(path=path), payload)
            self.assertEqual(load_snapshot(path=path), _read_snapshot(path))

    def test_save_snapshot_then_load_snapshot_keeps_the_first_plan(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "prerace_snapshot.json"
            first = save_snapshot(
                {"session": {"session_uid": "7"}, "recommended": {"stops": 1}, "generated_utc": "t1"},
                path=path,
            )
            second = save_snapshot(
                {"session": {"session_uid": "7"}, "recommended": {"stops": 2}, "generated_utc": "t2"},
                path=path,
            )
            loaded = load_snapshot(path=path)
            self.assertEqual(loaded, second)
            self.assertEqual(loaded["original"]["recommended"]["stops"], 1)
            self.assertEqual(loaded["current"]["recommended"]["stops"], 2)
            self.assertEqual(first["original"]["recommended"]["stops"], 1)

    def test_missing_directory_and_non_objects_return_empty(self) -> None:
        self.assertEqual(load_snapshot(path=Path("/tmp/does-not-exist-w2-t5-prerace.json")), {})
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(load_snapshot(path=Path(folder)), {})
            path = Path(folder) / "prerace_snapshot.json"
            for raw in ("", "   \n", "null", "[]", "1", '"x"', "true", '{"current": {"status": "ready"'):
                path.write_text(raw, encoding="utf-8")
                self.assertEqual(load_snapshot(path=path), {}, raw)

    def test_invalid_utf8_returns_empty_instead_of_raising(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "prerace_snapshot.json"
            path.write_bytes(b'{"track": "S\xffo Paulo", "current": {"status": "ready"')
            self.assertEqual(load_snapshot(path=path), {})

    def test_a_read_that_spans_two_documents_returns_empty(self) -> None:
        first = json.dumps(_envelope("1")).encode("utf-8")
        second = json.dumps(_envelope("2", recommended={"stops": 2, "pit_laps": [15, 40], "compounds": ["HARD"]})).encode("utf-8")
        seen = {"n": 0}

        def read_bytes(self, *args, **kwargs):
            raw = first if seen["n"] == 0 else second
            seen["n"] += 1
            return raw

        with patch.object(Path, "read_bytes", read_bytes):
            loaded = load_snapshot(path=Path("unused-snapshot.json"))
        self.assertEqual(loaded, {})
        self.assertGreaterEqual(seen["n"], 2)

    def test_concurrent_replace_never_crashes_or_returns_a_partial_document(self) -> None:
        first = _envelope("1", track_name="México")
        second = _envelope(
            "2",
            track_name="São Paulo",
            recommended={"stops": 2, "pit_laps": [15, 40], "compounds": ["MEDIUM", "HARD"]},
        )
        accepted = (first, second, {})
        errors: list[str] = []
        partial: list[object] = []
        stop = threading.Event()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "prerace_snapshot.json"
            _dump(path, first)

            def reader() -> None:
                while not stop.is_set():
                    try:
                        data = load_snapshot(path=path)
                    except Exception as exc:
                        errors.append(type(exc).__name__)
                        continue
                    if data not in accepted:
                        partial.append(data)

            threads = [threading.Thread(target=reader) for _ in range(4)]
            for thread in threads:
                thread.start()
            for index in range(40):
                _dump(path, first if index % 2 == 0 else second)
            stop.set()
            for thread in threads:
                thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(partial, [])

    def test_concurrent_save_snapshot_returns_only_complete_envelopes(self) -> None:
        doc_one = {"session": {"session_uid": "1", "track_name": "México"}, "recommended": {"stops": 1}, "generated_utc": "t1", "operational_promoted": False}
        doc_two = {"session": {"session_uid": "2", "track_name": "São Paulo"}, "recommended": {"stops": 2}, "generated_utc": "t2", "operational_promoted": False}
        errors: list[str] = []
        bad: list[object] = []
        stop = threading.Event()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "prerace_snapshot.json"
            save_snapshot(doc_one, path=path)

            def reader() -> None:
                while not stop.is_set():
                    try:
                        data = load_snapshot(path=path)
                    except Exception as exc:
                        errors.append(type(exc).__name__)
                        continue
                    current = data.get("current") if isinstance(data, dict) else None
                    original = data.get("original") if isinstance(data, dict) else None
                    recommended = current.get("recommended") if isinstance(current, dict) else None
                    session = current.get("session") if isinstance(current, dict) else None
                    intact = (
                        isinstance(original, dict)
                        and isinstance(recommended, dict)
                        and isinstance(session, dict)
                        and "game_plans" in data
                        and "evolution" in data
                        and session.get("session_uid") in ("1", "2")
                        and recommended.get("stops") in (1, 2)
                        and current.get("operational_promoted") is False
                    )
                    if not intact:
                        bad.append(data)

            threads = [threading.Thread(target=reader) for _ in range(3)]
            for thread in threads:
                thread.start()
            for index in range(20):
                save_snapshot(doc_one if index % 2 == 0 else doc_two, path=path)
            stop.set()
            for thread in threads:
                thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(bad, [])


class PreraceAdapterBoundaryTests(unittest.TestCase):
    def _read(self, path: Path, **ctx: object):
        with _bind(path):
            return prerace_strategy_snapshot(_ctx(**ctx))

    def test_real_missing_corrupt_and_partial_files_are_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            missing = Path(folder) / "absent.json"
            report = self._read(missing)
            self.assertFalse(report.available)
            self.assertEqual(report.source, "missing")
            _assert_not_operational(self, report)

            path = Path(folder) / "prerace_snapshot.json"
            before = b'{"track": "M\xffexico"'
            path.write_bytes(before)
            report = self._read(path)
            self.assertFalse(report.available)
            self.assertEqual(report.source, "missing")
            self.assertEqual(path.read_bytes(), before)

            path.write_text('{"current": {"status": "ready", "recommended": {"stops": 1}', encoding="utf-8")
            report = self._read(path)
            self.assertFalse(report.available)
            self.assertEqual(report.source, "missing")

            for raw in ("null", "[]", "1", '"plan"'):
                path.write_text(raw, encoding="utf-8")
                report = self._read(path)
                self.assertFalse(report.available, raw)
                self.assertEqual(report.source, "missing")

    def test_wrong_types_and_missing_keys_do_not_raise_or_promote(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "prerace_snapshot.json"
            _dump(path, {"current": ["ready"], "extra": 1})
            report = self._read(path)
            self.assertFalse(report.available)
            self.assertEqual(report.source, "missing")

            _dump(path, {"current": {"status": "ready", "session": {"session_uid": "42"}, "recommended": "BOX"}})
            report = self._read(path)
            self.assertFalse(report.available)
            self.assertNotIn("BOX", json.dumps(report.result))

            _dump(
                path,
                {
                    "current": {
                        "status": "ready",
                        "operational_promoted": True,
                        "session": ["not-a-session"],
                        "recommended": {"stops": 1, "pit_laps": [20], "compounds": ["SOFT"]},
                    }
                },
            )
            report = self._read(path)
            self.assertFalse(report.available)
            self.assertEqual(report.source, "identity_unverified")

            _dump(
                path,
                {
                    "current": {
                        "status": "ready",
                        "operational_promoted": True,
                        "session": {"session_uid": "42"},
                        "recommended": {"stops": "BOX", "pit_laps": "now"},
                    }
                },
            )
            ctx = _ctx(action="STAY_OUT")
            with _bind(path):
                report = prerace_strategy_snapshot(ctx)
            self.assertTrue(report.available)
            self.assertFalse(report.result["operational_promoted"])
            self.assertEqual(report.result["recommended_stops"], "BOX")
            self.assertEqual(report.result["recommended_pit_laps"], "now")
            self.assertNotIn("action", report.result)
            self.assertEqual(ctx.action, "STAY_OUT")
            spoken = answer("SHOULD_BOX", ctx)
            self.assertEqual(spoken.text, "Stay out.")
            self.assertEqual(spoken.authority, "operational")
            self.assertNotIn("Box", spoken.text)

            _dump(
                path,
                {"current": {"status": "ready", "session": {"session_uid": "42"}, "recommended": {"stops": 1}}},
            )
            report = self._read(path)
            self.assertTrue(report.available)
            self.assertFalse(report.result["operational_promoted"])
            self.assertEqual(report.result["recommended_stops"], 1)
            self.assertIsNone(report.result["recommended_pit_laps"])
            self.assertIsNone(report.result["recommended_compounds"])
            _assert_not_operational(self, report)

    def test_current_identity_rule_matches_uid_key_and_rejects_other_sessions(self) -> None:
        """Pre-race identity is the current uid_key comparison. This does not redesign it."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "prerace_snapshot.json"
            unsigned = (1 << 64) - 5
            cases = (
                ("42", "42", True, "phase10_prerace"),
                (42, "42", True, "phase10_prerace"),
                ("042", "42", True, "phase10_prerace"),
                (" 42 ", 42, True, "phase10_prerace"),
                (unsigned, -5, True, "phase10_prerace"),
                ("42.0", "42", False, "other_session"),
                ("99", "42", False, "other_session"),
                ("42", None, False, "identity_unverified"),
                ("42", "", False, "identity_unverified"),
                ("42", "0", False, "identity_unverified"),
                ("42", 0, False, "identity_unverified"),
                (None, "42", False, "identity_unverified"),
                ("", "42", False, "identity_unverified"),
                ("0", "0", False, "identity_unverified"),
                (0, 0, False, "identity_unverified"),
            )
            for stored, context_uid, available, source in cases:
                _dump(path, _envelope(stored))
                before = path.read_bytes()
                report = self._read(path, session_uid=context_uid)
                self.assertEqual(report.available, available, (stored, context_uid))
                self.assertEqual(report.source, source, (stored, context_uid))
                self.assertEqual(path.read_bytes(), before)
                if available:
                    self.assertFalse(report.result["operational_promoted"])
                    self.assertNotIn("action", report.result)
                else:
                    self.assertNotIn("recommended_stops", report.result)

    def test_missing_circuit_does_not_block_a_matching_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "prerace_snapshot.json"
            payload = _envelope("42")
            self.assertNotIn("track_id", payload["current"]["session"])
            self.assertNotIn("track_name", payload["current"]["session"])
            self.assertNotIn("session_type", payload["current"]["session"])
            _dump(path, payload)
            report = self._read(path)
            self.assertTrue(report.available)
            self.assertFalse(report.result["operational_promoted"])
            self.assertNotIn("track_name", report.result)
            _assert_not_operational(self, report)

    def test_stored_promotion_flag_cannot_come_through(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "prerace_snapshot.json"
            payload = _envelope("42", operational_promoted=True, status="ready")
            _dump(path, payload)
            report = self._read(path)
            self.assertTrue(report.available)
            self.assertFalse(report.result["operational_promoted"])
            self.assertTrue(load_snapshot(path=path)["current"]["operational_promoted"])


class ProvisionalIdentityPathTests(unittest.TestCase):
    """The provisional identity from the merged baseline, exercised through the real snapshot file.

    The rule is unchanged: a pre-race circuit match is evidence only, a different
    circuit is not that match, and a confirmed live session still needs the
    session uid. ``operational_promoted`` stays false on every path.
    """

    def _write(self, path: Path, session_uid: object, track_id: object, *, promoted: bool = True) -> None:
        _dump(
            path,
            _envelope(
                session_uid,
                operational_promoted=promoted,
                session={"session_uid": session_uid, "track_id": track_id},
            ),
        )

    def _read(self, path: Path, **ctx: object):
        with _bind(path):
            return prerace_strategy_snapshot(_ctx(**ctx))

    def test_provisional_track_match_is_not_a_pit_call(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "prerace_snapshot.json"
            self._write(path, None, 19)
            before = path.read_bytes()
            report = self._read(
                path,
                session_uid=None,
                lifecycle_phase="pre_race_provisional",
                lifecycle_provisional=True,
                provisional_track_id=19,
                bound_to_session=False,
            )
            self.assertTrue(report.available)
            self.assertEqual(report.source, "phase10_prerace")
            self.assertEqual(report.result["identity"], "provisional_track_match")
            self.assertFalse(report.result["bound_to_session"])
            self.assertFalse(report.result["operational_promoted"])
            self.assertEqual(report.result["track_id"], 19)
            self.assertEqual(report.result["recommended_stops"], 1)
            self.assertNotIn("action", report.result)
            self.assertEqual(path.read_bytes(), before)
            spoken = answer("SHOULD_BOX", _ctx(action="STAY_OUT"))
            self.assertEqual(spoken.text, "Stay out.")
            self.assertEqual(spoken.authority, "operational")

    def test_a_different_provisional_track_is_not_a_match(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "prerace_snapshot.json"
            self._write(path, None, 19)
            report = self._read(
                path,
                session_uid=None,
                lifecycle_phase="pre_race_provisional",
                lifecycle_provisional=True,
                provisional_track_id=17,
                bound_to_session=False,
            )
            self.assertFalse(report.available)
            self.assertEqual(report.source, "identity_unverified")
            self.assertNotEqual(report.result.get("identity"), "provisional_track_match")
            self.assertFalse(report.result["bound_to_session"])
            self.assertFalse(report.result["operational_promoted"])
            self.assertNotIn("recommended_stops", report.result)

            self._write(path, "race-old", 19)
            report = self._read(
                path,
                session_uid="race-new",
                lifecycle_phase="pre_race_provisional",
                provisional_track_id=19,
                bound_to_session=False,
            )
            self.assertFalse(report.available)
            self.assertEqual(report.source, "other_session")
            self.assertFalse(report.result["operational_promoted"])
            self.assertFalse(report.result["bound_to_session"])

    def test_live_confirmed_requires_a_session_match(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "prerace_snapshot.json"
            self._write(path, "race-1", 19)
            wrong = self._read(
                path,
                session_uid="race-2",
                lifecycle_phase="live_confirmed",
                bound_to_session=False,
                provisional_track_id=19,
            )
            self.assertFalse(wrong.available)
            self.assertEqual(wrong.source, "other_session")
            self.assertFalse(wrong.result["operational_promoted"])
            self.assertFalse(wrong.result["bound_to_session"])

            self._write(path, None, 19)
            missing = self._read(
                path,
                session_uid="race-1",
                lifecycle_phase="live_confirmed",
                bound_to_session=False,
                provisional_track_id=19,
            )
            self.assertFalse(missing.available)
            self.assertEqual(missing.source, "identity_unverified")
            self.assertFalse(missing.result["operational_promoted"])

            self._write(path, "race-1", 19)
            matched = self._read(
                path,
                session_uid="race-1",
                lifecycle_phase="live_confirmed",
                bound_to_session=False,
                provisional_track_id=19,
            )
            self.assertTrue(matched.available)
            self.assertEqual(matched.result["identity"], "session_match")
            self.assertFalse(matched.result["bound_to_session"])
            self.assertFalse(matched.result["operational_promoted"])
            self.assertNotIn("action", matched.result)


class StalenessBehaviorTests(unittest.TestCase):
    """No expiry field is stored on the pre-race file.

    ``generated_utc`` is a timestamp string. ``handoff()`` can report status
    ``stale`` when the live race disagrees, and the V2 adapter does not call
    it. A matching session_uid is therefore still returned when the timestamp
    is old or the live compound would fail handoff.

    Shadow staleness is lap lag in ``build_context``: ``completed_lap`` more
    than one behind the brief lap. ``recorded_at`` is not read. One lap behind
    stays usable.
    """

    def test_snapshot_has_no_age_field_and_the_adapter_does_not_call_handoff(self) -> None:
        document = build_prerace(
            {
                "total_laps": 12,
                "start_compound": 17,
                "compounds": [16, 18],
                "slope_ms": 40,
                "wear_rate_pct": 1.0,
                "base_lap_ms": 80000,
                "pit_loss_ms": 20000,
                "set_wear": {16: [0.0], 18: [0.0]},
                "compound_rule": COMPOUND_CHANGE_NOT_REQUIRED,
                "min_stint_laps": 3,
                "session_uid": "42",
            },
            StrategyPrior(None, 80.0, None, 1.5, None, [2, 3, 4, 5], ["Mexico"], 8, 40),
        )
        self.assertIn(document["status"], ("ready", "provisional"))
        self.assertIn("generated_utc", document)
        self.assertIsNone(document["session"].get("track_id"))
        self.assertIsNone(document["session"].get("track_name"))
        self.assertIsNone(document["session"].get("session_type"))
        self.assertFalse(document["operational_promoted"])
        absent = {"stale", "age_s", "max_age_s", "expires_utc", "ttl_s", "snapshot_age_s"}
        self.assertTrue(absent.isdisjoint(document))
        compared = handoff(
            document,
            {"session_uid": "42", "total_laps": 12, "start_compound": 16},
        )
        self.assertEqual(compared["status"], "stale")
        self.assertIn("starting_compound_changed", compared["reasons"])

        document["generated_utc"] = "2001-01-01 00:00:00 UTC"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "prerace_snapshot.json"
            saved = save_snapshot(document, path=path)

            def explode(*_args, **_kwargs):
                raise AssertionError("handoff consulted")

            with patch("telemetry.prerace_strategy.handoff", explode), _bind(path):
                report = prerace_strategy_snapshot(_ctx(session_uid="42"))
            self.assertTrue(report.available)
            self.assertEqual(report.source, "phase10_prerace")
            self.assertFalse(report.result["operational_promoted"])
            self.assertNotEqual(report.result["status"], "stale")
            self.assertEqual(load_snapshot(path=path), saved)

    def test_shadow_staleness_is_lap_lag_not_a_timestamp(self) -> None:
        def built(brief_lap: int, shadow_lap: int, shadow_uid: int = 42):
            shadow = {
                "session_uid": shadow_uid,
                "completed_lap": shadow_lap,
                "recorded_at": "2001-01-01T00:00:00+00:00",
                "decision_action": "BOX",
                "strategy": {"recommendation": "undercut_opportunity", "feasible": True, "action": "BOX"},
                "rejoin": {"status": "ok", "predicted_rejoin_position": 4, "call": "BOX"},
            }
            return build_context(
                {"session_uid": 42},
                {"lap": brief_lap, "session_uid": 42},
                shadow,
                shadow_state="missing",
            )

        fresh = built(10, 9)
        self.assertEqual(fresh.shadow_state, "ok")
        report = shadow_strategy_evidence(fresh)
        self.assertTrue(report.available)
        self.assertEqual(report.result["shadow_label"], "NOT_A_PIT_CALL")
        self.assertNotIn("decision_action", report.result)
        self.assertNotIn("action", report.result)
        self.assertNotIn("call", report.result)
        self.assertEqual(report.result["recommendation"], "undercut_opportunity")

        stale = built(10, 8)
        self.assertEqual(stale.shadow_state, "stale")
        report = shadow_strategy_evidence(stale)
        self.assertFalse(report.available)
        self.assertEqual(report.source, "stale")
        self.assertNotIn("recommendation", report.result)
        self.assertNotIn("BOX", json.dumps(report.result))

        other = built(10, 10, shadow_uid=99)
        self.assertEqual(other.shadow_state, "other_session")
        self.assertIsNone(other.shadow_strategy)
        self.assertIsNone(other.shadow_rejoin)
        report = shadow_strategy_evidence(other)
        self.assertFalse(report.available)
        self.assertEqual(report.source, "other_session")


class ShadowBoundaryTests(unittest.TestCase):
    def test_non_dict_shadow_payloads_do_not_crash(self) -> None:
        ctx = _ctx(shadow_state="ok", shadow_strategy=["undercut", "BOX"], shadow_rejoin="BOX")
        report = shadow_strategy_evidence(ctx)
        self.assertFalse(report.available)
        self.assertEqual(report.source, "missing")
        self.assertNotEqual(report.source, "error")
        self.assertNotIn("BOX", json.dumps(report.result))
        self.assertEqual(ctx.action, "STAY_OUT")

        ctx = _ctx(
            shadow_state="ok",
            shadow_strategy=1,
            shadow_rejoin={"status": "ok", "predicted_rejoin_position": 4, "call": "BOX"},
        )
        report = shadow_strategy_evidence(ctx)
        self.assertTrue(report.available)
        self.assertEqual(report.result["shadow_label"], "NOT_A_PIT_CALL")
        self.assertIsNone(report.result["undercut_overcut"])
        self.assertEqual(report.result["rejoin"]["predicted_rejoin_position"], 4)
        self.assertNotIn("call", report.result["rejoin"])
        _assert_not_operational(self, report)

        with tempfile.TemporaryDirectory() as folder:
            with _bind(Path(folder) / "absent.json"):
                reports = collect_tools(_ctx(shadow_state="ok", shadow_strategy="BOX", shadow_rejoin=[]))
        shadow = next(item for item in reports if item.name == "shadow_strategy_evidence")
        self.assertEqual(shadow.source, "missing")
        self.assertNotEqual(shadow.error, "AttributeError")

    def test_stale_and_other_session_states_carry_no_recommendation(self) -> None:
        for state in ("missing", "stale", "other_session"):
            ctx = _ctx(
                shadow_state=state,
                shadow_strategy={"recommendation": "undercut_opportunity", "action": "BOX"},
                shadow_rejoin={"status": "ok", "predicted_rejoin_position": 2},
            )
            before = json.dumps(ctx.shadow_strategy)
            report = shadow_strategy_evidence(ctx)
            self.assertFalse(report.available, state)
            self.assertEqual(report.source, state)
            self.assertEqual(report.result, {})
            self.assertEqual(json.dumps(ctx.shadow_strategy), before)
            self.assertEqual(ctx.action, "STAY_OUT")

    def test_partial_shadow_lines_are_skipped_and_other_sessions_are_ignored(self) -> None:
        good = {
            "session_uid": 42,
            "completed_lap": 9,
            "strategy": {"recommendation": "hold_strategy"},
            "rejoin": {"status": "ok", "predicted_rejoin_position": 4},
        }
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            folder_path = root / "session_42"
            folder_path.mkdir()
            path = folder_path / "shadow_strategy.jsonl"
            path.write_text(
                "\n".join(
                    (
                        "{not json",
                        json.dumps({"session_uid": 99, "completed_lap": 3, "strategy": {"recommendation": "BOX"}}),
                        json.dumps(good),
                        '{"session_uid": 42, "strategy": {"recommendation": "BOX"',
                    )
                ),
                encoding="utf-8",
            )
            state, loaded = load_shadow_row(root, 42)
            self.assertEqual(state, "ok")
            self.assertEqual(loaded, good)
            self.assertNotEqual(loaded["strategy"]["recommendation"], "BOX")

            path.write_text(json.dumps({"session_uid": 7, "strategy": {"recommendation": "undercut_opportunity"}}) + "\n", encoding="utf-8")
            state, loaded = load_shadow_row(root, 42)
            self.assertEqual(state, "missing")
            self.assertIsNone(loaded)

    def test_concurrent_shadow_reads_return_only_complete_rows(self) -> None:
        errors: list[str] = []
        partial: list[object] = []
        stop = threading.Event()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "session_42"
            path.mkdir()
            target = path / "shadow_strategy.jsonl"

            def row(index: int) -> dict:
                return {
                    "session_uid": 42,
                    "completed_lap": index,
                    "strategy": {"recommendation": f"hold_{index}"},
                    "rejoin": {"status": "ok", "predicted_rejoin_position": 4},
                }

            def reader() -> None:
                while not stop.is_set():
                    try:
                        state, loaded = load_shadow_row(root, 42)
                    except Exception as exc:
                        errors.append(type(exc).__name__)
                        continue
                    if state == "missing" and loaded is None:
                        continue
                    if state != "ok" or not isinstance(loaded, dict):
                        partial.append((state, loaded))
                        continue
                    try:
                        index = int(str(loaded["strategy"]["recommendation"]).removeprefix("hold_"))
                    except (KeyError, TypeError, ValueError):
                        partial.append(loaded)
                        continue
                    if loaded != row(index):
                        partial.append(loaded)

            threads = [threading.Thread(target=reader) for _ in range(3)]
            for thread in threads:
                thread.start()
            with target.open("a", encoding="utf-8") as handle:
                for index in range(30):
                    handle.write(json.dumps(row(index)) + "\n")
                    handle.flush()
            stop.set()
            for thread in threads:
                thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(partial, [])


class AdvisoryPromotionTests(unittest.TestCase):
    def test_experimental_answers_that_offer_a_reading_say_not_a_pit_call(self) -> None:
        undercut = _ctx(
            shadow_state="ok",
            shadow_strategy={"recommendation": "undercut_opportunity", "candidates": []},
        )
        spoken = answer("UNDERCUT_OPPORTUNITY", undercut)
        self.assertTrue(spoken.experimental)
        self.assertEqual(spoken.authority, "experimental")
        self.assertIn("not a pit call", spoken.text.lower())
        self.assertIsNone(spoken.clip_plan)
        self.assertNotIn("box", spoken.text.lower())

        overcut = _ctx(
            shadow_state="ok",
            shadow_strategy={"recommendation": "overcut_opportunity", "candidates": []},
        )
        spoken = answer("OVERCUT_OPPORTUNITY", overcut)
        self.assertIn("not a pit call", spoken.text.lower())
        self.assertTrue(spoken.experimental)
        self.assertIsNone(spoken.clip_plan)

        denied = _ctx(shadow_state="ok", shadow_strategy={"recommendation": "hold_strategy"})
        spoken = answer("UNDERCUT_OPPORTUNITY", denied)
        self.assertIn("not a pit call", spoken.text.lower())
        self.assertNotIn("box", spoken.text.lower())

        missing = answer("UNDERCUT_OPPORTUNITY", _ctx(shadow_state="missing"))
        self.assertTrue(missing.experimental)
        self.assertEqual(missing.authority, "unavailable")
        self.assertNotIn("box", missing.text.lower())

        weather = _ctx(weather={"shadow": {"recommended_scenario_shadow": "consider_early_stop"}})
        spoken = answer("WEATHER_STRATEGY", weather)
        self.assertIn("not a pit call", spoken.text.lower())
        self.assertTrue(spoken.experimental)
        self.assertEqual(weather.action, "STAY_OUT")

        rain = _ctx(weather={"shadow": {"pit_window_weather_risk": "wet_sample_before_planned_stop"}})
        spoken = answer("RAIN_BEFORE_PIT", rain)
        self.assertIn("not a pit call", spoken.text.lower())
        self.assertTrue(spoken.experimental)

        rejoin = _ctx(
            shadow_state="ok",
            shadow_strategy={"recommendation": "hold_strategy"},
            shadow_rejoin={
                "status": "ok",
                "predicted_rejoin_position": 6,
                "evidence_quality": "measured_gaps",
                "pit_loss_reliability": "measured",
            },
        )
        spoken = answer("PIT_REJOIN", rejoin)
        self.assertTrue(spoken.experimental)
        self.assertEqual(spoken.authority, "experimental")
        self.assertIn("Shadow estimate", spoken.text)
        self.assertNotIn("box", spoken.text.lower())
        self.assertNotIn("stay out", spoken.text.lower())
        self.assertIsNone(spoken.clip_plan)

    def test_shadow_and_prerace_do_not_replace_box_or_stay_out(self) -> None:
        import telemetry.decision_engine as engine

        box = _ctx(
            action="BOX",
            completed_lap=23,
            live_lap=24,
            strategy={"available": True, "call": "BOX", "call_reason": "pace", "plan": "one stop"},
            shadow_state="ok",
            shadow_strategy={"recommendation": "undercut_opportunity", "feasible": True, "action": "BOX"},
            shadow_rejoin={"status": "ok", "predicted_rejoin_position": 3, "call": "STAY_OUT"},
        )
        stay = _ctx(
            action="STAY_OUT",
            shadow_state="ok",
            shadow_strategy={"recommendation": "undercut_opportunity", "feasible": True},
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "prerace_snapshot.json"
            payload = _envelope(
                "42",
                operational_promoted=True,
                recommended={"stops": 3, "pit_laps": [3, 30, 50], "compounds": ["SOFT", "MEDIUM", "HARD"]},
            )
            _dump(path, payload)
            before = path.read_bytes()

            def refuse(*_args, **_kwargs):
                raise AssertionError("decision engine called")

            with patch.object(engine, "decide", refuse), _bind(path):
                shadow_report = shadow_strategy_evidence(box)
                prerace_report = prerace_strategy_snapshot(box)
                spoken_box = answer_v2("Should I box?", box, turn_id="w2-t5-box")
                spoken_stay = answer("SHOULD_BOX", stay)
                tools = collect_tools(box)

            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(box.action, "BOX")
            self.assertEqual(stay.action, "STAY_OUT")
            self.assertEqual(shadow_report.result["shadow_label"], "NOT_A_PIT_CALL")
            self.assertFalse(prerace_report.result["operational_promoted"])
            self.assertEqual(prerace_report.result["recommended_stops"], 3)
            self.assertNotIn("action", prerace_report.result)
            self.assertTrue(spoken_box.text.startswith("Box at the end of lap 24."))
            self.assertEqual(spoken_box.authority, "operational")
            self.assertEqual(spoken_box.clip_plan, [{"message": "PIT_002"}])
            self.assertNotIn("not a pit call", spoken_box.text.lower())
            self.assertNotIn("undercut", spoken_box.text.lower())
            self.assertNotIn("30", spoken_box.text)
            self.assertNotIn("50", spoken_box.text)
            self.assertEqual(spoken_stay.text, "Stay out.")
            self.assertNotIn("undercut", spoken_stay.text.lower())
            attached = {item["name"]: item for item in spoken_box.details["v2_tools"]}
            self.assertEqual(attached["shadow_strategy_evidence"]["result"]["shadow_label"], "NOT_A_PIT_CALL")
            self.assertFalse(attached["prerace_strategy_snapshot"]["result"]["operational_promoted"])
            shadow_tool = next(item for item in tools if item.name == "shadow_strategy_evidence")
            prerace_tool = next(item for item in tools if item.name == "prerace_strategy_snapshot")
            operational = next(item for item in tools if item.name == "operational_strategy")
            self.assertEqual(shadow_tool.result["shadow_label"], "NOT_A_PIT_CALL")
            self.assertNotIn("action", shadow_tool.result)
            self.assertFalse(prerace_tool.result["operational_promoted"])
            self.assertNotIn("action", prerace_tool.result)
            self.assertEqual(operational.result.get("action"), "BOX")


if __name__ == "__main__":
    unittest.main()
