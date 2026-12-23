"""P6-6 shadow tick and sim_alternative_loss detector."""
from __future__ import annotations

import os
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_RADIO_PLANNER", "rules")

from telemetry.engineer_v2.contract import Dialogue, Fact, RaceFacts, Utterance
from telemetry.engineer_v2.model_facts import ModelFacts
from telemetry.engineer_v2.p6_tick import (
    P6TickThread,
    collect_p6_candidates,
    detect_forecast_tyre_cliff,
    p6_shadow_enabled,
    run_p6_tick,
)
from telemetry.engineer_v2.trace import validate_trace_record
from telemetry.session_lifecycle import LIVE_CONFIRMED
from tests.test_engineer_v2_undercut_speech import _tool_rows, _undercut_session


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
        session = _undercut_session()
        rows = _tool_rows(session)
        result = run_p6_tick(None, facts, Dialogue(), tool_rows=rows, shadow=True)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertFalse(result.published)
        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(result.candidates[0].detector_id, "sim_alternative_loss")
        self.assertIn("2.4", result.spoken_text)
        self.assertEqual(result.trace_record["kind"], "proactive_p6")
        self.assertIsNone(result.trace_record.get("fallback_reason"))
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
            decision_fresh=True,
            action="STAY_OUT",
        )
        session = _undercut_session(alternative_loss_s=3.0)
        rows = _tool_rows(session)
        result = run_p6_tick(prev, now, Dialogue(), tool_rows=rows, shadow=True)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result.utterances)
        self.assertIn("1.5", result.spoken_text)

    def test_p6_tick_notes_policy_fuel_for_respeak_baseline(self) -> None:
        dialogue = Dialogue()
        prev = RaceFacts(
            session_uid="race-p6",
            fuel_surplus_laps=Fact(3.0, "live_udp", fresh=True, unit="laps"),
            live_lap=Fact(10, "observed_udp", fresh=True, unit="laps"),
        )
        now = RaceFacts(
            session_uid="race-p6",
            fuel_surplus_laps=Fact(1.2, "live_udp", fresh=True, unit="laps"),
            live_lap=Fact(10, "observed_udp", fresh=True, unit="laps"),
            decision_fresh=True,
            action="STAY_OUT",
        )
        first = run_p6_tick(prev, now, dialogue, tool_rows=[], shadow=True)
        self.assertIsNotNone(first)
        assert first is not None
        self.assertTrue(first.spoken_text)
        self.assertIsNotNone(dialogue.spoken_value("fuel", "fuel_surplus_laps"))
        steady = RaceFacts(
            session_uid="race-p6",
            fuel_surplus_laps=Fact(1.1, "live_udp", fresh=True, unit="laps"),
            live_lap=Fact(11, "observed_udp", fresh=True, unit="laps"),
            decision_fresh=True,
            action="STAY_OUT",
        )
        again = run_p6_tick(now, steady, dialogue, tool_rows=[], shadow=True)
        self.assertIsNotNone(again)
        assert again is not None
        fuel_lines = [u for u in again.utterances if u.topic == "fuel"]
        self.assertEqual(fuel_lines, [])

    def _model_cliff(self, laps: int = 2) -> ModelFacts:
        return ModelFacts(
            tyre_laps_to_cliff=Fact(laps, "phase5_forecast", True, "laps"),
        )

    def test_forecast_cliff_shadow_without_e0(self) -> None:
        cand, reason = detect_forecast_tyre_cliff(self._facts(), self._model_cliff(2))
        self.assertIsNone(reason)
        assert cand is not None
        self.assertEqual(cand.disposition, "shadow")
        self.assertIn("e0_gate=blocked", cand.evidence)

    def _forecast_rows(self, laps: int = 2) -> list[dict]:
        return [
            {
                "name": "forecast_outlook",
                "available": True,
                "result": {"tyre_laps_to_cliff": laps, "beats_naive": False},
            }
        ]

    def test_forecast_cliff_tick_records_shadow_candidate(self) -> None:
        with mock.patch(
            "telemetry.engineer_v2.p6_tick.forecast_beats_naive_from_e0",
            return_value=False,
        ):
            result = run_p6_tick(
                None,
                self._facts(),
                Dialogue(),
                shadow=True,
                model=self._model_cliff(2),
                tool_rows=self._forecast_rows(2),
            )
        assert result is not None
        cliff = [row for row in result.candidates if row.detector_id == "forecast_tyre_cliff"]
        self.assertEqual(len(cliff), 1)
        self.assertEqual(cliff[0].disposition, "shadow")
        self.assertEqual(result.spoken_text, "")

    def test_forecast_cliff_spoken_when_e0_passes(self) -> None:
        with mock.patch(
            "telemetry.engineer_v2.p6_tick.forecast_beats_naive_from_e0",
            return_value=True,
        ):
            result = run_p6_tick(
                None,
                self._facts(),
                Dialogue(),
                shadow=True,
                model=self._model_cliff(2),
                tool_rows=self._forecast_rows(2),
            )
        assert result is not None
        self.assertIn("cliff", result.spoken_text.lower())
        self.assertEqual(result.trace_record["guards"]["grounding"], "passed")
        self.assertEqual(result.trace_record["models_used"][0]["name"], "phase5_forecast")

    def test_thread_passes_model_for_cliff_candidate(self) -> None:
        model = self._model_cliff(2)
        facts = self._facts()
        rows = self._forecast_rows(2)
        seen: list[str] = []

        def read_inputs():
            return None, facts, Dialogue(), False, rows, model

        def on_result(result) -> None:
            for row in result.candidates:
                seen.append(row.detector_id)

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_SHADOW": "1"}):
            with mock.patch(
                "telemetry.engineer_v2.p6_tick.forecast_beats_naive_from_e0",
                return_value=False,
            ):
                tick = P6TickThread(tick_s=0.05, read_inputs=read_inputs, on_result=on_result)
                tick.start()
                deadline = time.monotonic() + 2.0
                while "forecast_tyre_cliff" not in seen and time.monotonic() < deadline:
                    time.sleep(0.05)
                tick.stop()
        self.assertIn("forecast_tyre_cliff", seen)

    def test_gate_rejects_direction_mismatch(self) -> None:
        session = _undercut_session(plan="lap 30 C4", alternative="lap 35 C4")
        rows = _tool_rows(session, eval_lap=35)
        candidates, reason = collect_p6_candidates(self._facts(), tool_rows=rows)
        self.assertEqual(candidates, [])
        self.assertEqual(reason, "direction_mismatch")

    def test_gate_rejects_direction_unknown(self) -> None:
        session = _undercut_session(plan="no stop", alternative="lap 32 C4")
        rows = _tool_rows(session)
        candidates, reason = collect_p6_candidates(self._facts(), tool_rows=rows)
        self.assertEqual(candidates, [])
        self.assertEqual(reason, "direction_unknown")

    def test_gate_rejects_bool_alternative_loss(self) -> None:
        session = _undercut_session()
        rows = _tool_rows(session)
        for row in rows:
            if row["name"] == "strategy_alternatives":
                row["result"]["alternative_loss_s"] = True
        candidates, reason = collect_p6_candidates(self._facts(), tool_rows=rows)
        self.assertEqual(candidates, [])
        self.assertEqual(reason, "sim_figure_missing")

    def test_trace_records_gate_reason_when_rejected(self) -> None:
        session = _undercut_session(plan="no stop", alternative="lap 32 C4")
        rows = _tool_rows(session)
        result = run_p6_tick(None, self._facts(), Dialogue(), tool_rows=rows, shadow=True)
        assert result is not None
        self.assertEqual(result.candidates, [])
        self.assertEqual(result.trace_record.get("fallback_reason"), "direction_unknown")

    def test_stale_brief_records_brief_stale(self) -> None:
        facts = self._facts()
        facts.decision_fresh = False
        session = _undercut_session()
        rows = _tool_rows(session)
        candidates, reason = collect_p6_candidates(facts, tool_rows=rows)
        self.assertEqual(candidates, [])
        self.assertEqual(reason, "brief_stale")
        result = run_p6_tick(None, facts, Dialogue(), tool_rows=rows, shadow=True)
        assert result is not None
        self.assertEqual(result.trace_record.get("fallback_reason"), "brief_stale")

    def test_negative_sim_margin_described_as_faster(self) -> None:
        facts = self._facts()
        session = _undercut_session(alternative_loss_s=-1.5)
        rows = _tool_rows(session)
        result = run_p6_tick(None, facts, Dialogue(), tool_rows=rows, shadow=True)
        assert result is not None
        self.assertEqual(len(result.candidates), 1)
        self.assertIn("faster", result.candidates[0].spoken_candidate)
        self.assertIn("1.5", result.spoken_text)
        self.assertNotIn("slower", result.spoken_text)


