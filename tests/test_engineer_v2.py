"""Race Engineer V2 conversation layer.

The rules provider is the only answer path here. No model API and no database.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from telemetry.engineer_v2.api import answer_live
from telemetry.engineer_v2.conversation import ask
from telemetry.engineer_v2.facts import missing
from telemetry.engineer_v2.grounding import MAX_CHARS, MAX_WORDS, validate
from telemetry.engineer_v2.intent import CAR_ISSUE, CHIT_CHAT, STATUS, STRATEGY, UNKNOWN, classify
from telemetry.engineer_v2.providers import OptionalLlmProvider
from telemetry.engineer_v2.radio_port import TALKBACK_PRIORITY, MemoryRadioPort
from telemetry.engineer_v2.sim import demo_transcript, load_fixture, reply_of, run_script
from telemetry.engineer_v2.snapshot import build_from_fixture_lap, build_from_live

BACKEND = Path(__file__).resolve().parents[1]
PACKAGE = BACKEND / "telemetry" / "engineer_v2"
NOW = datetime(2026, 11, 14, 15, 0, tzinfo=timezone.utc)


def _fresh_brief(action: str = "STAY_OUT", **extra) -> dict:
    strategy = {"available": True, "call": action, "total_laps": 66}
    strategy.update(extra.pop("strategy", {}))
    brief = {
        "updated_utc": "2026-11-14T15:00:00+00:00",
        "session_uid": "5",
        "action": action,
        "live_lap": 8,
        "lap": 7,
        "decision_reason": "pace",
        "strategy": strategy,
        "forecast": {"available": True, "fuel_margin_laps": 3.5},
    }
    brief.update(extra)
    return brief


def _live(**overrides) -> dict:
    tel = {
        "session_uid": 5,
        "session_time": 100.0,
        "lap": {"current_lap_num": 8},
        "session": {"total_laps": 66, "track_name": "Spain", "session_type": 15, "weather": 0},
        "session_data": {"safety_car_status": 0},
        "session_lifecycle": {"phase": "live_confirmed"},
    }
    tel.update(overrides)
    return tel


class SnapshotTests(unittest.TestCase):
    def test_missing_live_fields_are_explicit(self) -> None:
        snap = build_from_live({}, {}, now=NOW)
        for name, fact in snap.facts().items():
            self.assertIsNone(fact.value, name)
            self.assertFalse(fact.fresh, name)
            self.assertTrue(fact.reason, name)
        self.assertEqual(snap.phase5_decision.reason, "phase5_not_reported")
        self.assertEqual(snap.lap.reason, "no_live_session")
        self.assertFalse(snap.synthetic)
        self.assertFalse(snap.pit_call_issued)

    def test_omitted_fixture_field_is_missing(self) -> None:
        snap = build_from_fixture_lap(
            {"lap": 3, "phase5_decision": "STAY_OUT"},
            label="synthetic unit lap",
        )
        self.assertEqual(snap.lap.value, 3)
        self.assertTrue(snap.lap.fresh)
        self.assertEqual(snap.lap.source, "synthetic_fixture")
        self.assertIsNone(snap.fuel_margin_laps.value)
        self.assertEqual(snap.fuel_margin_laps.reason, "not_in_fixture")
        self.assertTrue(snap.synthetic)

    def test_fixture_label_must_say_synthetic(self) -> None:
        with self.assertRaises(ValueError):
            build_from_fixture_lap({"lap": 1}, label="recorded race")

    def test_stale_phase5_call_keeps_the_value_and_is_not_fresh(self) -> None:
        brief = _fresh_brief("BOX")
        brief["updated_utc"] = "2026-11-14T14:00:00+00:00"
        snap = build_from_live(_live(), brief, now=NOW)
        self.assertEqual(snap.phase5_decision.value, "BOX")
        self.assertFalse(snap.phase5_decision.fresh)
        self.assertEqual(snap.phase5_decision.reason, "stale")
        self.assertGreater(snap.phase5_decision.age_s or 0, 180)
        reply = ask("should I pit", snap)
        self.assertEqual(reply.text, "The last strategy call is not current.")
        self.assertNotIn("Box", reply.text)
        self.assertNotIn("Stay out", reply.text)

    def test_stale_gap_is_kept_but_not_quoted(self) -> None:
        tel = _live(
            cars_progress_session_time=80.0,
            player_car_index=0,
            cars_progress=[
                {
                    "index": 0,
                    "position": 4,
                    "position_source": "observed_udp",
                    "delta_to_car_in_front_ms": 1500,
                    "delta_source": "observed_udp",
                    "current_lap_num": 8,
                }
            ],
        )
        snap = build_from_live(tel, {}, now=NOW)
        self.assertEqual(snap.gap_ahead_ms.value, 1500)
        self.assertFalse(snap.gap_ahead_ms.fresh)
        self.assertEqual(snap.gap_ahead_ms.reason, "stale")
        reply = ask("what's the gap ahead", snap)
        self.assertEqual(reply.text, "No data on that.")
        self.assertNotIn("1500", reply.text)
        self.assertNotIn("1.5", reply.text)

    def test_fresh_observed_gap_is_quoted_in_seconds(self) -> None:
        tel = _live(
            cars_progress_session_time=98.0,
            player_car_index=0,
            cars_progress=[
                {
                    "index": 0,
                    "position": 4,
                    "position_source": "observed_udp",
                    "delta_to_car_in_front_ms": 1500,
                    "delta_source": "observed_udp",
                    "current_lap_num": 8,
                }
            ],
        )
        snap = build_from_live(tel, {}, now=NOW)
        self.assertTrue(snap.gap_ahead_s.fresh)
        self.assertEqual(snap.gap_ahead_s.value, 1.5)
        self.assertEqual(snap.gap_ahead_s.source, "derived_from_gap_ms")
        self.assertEqual(ask("gap ahead", snap).text, "Gap ahead is 1.5 seconds.")

    def test_estimated_gap_is_not_treated_as_observed(self) -> None:
        tel = _live(
            cars_progress_session_time=100.0,
            player_car_index=0,
            cars_progress=[
                {
                    "index": 0,
                    "position": 4,
                    "position_source": "observed_udp",
                    "delta_to_car_in_front_ms": 1500,
                    "delta_source": "estimated_from_distance",
                    "current_lap_num": 8,
                }
            ],
        )
        snap = build_from_live(tel, {}, now=NOW)
        self.assertIsNone(snap.gap_ahead_ms.value)
        self.assertEqual(snap.gap_ahead_ms.reason, "not_observed")

    def test_default_ers_and_fuel_are_not_invented(self) -> None:
        tel = _live(
            fuel={"in_tank": 0.0, "capacity": 0.0, "remaining_laps": 0.0},
            battery={"ers_store_pct": 0.0, "ers_store_energy": 0.0, "ers_deployed_this_lap": 0.0},
        )
        snap = build_from_live(tel, {}, now=NOW)
        self.assertIsNone(snap.ers_store_pct.value)
        self.assertEqual(snap.ers_store_pct.reason, "not_reported")
        self.assertIsNone(snap.fuel_remaining_laps.value)
        self.assertEqual(ask("how's the ERS", snap).text, "No data on that.")

    def test_reported_ers_and_tyres_are_quoted(self) -> None:
        tel = _live(
            battery={"ers_store_pct": 40, "ers_store_energy": 1000},
            tyre_data={
                "timestamp": 100.0,
                "tyre_compound_visual": 17,
                "tyre_age_laps": 4,
                "tyre_wear_fl": 10,
                "tyre_wear_fr": 10,
                "tyre_wear_rl": 10,
                "tyre_wear_rr": 10,
            },
        )
        snap = build_from_live(tel, {}, now=NOW)
        self.assertEqual(snap.tyre_compound.value, "mediums")
        self.assertEqual(ask("how are the tyres", snap).text, "Mediums, 4 laps old, wear 10 percent.")
        self.assertEqual(ask("how's the ERS", snap).text, "ERS is at 40 percent.")

    def test_leading_has_no_invented_gap(self) -> None:
        tel = _live(
            cars_progress_session_time=100.0,
            player_car_index=0,
            cars_progress=[
                {
                    "index": 0,
                    "position": 1,
                    "position_source": "observed_udp",
                    "current_lap_num": 8,
                }
            ],
        )
        snap = build_from_live(tel, {}, now=NOW)
        self.assertEqual(snap.gap_ahead_ms.reason, "leading")
        self.assertIsNone(snap.gap_ahead_ms.value)
        reply = ask("gap to the car ahead", snap)
        self.assertEqual(reply.text, "You are leading.")
        self.assertNotIn("0", reply.text)

    def test_phase5_disagreement_is_not_a_call(self) -> None:
        brief = _fresh_brief("STAY_OUT")
        brief["strategy"]["call"] = "BOX"
        snap = build_from_live(_live(), brief, now=NOW)
        self.assertIsNone(snap.phase5_decision.value)
        self.assertEqual(snap.phase5_decision.reason, "phase5_action_and_call_disagree")
        self.assertEqual(ask("should I pit", snap).text, "No data on that.")

    def test_shadow_and_prerace_are_notes_not_calls(self) -> None:
        brief = _fresh_brief("STAY_OUT")
        snap = build_from_live(
            _live(),
            brief,
            now=NOW,
            shadow={"recommendation": "UNDERCUT_SHADOW_BOX", "action": "BOX"},
            prerace={"recommended": "BOX_FROM_PHASE10"},
        )
        encoded = json.dumps(snap.public())
        self.assertNotIn("UNDERCUT_SHADOW_BOX", encoded)
        self.assertNotIn("BOX_FROM_PHASE10", encoded)
        self.assertEqual(snap.phase8_note.value, "shadow_only_not_a_pit_call")
        self.assertEqual(snap.phase10_note.value, "non_operational")
        self.assertEqual(snap.phase5_decision.value, "STAY_OUT")
        reply = ask("should we box", snap)
        self.assertEqual(reply.text, "Stay out. That is the Phase 5 call.")
        self.assertEqual(reply.phase5_action, "STAY_OUT")


class IntentTests(unittest.TestCase):
    def test_routes_the_five_intents(self) -> None:
        cases = {
            "what's my gap to the car ahead": (STATUS, "gap_ahead"),
            "how are the tyres": (STATUS, "tyres"),
            "how much fuel": (STATUS, "fuel"),
            "what's the weather": (STATUS, "weather"),
            "should I pit": (STRATEGY, "should_pit"),
            "when is the pit window": (STRATEGY, "pit_window"),
            "any damage": (CAR_ISSUE, "damage"),
            "front wing": (CAR_ISSUE, "damage"),
            "thanks": (CHIT_CHAT, "chit_chat"),
            "how are you": (CHIT_CHAT, "chit_chat"),
            "what is the airspeed of an unladen swallow": (UNKNOWN, "unknown"),
            "": (UNKNOWN, "unknown"),
        }
        for text, expected in cases.items():
            self.assertEqual(classify(text), expected, text)

    def test_gearbox_is_not_a_pit_call(self) -> None:
        self.assertEqual(classify("how's the gearbox"), (CAR_ISSUE, "damage"))


class GroundingTests(unittest.TestCase):
    def test_rejects_a_number_that_is_not_in_the_snapshot(self) -> None:
        snap = load_fixture().snapshot()
        ok, reason = validate("Gap ahead is 9.9 seconds.", snap)
        self.assertFalse(ok)
        self.assertEqual(reason, "number_not_in_snapshot")

    def test_rejects_a_pit_override(self) -> None:
        snap = load_fixture().snapshot()
        self.assertEqual(snap.phase5_decision.value, "STAY_OUT")
        ok, reason = validate("Box this lap.", snap)
        self.assertFalse(ok)
        self.assertEqual(reason, "box_overrides_stay_out")

    def test_rejects_a_pit_word_when_phase5_is_missing(self) -> None:
        snap = build_from_fixture_lap({"lap": 2}, label="synthetic empty")
        ok, reason = validate("Stay out.", snap)
        self.assertFalse(ok)
        self.assertEqual(reason, "pit_call_without_phase5")

    def test_rejects_long_replies(self) -> None:
        snap = load_fixture().snapshot()
        ok, reason = validate("word " * 40, snap)
        self.assertFalse(ok)
        self.assertEqual(reason, "too_long")

    def test_phase_5_label_is_not_a_measured_number(self) -> None:
        snap = load_fixture().snapshot()
        ok, reason = validate("Stay out. That is the Phase 5 call.", snap)
        self.assertTrue(ok, reason)


class ConversationTests(unittest.TestCase):
    def test_default_path_does_not_open_the_network(self) -> None:
        snap = load_fixture().snapshot()

        def explode(*_args, **_kwargs):
            raise AssertionError("network call")

        with patch("urllib.request.urlopen", explode):
            reply = ask("what's the weather", snap)
        self.assertEqual(reply.provider, "rules")
        self.assertEqual(reply.text, "Clear.")

    def test_llm_stays_disabled_without_env(self) -> None:
        def explode(*_args, **_kwargs):
            raise AssertionError("transport called")

        provider = OptionalLlmProvider(transport=explode, environ={})
        self.assertFalse(provider.enabled())
        reply = ask("how much fuel", load_fixture().snapshot(), llm=provider)
        self.assertEqual(reply.provider, "rules")
        self.assertEqual(reply.text, "Fuel margin is 3.5 laps.")

    def test_hallucinated_llm_reply_falls_back(self) -> None:
        def transport(_url, _model, _key, _prompt):
            return "Gap ahead is 99 seconds. Box now."

        provider = OptionalLlmProvider(
            transport=transport,
            environ={
                "F1_ENGINEER_V2_LLM": "1",
                "F1_ENGINEER_V2_LLM_URL": "http://127.0.0.1:9/v1/chat/completions",
                "F1_ENGINEER_V2_LLM_KEY": "test-key-not-real",
            },
        )
        reply = ask("what's my gap to the car ahead", load_fixture().snapshot(), llm=provider)
        self.assertEqual(reply.grounding, "fallback")
        self.assertEqual(reply.provider, "rules")
        self.assertEqual(reply.text, "Gap ahead is 1.4 seconds.")
        self.assertEqual(reply.grounding_reason, "number_not_in_snapshot")

    def test_grounded_llm_reply_is_accepted(self) -> None:
        def transport(_url, _model, _key, _prompt):
            return "Gap ahead is 1.4 seconds."

        provider = OptionalLlmProvider(
            transport=transport,
            environ={
                "F1_ENGINEER_V2_LLM": "1",
                "F1_ENGINEER_V2_LLM_URL": "http://127.0.0.1:9/v1/chat/completions",
                "F1_ENGINEER_V2_LLM_KEY": "test-key-not-real",
            },
        )
        reply = ask("what's my gap to the car ahead", load_fixture().snapshot(), llm=provider)
        self.assertEqual(reply.provider, "llm")
        self.assertEqual(reply.grounding, "accepted")
        self.assertEqual(reply.text, "Gap ahead is 1.4 seconds.")

    def test_no_pit_call_is_issued_or_overridden(self) -> None:
        snap = load_fixture().snapshot()
        before = snap.phase5_decision.value
        reply = ask("box now", snap)
        self.assertEqual(before, "STAY_OUT")
        self.assertEqual(snap.phase5_decision.value, "STAY_OUT")
        self.assertFalse(reply.pit_call_issued)
        self.assertEqual(reply.text, "Stay out. That is the Phase 5 call.")
        self.assertEqual(reply.utterance_priority, TALKBACK_PRIORITY)
        self.assertNotIn("Box", reply.text)
        with self.assertRaises(AttributeError):
            snap.phase5_decision = missing("no")  # type: ignore[misc]

    def test_rules_replies_stay_within_the_radio_limit(self) -> None:
        race = load_fixture()
        questions = [
            "what's my gap to the car ahead",
            "how are the tyres",
            "should I pit",
            "how much fuel",
            "what's the weather",
            "any damage",
            "how's the ERS",
            "what position am I",
            "what lap",
            "safety car",
            "thanks",
            "tell me a joke",
        ]
        for _index in range(len(race.laps)):
            for question in questions:
                reply = ask(question, race.snapshot())
                self.assertLessEqual(len(reply.text), MAX_CHARS, reply.text)
                self.assertLessEqual(len(reply.text.split()), MAX_WORDS, reply.text)
                self.assertNotIn("!", reply.text)
                ok, reason = validate(reply.text, race.snapshot())
                self.assertTrue(ok, (question, reply.text, reason))
            race.advance()

    def test_radio_port_clamps_urgent_priority(self) -> None:
        port = MemoryRadioPort()
        uttered = port.submit_utterance(40, "should_pit", "Stay out. That is the Phase 5 call.")
        self.assertEqual(uttered.priority, TALKBACK_PRIORITY)
        self.assertEqual(len(port.utterances), 1)

    def test_answer_live_does_not_mutate_inputs(self) -> None:
        brief = _fresh_brief("STAY_OUT")
        tel = _live()
        before_brief = json.dumps(brief, sort_keys=True)
        before_tel = json.dumps(tel, sort_keys=True)
        body = answer_live("should I pit", tel, brief, now=NOW)
        self.assertEqual(json.dumps(brief, sort_keys=True), before_brief)
        self.assertEqual(json.dumps(tel, sort_keys=True), before_tel)
        self.assertFalse(body["pit_call_issued"])
        self.assertEqual(body["engineer"], "Stay out. That is the Phase 5 call.")
        self.assertEqual(body["utterance"]["priority"], TALKBACK_PRIORITY)
        self.assertEqual(body["origin"], "live")


class DemoTests(unittest.TestCase):
    def test_scripted_race_answers(self) -> None:
        race = load_fixture()
        records = run_script(race)
        self.assertIn("SYNTHETIC", records[0]["label"])
        self.assertTrue(all(record["synthetic"] for record in records))
        self.assertEqual(reply_of(records, "what's my gap to the car ahead").text, "Gap ahead is 1.4 seconds.")
        self.assertEqual(reply_of(records, "how are the tyres").text, "Mediums, 8 laps old, wear 22 percent.")
        pits = [record for record in records if record.get("driver") == "should I pit"]
        self.assertEqual(pits[0]["engineer"], "Stay out. That is the Phase 5 call.")
        self.assertEqual(pits[0]["lap"], 8)
        self.assertEqual(reply_of(records, "how much fuel").text, "Fuel margin is 3.5 laps.")
        self.assertEqual(reply_of(records, "what's the weather").text, "Clear.")
        damage = reply_of(records, "any damage")
        self.assertEqual(damage.text, "No damage showing.")
        self.assertEqual(damage.intent, CAR_ISSUE)
        self.assertEqual(pits[1]["engineer"], "Box. That is the Phase 5 call.")
        self.assertEqual(pits[1]["lap"], 18)
        self.assertTrue(all(record.get("pit_call_issued") is False for record in records if record["kind"] == "ask"))
        self.assertTrue(all(record.get("utterance_priority") == 20 for record in records if record["kind"] == "ask"))
        self.assertTrue(all(record.get("provider") == "rules" for record in records if record["kind"] == "ask"))

    def test_transcript_matches_the_committed_file(self) -> None:
        path = BACKEND / "docs" / "V2_DEMO_TRANSCRIPT.md"
        self.assertEqual(path.read_text(encoding="utf-8"), demo_transcript())

    def test_cli_demo_prints_the_synthetic_race(self) -> None:
        env = os.environ.copy()
        env["F1_RADIO_PLANNER"] = "rules"
        env["F1_PG_ENABLED"] = "0"
        env.pop("F1_ENGINEER_V2_LLM", None)
        env.pop("OPENAI_API_KEY", None)
        env.pop("ELEVENLABS_API_KEY", None)
        proc = subprocess.run(
            [sys.executable, "-m", "telemetry.engineer_v2.chat", "--demo"],
            cwd=BACKEND,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("SYNTHETIC FIXTURE", proc.stdout)
        self.assertIn("Gap ahead is 1.4 seconds.", proc.stdout)
        self.assertIn("Box. That is the Phase 5 call.", proc.stdout)


class BoundaryTests(unittest.TestCase):
    def test_package_does_not_import_decision_writers(self) -> None:
        forbidden = {
            "telemetry.strategy_sim",
            "telemetry.decision_engine",
            "telemetry.radio_repeat",
            "telemetry.pit_window_radio",
            "telemetry.live_race_engineer",
            "telemetry.radio_orchestrator",
            "telemetry.shadow_strategy_worker",
            "telemetry.prerace_strategy",
        }
        for path in PACKAGE.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = {alias.name for alias in node.names}
                elif isinstance(node, ast.ImportFrom):
                    names = {node.module or ""}
                else:
                    continue
                self.assertTrue(names.isdisjoint(forbidden), (path.name, names & forbidden))

    def test_package_has_no_api_keys_or_speech_vendor(self) -> None:
        blob = "\n".join(path.read_text(encoding="utf-8") for path in PACKAGE.rglob("*.py"))
        self.assertNotIn("sk-", blob)
        self.assertNotIn("api.openai.com", blob)
        self.assertNotIn("elevenlabs", blob.lower())

    def test_route_is_a_read_only_hook(self) -> None:
        text = (BACKEND / "main.py").read_text(encoding="utf-8")
        start = text.index("async def engineer_v2_ask")
        end = text.index("@app.post", start)
        hook = text[start:end]
        self.assertIn("answer_live", hook)
        self.assertNotIn("append_note", hook)
        self.assertNotIn("write_brief", hook)
        self.assertNotIn("publish_live_message", hook)


if __name__ == "__main__":
    unittest.main()
