"""Replay clock injection. Defaults stay time.monotonic and time.sleep."""
from __future__ import annotations

import inspect
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.live_race_engineer import (  # noqa: E402
    InLapPulser,
    LiveOrchestrator,
    MemoryLapSource,
    MemoryProgress,
    run_loop,
)
from telemetry.race_state import get_race_start_rule, set_race_start_rule  # noqa: E402
from telemetry.replay.clock import (  # noqa: E402
    POLL_WAIT_NOTE,
    TIMING_NOTE,
    WALL_CLOCK_COMPONENTS,
    ReplayClock,
)
from telemetry import radio_orchestrator as ro  # noqa: E402


def _telemetry(session_time: float) -> dict:
    return {
        "session_uid": 42,
        "session_time": session_time,
        "lap": {"current_lap_num": 5},
        "player_car_index": 21,
        "car_damage": {},
        "session": {"total_laps": 50},
    }


def _pulse_times(speed: float) -> list[float]:
    clock = ReplayClock()
    session_time = {"t": 0.0}

    def fetch() -> dict:
        return _telemetry(session_time["t"])

    pulser = InLapPulser(interval_s=20.0, fetch=fetch, clock=clock)
    fired: list[float] = []
    with mock.patch("telemetry.live_race_engineer.radio_from_inlap", return_value=None):
        for step in range(0, 61):
            session_time["t"] = float(step)
            if step:
                clock.advance_session(1.0, speed=speed)
            if pulser.maybe_emit(emit=False) is not None:
                fired.append(session_time["t"])
    return fired