class P6TickThreadTests(unittest.TestCase):
    def test_thread_invokes_callback_when_shadow_on(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        session = _undercut_session()
        rows = _tool_rows(session)
        hits: list[str] = []
        ready = threading.Event()

        def read_inputs():
            ready.set()
            return None, facts, Dialogue(), False, rows, None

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
        self.assertIn("2.4", hits[0])

    def test_thread_survives_read_inputs_error(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        session = _undercut_session()
        rows = _tool_rows(session)
        calls = {"n": 0}
        errors: list[BaseException] = []
        hits: list[str] = []

        def read_inputs():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("transient")
            return None, facts, Dialogue(), False, rows, None

        def on_result(result) -> None:
            hits.append(result.spoken_text)

        def on_error(exc: BaseException) -> None:
            errors.append(exc)

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_SHADOW": "1"}):
            tick = P6TickThread(
                tick_s=0.05,
                read_inputs=read_inputs,
                on_result=on_result,
                on_error=on_error,
            )
            start = time.monotonic()
            tick.start()
            deadline = time.monotonic() + 3.0
            while not hits and time.monotonic() < deadline:
                time.sleep(0.05)
            tick.stop()
            elapsed_stop = time.monotonic() - start
        self.assertEqual(len(errors), 1)
        self.assertEqual(tick.tick_errors, 1)
        self.assertTrue(hits)
        self.assertLess(elapsed_stop, 2.5)

    def test_on_error_callback_failure_does_not_stop_thread(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        session = _undercut_session()
        rows = _tool_rows(session)
        hits: list[str] = []
        calls = {"n": 0}

        def read_inputs():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("transient")
            return None, facts, Dialogue(), False, rows, None

        def on_result(result) -> None:
            hits.append(result.spoken_text)

        def on_error(_exc: BaseException) -> None:
            raise ValueError("on_error broke")

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_SHADOW": "1"}):
            tick = P6TickThread(
                tick_s=0.05,
                read_inputs=read_inputs,
                on_result=on_result,
                on_error=on_error,
            )
            tick.start()
            deadline = time.monotonic() + 3.0
            while not hits and time.monotonic() < deadline:
                time.sleep(0.05)
            tick.stop()
        self.assertTrue(hits)

    def test_stop_keeps_handle_when_read_inputs_blocks(self) -> None:
        facts = RaceFacts(session_uid="t", decision_fresh=True, action="STAY_OUT")
        entered = threading.Event()
        gate = threading.Lock()
        gate.acquire()

        def read_inputs():
            entered.set()
            gate.acquire()
            return None, facts, Dialogue(), False, [], None

        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_P6_SHADOW": "1"}):
            tick = P6TickThread(tick_s=0.05, read_inputs=read_inputs)
            tick.start()
            self.assertTrue(entered.wait(1.0))
            tick.stop()
            self.assertTrue(tick.thread_alive)
        gate.release()


if __name__ == "__main__":
    unittest.main()