"""P6-6 shadow tick and sim_alternative_loss detector."""
from __future__ import annotations

import os
import threading
import time
import unittest
from unittest import mock

from telemetry.engineer_v2.contract import Dialogue, Fact, RaceFacts, Utterance
from telemetry.engineer_v2.p6_tick import (
    P6TickThread,
    collect_p6_candidates,
    p6_shadow_enabled,
    run_p6_tick,
)
from telemetry.engineer_v2.trace import validate_trace_record
from telemetry.session_lifecycle import LIVE_CONFIRMED


class P6ShadowFlagTests(unittest.TestCase):
    def test_shadow_defaults_off(self) -> None:
        env = os.environ.copy()
        env.pop("F1_ENGINEER_V2_P6_SHADOW", None)
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(p6_shadow_enabled())

    def test_shadow_on_values(self) -> None:
        for value in ("1", "true", "yes", "on"):
            with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_SHADOW": value}):
                self.assertTrue(p6_shadow_enabled())


class P6TickTests(unittest.TestCase):
    def _facts(self) -> RaceFacts:
        return RaceFacts(
            session_uid="race-p6",
            lifecycle_phase=LIVE_CONFIRMED,
            bound_to_session=True,
            live_lap=Fact(18, "observed_udp", fresh=True, unit="laps"),
            decision_fresh=True,
            action="STAY_OUT",
            target_lap=35,
        )

    def test_run_tick_returns_none_when_shadow_off(self) -> None:
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_SHADOW": "0"}, clear=False):
            self.assertIsNone(run_p6_tick(None, self._facts(), Dialogue()))

    def test_sim_alternative_loss_candidate_and_trace(self) -> None:
        facts = self._facts()
        result = run_p6_tick(None, facts, Dialogue(), alternative_loss_s=2.4, shadow=True)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertFalse(result.published)
        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(result.candidates[0].detector_id, "sim_alternative_loss")
        self.assertIn("2.4", result.spoken_text)
        self.assertEqual(result.trace_record["kind"], "proactive_p6")
        self.assertEqual(validate_trace_record(result.trace_record), [])

    def test_policy_utterance_preferred_over_sim_candidate(self) -> None:
        prev = RaceFacts(
            session_uid="race-p6",
            gap_ahead_s=Fact(2.5, "observed_udp", fresh=True, unit="s"),
            live_lap=Fact(5, "observed_udp", fresh=True, unit="laps"),
        )
        now = RaceFacts(
            session_uid="race-p6",
            gap_ahead_s=Fact(1.5, "observed_udp", fresh=True, unit="s"),
            live_lap=Fact(5, "observed_udp", fresh=True, unit="laps"),
        )
        result = run_p6_tick(prev, now, Dialogue(), alternative_loss_s=3.0, shadow=True)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result.utterances)
        self.assertIn("1.5", result.spoken_text)

    def test_collect_skips_low_loss(self) -> None:
        facts = self._facts()
        self.assertEqual(collect_p6_candidates(facts, alternative_loss_s=1.0), [])


class P6TickThreadTests(unittest.TestCase):
    def test_thread_invokes_callback_when_shadow_on(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        hits: list[str] = []
        ready = threading.Event()

        def read_inputs():
            ready.set()
            return None, facts, Dialogue(), False, 2.5

        def on_result(result) -> None:
            hits.append(result.spoken_text)

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_SHADOW": "1"}):
            tick = P6TickThread(tick_s=0.05, read_inputs=read_inputs, on_result=on_result)
            tick.start()
            self.assertTrue(ready.wait(1.0))
            deadline = time.monotonic() + 2.0
            while not hits and time.monotonic() < deadline:
                time.sleep(0.05)
            tick.stop()
        self.assertTrue(hits)
        self.assertIn("2.5", hits[0])


if __name__ == "__main__":
    unittest.main()