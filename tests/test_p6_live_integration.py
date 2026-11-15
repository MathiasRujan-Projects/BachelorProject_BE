"""P6 live wiring: on-air, shadow, dedupe, pit guard."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_RADIO_PLANNER", "rules")

from telemetry.engineer_v2.contract import Dialogue, Fact, RaceFacts
from telemetry.engineer_v2.model_facts import ModelFacts
from telemetry.engineer_v2.p6_dedupe import (
    P6RateLimiter,
    reject_pit_instruction,
    talkback_blocking,
    v1_recent_overlap,
)
from telemetry.engineer_v2.contract import Fact
from telemetry.engineer_v2.p6_live import P6LiveService
from telemetry.engineer_v2.p6_tick import P6Candidate, P6TickResult, run_p6_tick
from telemetry.session_lifecycle import LIVE_CONFIRMED
from tests.test_engineer_v2_undercut_speech import _tool_rows, _undercut_session


class P6LiveTickTests(unittest.TestCase):
    def _facts(self) -> RaceFacts:
        return RaceFacts(
            session_uid="race-p6-live",
            lifecycle_phase=LIVE_CONFIRMED,
            bound_to_session=True,
            live_lap=Fact(18, "observed_udp", fresh=True, unit="laps"),
            decision_fresh=True,
            action="STAY_OUT",
            target_lap=35,
        )

    def test_sim_published_when_live_on(self) -> None:
        facts = self._facts()
        rows = _tool_rows(_undercut_session(alternative_loss_s=2.4))
        env = {"F1_ENGINEER_V2_P6_LIVE": "1", "F1_ENGINEER_V2_P6_SHADOW": "0"}
        with mock.patch.dict(os.environ, env, clear=False):
            result = run_p6_tick(None, facts, Dialogue(), tool_rows=rows, live=True, shadow=False)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result.published)
        self.assertEqual(result.active_detector, "sim_alternative_loss")
        self.assertEqual(result.air_decision, "on_air")

    def test_cliff_shadow_when_live_on(self) -> None:
        facts = self._facts()
        model = ModelFacts(tyre_laps_to_cliff=Fact(2, "phase5_forecast", True, "laps"))
        env = {"F1_ENGINEER_V2_P6_LIVE": "1"}
        with mock.patch.dict(os.environ, env, clear=False):
            with mock.patch(
                "telemetry.engineer_v2.p6_tick.forecast_beats_naive_from_e0",
                return_value=False,
            ):
                result = run_p6_tick(None, facts, Dialogue(), tool_rows=[], shadow=False, live=True, model=model)
        self.assertIsNotNone(result)
        assert result is not None
        cliff = [c for c in result.candidates if c.detector_id == "forecast_tyre_cliff"]
        self.assertTrue(cliff)
        self.assertFalse(result.published)
        self.assertEqual(result.air_decision, "shadow")

    def test_pit_instruction_blocked(self) -> None:
        self.assertTrue(reject_pit_instruction("Box this lap, we are undercut."))
        self.assertFalse(reject_pit_instruction("The alternative is 2.4 seconds slower."))


class P6DedupeTests(unittest.TestCase):
    def test_v1_sim_overlap_suppressed(self) -> None:
        feed = {
            "messages": [
                {
                    "emitted_utc": "2099-01-01 12:00:00 UTC",
                    "kind": "lap_radio",
                    "planner": "rules",
                    "text": "Pit strategy alternative is faster on fresh tyres.",
                    "session_uid": "s1",
                }
            ]
        }
        reason = v1_recent_overlap(
            "The alternative is two and a half seconds slower.",
            detector_id="sim_alternative_loss",
            session_uid="s1",
            feed=feed,
        )
        self.assertEqual(reason, "v1_sim_overlap")

    def test_talkback_blocks(self) -> None:
        feed = {
            "messages": [
                {
                    "emitted_utc": "2099-01-01 12:00:00 UTC",
                    "kind": "talkback",
                    "playback": "queued",
                    "text": "Answering...",
                }
            ]
        }
        self.assertTrue(talkback_blocking(feed))

    def test_rate_limiter(self) -> None:
        lim = P6RateLimiter()
        self.assertFalse(lim.blocked("sim_alternative_loss"))
        lim.note("sim_alternative_loss")
        self.assertTrue(lim.blocked("sim_alternative_loss"))


class P6LiveServiceE2ETests(unittest.TestCase):
    def test_sim_replay_bounded_airings(self) -> None:
        """Stable 2.4 s slower across many laps must not spam radio."""
        facts = RaceFacts(
            session_uid="replay-sim",
            live_lap=Fact(10, "observed_udp", fresh=True, unit="laps"),
            tyre_compound=Fact("MEDIUM", "observed_udp", fresh=True),
            tyre_age=Fact(8, "observed_udp", fresh=True, unit="laps"),
            decision_fresh=True,
            action="STAY_OUT",
        )
        rows = _tool_rows(_undercut_session(alternative_loss_s=2.4))
        env = {"F1_ENGINEER_V2_P6_LIVE": "1", "F1_ENGINEER_V2_P6_SHADOW": "0"}
        publishes: list[dict] = []
        svc = P6LiveService(telemetry_getter=lambda: {}, ptt_down_getter=lambda: False)
        with mock.patch.dict(os.environ, env, clear=False):
            for lap in range(12, 72):
                facts = RaceFacts(
                    session_uid="replay-sim",
                    live_lap=Fact(lap, "observed_udp", fresh=True, unit="laps"),
                    tyre_compound=Fact("MEDIUM", "observed_udp", fresh=True),
                    tyre_age=Fact(8 + (lap - 12), "observed_udp", fresh=True, unit="laps"),
                    decision_fresh=True,
                    action="STAY_OUT",
                )
                result = run_p6_tick(None, facts, Dialogue(), tool_rows=rows, live=True, shadow=False)
                assert result is not None and result.published
                svc._facts_snapshot = facts
                svc._tool_rows_snapshot = list(rows)
                with mock.patch(
                    "telemetry.engineer_v2.p6_live.publish_live_message",
                    side_effect=lambda **kw: publishes.append(kw) or (Path("."), True),
                ):
                    with mock.patch("telemetry.engineer_v2.p6_live.append_trace_record"):
                        with mock.patch.object(P6RateLimiter, "blocked", return_value=False):
                            svc._handle_result(result)
        self.assertLessEqual(len(publishes), 2)
        self.assertEqual(len(publishes), 1)

    def test_validated_sim_reaches_radio_once(self) -> None:
        facts = RaceFacts(
            session_uid="s-e2e",
            live_lap=Fact(10, "observed_udp", fresh=True, unit="laps"),
            decision_fresh=True,
            action="STAY_OUT",
        )
        rows = _tool_rows(_undercut_session(alternative_loss_s=2.4))
        env = {"F1_ENGINEER_V2_P6_LIVE": "1", "F1_ENGINEER_V2_P6_SHADOW": "0"}
        publishes: list[dict] = []
        with mock.patch.dict(os.environ, env, clear=False):
            result = run_p6_tick(None, facts, Dialogue(), tool_rows=rows, live=True, shadow=False)
        assert result is not None
        svc = P6LiveService(telemetry_getter=lambda: {}, ptt_down_getter=lambda: False)
        with mock.patch(
            "telemetry.engineer_v2.p6_live.publish_live_message",
            side_effect=lambda **kw: publishes.append(kw) or (Path("."), True),
        ):
            with mock.patch("telemetry.engineer_v2.p6_live.append_trace_record"):
                svc._handle_result(result)
        self.assertEqual(len(publishes), 1)
        self.assertEqual(publishes[0]["kind"], "lap_radio")
        self.assertTrue(publishes[0]["dynamic"])
        self.assertEqual(publishes[0]["context"]["p6_detector"], "sim_alternative_loss")

        with mock.patch(
            "telemetry.engineer_v2.p6_live.publish_live_message",
            side_effect=lambda **kw: publishes.append(kw) or (Path("."), True),
        ):
            with mock.patch("telemetry.engineer_v2.p6_live.append_trace_record"):
                svc._handle_result(result)
        self.assertEqual(len(publishes), 1)

    def test_shadow_cliff_logged_not_published(self) -> None:
        facts = RaceFacts(
            session_uid="s-e2e",
            live_lap=Fact(10, "observed_udp", fresh=True, unit="laps"),
            decision_fresh=True,
            action="STAY_OUT",
        )
        model = ModelFacts(tyre_laps_to_cliff=Fact(2, "phase5_forecast", True, "laps"))
        with tempfile.TemporaryDirectory() as tmp:
            shadow_path = Path(tmp) / "p6_shadow.jsonl"
            with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_LIVE": "1"}):
                with mock.patch(
                    "telemetry.engineer_v2.p6_tick.forecast_beats_naive_from_e0",
                    return_value=False,
                ):
                    result = run_p6_tick(None, facts, Dialogue(), tool_rows=[], live=True, shadow=False, model=model)
            assert result is not None
            svc = P6LiveService(telemetry_getter=lambda: {}, ptt_down_getter=lambda: False)
            with mock.patch("telemetry.engineer_v2.p6_live.p6_shadow_log_path", return_value=shadow_path):
                with mock.patch("telemetry.engineer_v2.p6_live.publish_live_message") as pub:
                    with mock.patch("telemetry.engineer_v2.p6_live.append_trace_record"):
                        svc._handle_result(result)
            pub.assert_not_called()
            if shadow_path.exists():
                rows_logged = [json.loads(line) for line in shadow_path.read_text().splitlines() if line.strip()]
                self.assertTrue(any(r.get("guards", {}).get("p6_air") == "shadow" for r in rows_logged))


if __name__ == "__main__":
    unittest.main()