class ReplayClockTests(unittest.TestCase):
    def test_defaults_are_the_production_functions(self) -> None:
        run_signature = inspect.signature(run_loop)
        self.assertIs(run_signature.parameters["clock"].default, time.monotonic)
        self.assertIs(run_signature.parameters["sleep"].default, time.sleep)
        self.assertIs(inspect.signature(ro.orchestrate).parameters["clock"].default, time.monotonic)
        self.assertIs(inspect.signature(ro._gpt_enabled).parameters["clock"].default, time.monotonic)
        self.assertIs(inspect.signature(ro._note_failure).parameters["clock"].default, time.monotonic)
        self.assertIs(InLapPulser.__dataclass_fields__["clock"].default, time.monotonic)
        self.assertIs(LiveOrchestrator.__dataclass_fields__["clock"].default, time.monotonic)
        self.assertTrue(LiveOrchestrator.__dataclass_fields__["clock"].kw_only)
        self.assertIs(InLapPulser().clock, time.monotonic)

    def test_manual_and_session_advance_do_not_sleep(self) -> None:
        clock = ReplayClock()
        with mock.patch("time.sleep", side_effect=AssertionError("wall sleep")):
            self.assertEqual(clock.advance(5), 5)
            self.assertEqual(clock.advance_session(20, speed=10), 25)
            clock.sleep(1)
        self.assertEqual(clock(), 26)
        self.assertEqual(clock.sleeps, [1])
        self.assertEqual(clock.wall_delay(20, speed=10), 2)
        self.assertEqual(clock.wall_delay(20, speed=1), 20)
        with self.assertRaises(ValueError):
            clock.advance(-1)

    def test_pulser_fires_at_the_same_session_times_at_1x_and_10x(self) -> None:
        expected = [0.0, 20.0, 40.0, 60.0]
        self.assertEqual(_pulse_times(1), expected)
        self.assertEqual(_pulse_times(10), expected)

    def test_ten_x_changes_wall_delay_not_session_time(self) -> None:
        self.assertEqual(_pulse_times(1), _pulse_times(10))
        self.assertNotEqual(ReplayClock().wall_delay(20, speed=1), ReplayClock().wall_delay(20, speed=10))
        for name in WALL_CLOCK_COMPONENTS:
            self.assertIn(name, TIMING_NOTE)
        self.assertIn("1x", TIMING_NOTE)
        self.assertIn("10x", TIMING_NOTE)
        self.assertIn("LAP_RECORD_WAIT_POLLS", POLL_WAIT_NOTE)

    def test_planner_pause_uses_the_injected_clock(self) -> None:
        for speed in (1.0, 10.0):
            ro._failures = 0
            ro._paused_until = 0.0
            clock = ReplayClock()
            clock.advance_session(10, speed=speed)
            with mock.patch.dict("os.environ", {"F1_RADIO_PLANNER": "gpt"}):
                ro._note_failure("down", clock=clock)
                ro._note_failure("down", clock=clock)
                self.assertEqual(ro._paused_until, 10 + ro.PAUSE_S)
                self.assertFalse(ro._gpt_enabled(clock=clock))
                clock.advance_session(ro.PAUSE_S - 1, speed=speed)
                self.assertFalse(ro._gpt_enabled(clock=clock))
                clock.advance_session(1, speed=speed)
                self.assertTrue(ro._gpt_enabled(clock=clock))
            self.assertEqual(clock.wall_delay(ro.PAUSE_S, speed=speed), ro.PAUSE_S / speed)
        ro._failures = 0
        ro._paused_until = 0.0

    def test_run_loop_threads_clock_and_does_not_wall_sleep(self) -> None:
        seen: dict[str, object] = {}
        real_pulser = InLapPulser
        real_orch = LiveOrchestrator

        def pulser(*args, **kwargs):
            seen["pulser"] = kwargs.get("clock")
            return real_pulser(*args, **kwargs)

        def orch(*args, **kwargs):
            seen["orch"] = kwargs.get("clock")
            return real_orch(*args, **kwargs)

        clock = ReplayClock()
        slept: list[float] = []
        previous = get_race_start_rule()

        class Rec:
            def __init__(self, *args, **kwargs) -> None:
                self.enabled = False

            def drop_queued(self, **kwargs) -> int:
                return 0

        def factory(uid: int, vid: int) -> MemoryLapSource:
            return MemoryLapSource([], session_uid=uid, vehicle_idx=vid)

        try:
            with (
                mock.patch("telemetry.live_race_engineer.time.sleep", side_effect=AssertionError("wall sleep")),
                mock.patch("telemetry.live_race_engineer.fetch_live_telemetry", return_value=None),
                mock.patch("telemetry.live_race_engineer.InLapPulser", side_effect=pulser),
                mock.patch("telemetry.live_race_engineer.LiveOrchestrator", side_effect=orch),
                mock.patch("telemetry.live_race_engineer.load_bundle_excluding", return_value=None),
                mock.patch("telemetry.live_race_engineer.load_strategy_excluding", return_value=(None, None)),
                mock.patch("telemetry.live_race_engineer.session_pit_loss", return_value=None),
                mock.patch("telemetry.live_race_engineer.load_next_stint_excluding", return_value=None),
                mock.patch("telemetry.live_race_engineer.load_fresh_pace_excluding", return_value=None),
                mock.patch("telemetry.live_race_engineer.load_pit_window", return_value=None),
                mock.patch("telemetry.live_race_engineer.SnapshotRecorder", Rec),
                mock.patch("telemetry.live_race_engineer.drop_stale_queued_messages", return_value=0),
            ):
                code = run_loop(
                    session_uid=11,
                    vehicle_idx=21,
                    poll_interval=0.25,
                    from_lap=None,
                    once=False,
                    progress=MemoryProgress(),
                    source_factory=factory,
                    diagnose=False,
                    max_polls=1,
                    clock=clock,
                    sleep=slept.append,
                )
        finally:
            set_race_start_rule(previous)
        self.assertEqual(code, 0)
        self.assertIs(seen["pulser"], clock)
        self.assertIs(seen["orch"], clock)
        self.assertEqual(slept, [])

    def test_default_sleep_runs_an_idle_poll(self) -> None:
        previous = get_race_start_rule()
        try:
            with (
                mock.patch("telemetry.live_race_engineer.fetch_live_telemetry", return_value=None),
                mock.patch("telemetry.live_race_engineer.InLapPulser.maybe_emit", return_value=None),
            ):
                code = run_loop(
                    session_uid=None,
                    vehicle_idx=None,
                    poll_interval=0.0,
                    from_lap=None,
                    once=False,
                    progress=MemoryProgress(),
                    diagnose=False,
                    max_polls=2,
                )
        finally:
            set_race_start_rule(previous)
        self.assertEqual(code, 0)


class PublishClockTests(unittest.TestCase):
    def test_publish_radio_passes_the_clock(self) -> None:
        from telemetry.live_race_engineer import publish_radio

        clock = ReplayClock()
        radio = {
            "speak": True,
            "radio_line": "Stay out.",
            "lap": 4,
            "importance": 3,
            "action": "STAY_OUT",
        }
        with (
            mock.patch("telemetry.live_race_engineer.commit_radio"),
            mock.patch("telemetry.live_race_engineer.publish_live_message"),
            mock.patch(
                "telemetry.live_race_engineer.orchestrate",
                return_value={"clips": [], "text": None, "planner": "rules"},
            ) as planned,
        ):
            publish_radio(radio, kind="lap_radio", clock=clock)
        self.assertIs(planned.call_args.kwargs["clock"], clock)


if __name__ == "__main__":
    unittest.main()
