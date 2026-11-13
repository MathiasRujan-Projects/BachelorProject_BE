"""Positive and negative checks for each replay assertion, using synthetic reports."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.replay import assertions as _assertions  # noqa: E402,F401
from telemetry.replay.contract import (  # noqa: E402
    Fidelity,
    LapProcessed,
    LatencyStats,
    RadioEvent,
    ReplayReport,
    Scenario,
    get_assertion,
)


def _scenario(**expected) -> Scenario:
    tags = ("red_flag",) if "red_flag" in expected else ()
    return Scenario(
        id="unit",
        description="synthetic assertion fixture",
        fidelity=Fidelity.PROCESSED,
        source_path="unit.json",
        pace="flat",
        speed=1,
        expected=expected,
        tags=tags,
    )


def _report(**kwargs) -> ReplayReport:
    base = dict(
        scenario_id="unit",
        fidelity=Fidelity.PROCESSED,
        started_unix_ns=0,
        duration_s=0.0,
        packets_sent=0,
        packets_parsed=0,
    )
    base.update(kwargs)
    return ReplayReport(**base)


class AssertionRegistrationTests(unittest.TestCase):
    def test_every_named_check_is_registered(self) -> None:
        from telemetry.replay.contract import assertion_names

        required = {
            "no_duplicate_lap_processing",
            "no_duplicate_radio_playback",
            "voice_consistency",
            "no_blocked_orchestration",
            "no_unauthorized_promotion",
            "no_duplicate_session_creation",
            "no_unexpected_exceptions",
            "critical_messages_delivered",
            "expected_laps",
            "expected_actions",
            "red_flag_recovery",
            "talkback_isolation",
            "repeated_box_without_pit",
        }
        self.assertTrue(required <= set(assertion_names()))


class DuplicateLapTests(unittest.TestCase):
    def test_unique_laps_pass(self) -> None:
        report = _report(
            laps_processed=(LapProcessed(1, "STAY_OUT", None), LapProcessed(2, "BOX", "box"))
        )
        result = get_assertion("no_duplicate_lap_processing")(report, _scenario())
        self.assertTrue(result.passed)

    def test_a_repeated_lap_fails(self) -> None:
        report = _report(
            laps_processed=(LapProcessed(4, "BOX", "box"), LapProcessed(4, "STAY_OUT", None))
        )
        result = get_assertion("no_duplicate_lap_processing")(report, _scenario())
        self.assertFalse(result.passed)
        self.assertEqual(result.severity, "fail")


class DuplicateRadioTests(unittest.TestCase):
    def test_one_playback_and_a_suppressed_repeat_pass(self) -> None:
        report = _report(
            radio_events=(
                RadioEvent("evt_a", "box", 40, "queued"),
                RadioEvent("evt_b", "track:red_flag", 40, "queued"),
                RadioEvent("evt_a", None, None, "duplicate"),
            )
        )
        result = get_assertion("no_duplicate_radio_playback")(report, _scenario())
        self.assertTrue(result.passed)

    def test_playing_one_id_twice_fails(self) -> None:
        report = _report(
            radio_events=(
                RadioEvent("evt_a", "box", 40, "played"),
                RadioEvent("evt_a", "box", 40, "played"),
            )
        )
        result = get_assertion("no_duplicate_radio_playback")(report, _scenario())
        self.assertFalse(result.passed)
        self.assertEqual(result.severity, "fail")


class VoiceTests(unittest.TestCase):
    def test_no_dynamic_speech_passes(self) -> None:
        report = _report(talkback=({"kind": "voice", "dynamic_tts": False, "system_tts": False},))
        result = get_assertion("voice_consistency")(report, _scenario())
        self.assertTrue(result.passed)

    def test_system_tts_fails(self) -> None:
        report = _report(talkback=({"kind": "talkback", "system_tts": True, "priority": 20},))
        result = get_assertion("voice_consistency")(report, _scenario())
        self.assertFalse(result.passed)
        self.assertEqual(result.severity, "fail")

    def test_a_different_dynamic_voice_fails(self) -> None:
        report = _report(
            talkback=(
                {
                    "kind": "voice",
                    "dynamic_tts": True,
                    "system_tts": False,
                    "voice_id": "not-the-library-voice",
                },
            )
        )
        result = get_assertion("voice_consistency")(report, _scenario())
        self.assertFalse(result.passed)


class BlockedOrchestrationTests(unittest.TestCase):
    def test_a_short_tick_passes(self) -> None:
        report = _report(
            latency_ms=LatencyStats(count=1, min=2.0, max=2.0, mean=2.0, p50=2.0, p95=2.0),
            session_transitions=({"kind": "lap_decision", "lap": 3, "waited_polls": 1},),
        )
        result = get_assertion("no_blocked_orchestration")(report, _scenario())
        self.assertTrue(result.passed)

    def test_a_tick_over_the_bound_fails(self) -> None:
        report = _report(
            latency_ms=LatencyStats(count=1, min=9000.0, max=9000.0, mean=9000.0, p50=9000.0, p95=9000.0)
        )
        result = get_assertion("no_blocked_orchestration")(report, _scenario(), max_tick_ms=5000)
        self.assertFalse(result.passed)
        self.assertEqual(result.severity, "fail")

    def test_waiting_past_the_poll_budget_fails(self) -> None:
        report = _report(
            session_transitions=({"kind": "lap_skipped", "lap": 8, "waited_polls": 100},)
        )
        result = get_assertion("no_blocked_orchestration")(report, _scenario())
        self.assertFalse(result.passed)


class PromotionTests(unittest.TestCase):
    def test_a_phase5_box_passes(self) -> None:
        report = _report(
            session_transitions=(
                {
                    "kind": "lap_decision",
                    "lap": 12,
                    "action": "BOX",
                    "source": "phase5",
                    "phase5_call": "BOX",
                    "operational_promoted": False,
                    "phase8_action_source": False,
                },
            )
        )
        result = get_assertion("no_unauthorized_promotion")(report, _scenario())
        self.assertTrue(result.passed)

    def test_phase10_promotion_fails(self) -> None:
        report = _report(session_transitions=({"kind": "lap_decision", "operational_promoted": True},))
        result = get_assertion("no_unauthorized_promotion")(report, _scenario())
        self.assertFalse(result.passed)

    def test_a_box_that_is_not_phase5_fails(self) -> None:
        report = _report(
            session_transitions=(
                {
                    "kind": "lap_decision",
                    "lap": 4,
                    "action": "BOX",
                    "source": "phase8",
                    "phase5_call": None,
                    "phase8_action_source": True,
                    "operational_promoted": False,
                },
            )
        )
        result = get_assertion("no_unauthorized_promotion")(report, _scenario())
        self.assertFalse(result.passed)


class SessionCreationTests(unittest.TestCase):
    def test_one_creation_passes(self) -> None:
        report = _report(
            session_transitions=(
                {"kind": "lifecycle", "created": True, "session_uid": "42", "session_count": 1},
                {"kind": "lifecycle", "created": False, "session_uid": "42", "session_count": 1, "duplicate_packet": True},
            )
        )
        result = get_assertion("no_duplicate_session_creation")(report, _scenario())
        self.assertTrue(result.passed)

    def test_creating_the_same_uid_twice_fails(self) -> None:
        report = _report(
            session_transitions=(
                {"kind": "lifecycle", "created": True, "session_uid": "42", "session_count": 1},
                {"kind": "lifecycle", "created": True, "session_uid": "42", "session_count": 2},
            )
        )
        result = get_assertion("no_duplicate_session_creation")(report, _scenario())
        self.assertFalse(result.passed)


class ExceptionTests(unittest.TestCase):
    def test_a_skip_is_not_an_exception(self) -> None:
        report = _report(exceptions=({"kind": "skipped", "reason": "no database"},))
        result = get_assertion("no_unexpected_exceptions")(report, _scenario())
        self.assertTrue(result.passed)

    def test_a_recorded_exception_fails(self) -> None:
        report = _report(exceptions=({"kind": "exception", "type": "RuntimeError", "message": "boom"},))
        result = get_assertion("no_unexpected_exceptions")(report, _scenario())
        self.assertFalse(result.passed)
        self.assertIn("boom", result.detail)


class CriticalMessageTests(unittest.TestCase):
    def test_one_red_flag_passes(self) -> None:
        report = _report(radio_events=(RadioEvent("evt_rf", "track:red_flag", 40, "queued"),))
        result = get_assertion("critical_messages_delivered")(
            report, _scenario(critical_codes=["track:red_flag"])
        )
        self.assertTrue(result.passed)

    def test_a_missing_red_flag_fails(self) -> None:
        result = get_assertion("critical_messages_delivered")(
            _report(), _scenario(critical_codes=["track:red_flag"])
        )
        self.assertFalse(result.passed)

    def test_no_requirement_is_info(self) -> None:
        result = get_assertion("critical_messages_delivered")(_report(), _scenario())
        self.assertTrue(result.passed)
        self.assertEqual(result.severity, "info")


class ExpectedLapTests(unittest.TestCase):
    def test_matching_lists_pass(self) -> None:
        report = _report(
            laps_processed=(LapProcessed(1, "STAY_OUT", None),),
            session_transitions=({"kind": "lap_skipped", "lap": 2},),
        )
        result = get_assertion("expected_laps")(
            report, _scenario(decided_laps=[1], skipped_laps=[2])
        )
        self.assertTrue(result.passed)

    def test_a_missing_lap_fails(self) -> None:
        result = get_assertion("expected_laps")(
            _report(), _scenario(decided_laps=[1], skipped_laps=[])
        )
        self.assertFalse(result.passed)


class ExpectedActionTests(unittest.TestCase):
    def test_box_on_the_named_lap_passes(self) -> None:
        report = _report(
            laps_processed=(
                LapProcessed(27, "BOX", "box"),
                LapProcessed(28, "NOT_AVAILABLE", None),
            )
        )
        result = get_assertion("expected_actions")(report, _scenario(box_laps=[27]))
        self.assertTrue(result.passed)

    def test_a_box_on_the_wrong_lap_fails(self) -> None:
        report = _report(laps_processed=(LapProcessed(16, "BOX", "box"),))
        result = get_assertion("expected_actions")(report, _scenario(box_laps=[28]))
        self.assertFalse(result.passed)
        self.assertEqual(result.severity, "fail")


class RedFlagTests(unittest.TestCase):
    def test_the_hole_is_not_decided(self) -> None:
        report = _report(
            laps_processed=(
                LapProcessed(16, "STAY_OUT", None),
                LapProcessed(19, "NOT_AVAILABLE", None),
            )
        )
        result = get_assertion("red_flag_recovery")(
            report,
            _scenario(red_flag={"interrupted_lap": 17, "resume_lap": 19, "box_after": []}),
        )
        self.assertTrue(result.passed)

    def test_deciding_the_interrupted_lap_fails(self) -> None:
        report = _report(laps_processed=(LapProcessed(17, "BOX", "box"), LapProcessed(19, "STAY_OUT", None)))
        result = get_assertion("red_flag_recovery")(
            report,
            _scenario(red_flag={"interrupted_lap": 17, "resume_lap": 19, "box_after": []}),
        )
        self.assertFalse(result.passed)

    def test_a_scenario_without_a_red_flag_is_info(self) -> None:
        result = get_assertion("red_flag_recovery")(_report(), _scenario())
        self.assertTrue(result.passed)
        self.assertEqual(result.severity, "info")


class RepeatedBoxTests(unittest.TestCase):
    def _rows(self, laps):
        return tuple(
            {"kind": "lap_decision", "lap": lap, "action": action, "pit_this_lap": pit}
            for lap, action, pit in laps
        )

    def test_a_short_box_call_is_info(self) -> None:
        report = _report(
            laps_processed=(LapProcessed(27, "BOX", "box"),),
            session_transitions=self._rows([(27, "BOX", False), (28, "NOT_AVAILABLE", True)]),
            radio_events=(RadioEvent("evt_box", "box", 40, "queued"),),
        )
        result = get_assertion("repeated_box_without_pit")(report, _scenario(max_consecutive_box=3))
        self.assertTrue(result.passed)
        self.assertEqual(result.severity, "info")

    def test_a_long_hold_without_a_pit_warns(self) -> None:
        laps = [(lap, "BOX", False) for lap in range(43, 48)]
        report = _report(session_transitions=self._rows(laps))
        result = get_assertion("repeated_box_without_pit")(report, _scenario(max_consecutive_box=3))
        self.assertTrue(result.passed)
        self.assertEqual(result.severity, "warn")
        self.assertIn("43-47", result.detail)

    def test_a_pit_splits_the_streak(self) -> None:
        laps = [
            (43, "BOX", False),
            (44, "BOX", True),
            (45, "BOX", False),
            (46, "BOX", False),
            (47, "BOX", False),
        ]
        report = _report(session_transitions=self._rows(laps))
        result = get_assertion("repeated_box_without_pit")(report, _scenario(max_consecutive_box=3))
        self.assertEqual(result.severity, "info")


class TalkbackTests(unittest.TestCase):
    def test_priority_20_passes(self) -> None:
        report = _report(
            talkback=(
                {
                    "kind": "talkback",
                    "label": "simulated interaction",
                    "priority": 20,
                    "pit_action": False,
                    "action": None,
                },
            )
        )
        result = get_assertion("talkback_isolation")(report, _scenario())
        self.assertTrue(result.passed)

    def test_a_pit_action_fails(self) -> None:
        report = _report(
            talkback=(
                {
                    "kind": "talkback",
                    "label": "simulated interaction",
                    "priority": 20,
                    "pit_action": True,
                    "action": "BOX",
                },
            )
        )
        result = get_assertion("talkback_isolation")(report, _scenario())
        self.assertFalse(result.passed)
        self.assertEqual(result.severity, "fail")


if __name__ == "__main__":
    unittest.main()
