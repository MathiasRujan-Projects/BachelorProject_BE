"""Session lifecycle recovery. Replay scripts, no production database.

Red flag, restart and a missing packet must not stall the engineer, and must
not decide a lap twice or repeat a pit call. Phase 5 is stubbed with a fixed
plan so the test is the orchestrator, not the strategy model.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.decision_replay import (  # noqa: E402
    assert_unique_lap_decisions,
    load_recovery_fixture,
)
from telemetry.live_race_engineer import (  # noqa: E402
    LAP_RECORD_WAIT_POLLS,
    InLapPulser,
    LiveOrchestrator,
    MemoryLapSource,
    MemoryProgress,
    drop_stale_queued_messages,
    lap_record_disposition,
)
from telemetry.race_state import LapSnapshot  # noqa: E402
from telemetry.track_status import PHASE_SC, TrackEvent, TrackStatusWatcher  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _stay_out_sim(current, *_args, **_kwargs) -> dict:
    return {
        "available": True,
        "lap_number": current.lap_number,
        "total_laps": 36,
        "box_this_lap": False,
        "best": {"stops": [{"lap": 24, "compound_name": "C5"}], "repair_front_wing": False},
        "alternatives": [],
        "box_now_vs_stay_ms": 8700,
        "pit_window": {
            "call": "STAY_OUT",
            "reason": "in_or_before_window",
            "window": {"first_lap": 24, "last_lap": 24},
            "target_lap": 24,
            "delay_cost_ms": -8700,
            "box_threshold_ms": 0,
            "box_threshold_source": "test",
        },
        "state": {"slope_ms_per_lap": 100.0, "wear_rate_pct": 3.0},
    }


def _box_on(lap_number: int):
    def sim(current, *_args, **_kwargs) -> dict:
        box = current.lap_number == lap_number
        plan = _stay_out_sim(current)
        plan["box_this_lap"] = box
        plan["pit_window"] = dict(plan["pit_window"])
        plan["pit_window"]["call"] = "BOX" if box else "STAY_OUT"
        return plan

    return sim


def _snap(script: dict, lap: int, step: dict) -> LapSnapshot:
    n = int(lap)
    compound = step.get("compound", 18)
    return LapSnapshot(
        session_uid=int(script["session_uid"]),
        vehicle_idx=int(script["vehicle_idx"]),
        lap_number=n,
        track=script.get("track"),
        lap_time_ms=int(step["lap_time_ms"]),
        is_outlap=bool(step.get("is_outlap", False)),
        is_inlap=False,
        compound_at_start=int(compound),
        tyre_age_at_start=0 if step.get("is_outlap") else n - 1,
        fuel_at_start_kg=70.0,
        fuel_at_end_kg=68.8,
        fuel_consumed_kg=1.2,
        stint_id=int(step.get("stint_id", 1)),
        lap_in_stint=int(step.get("lap_in_stint", n)),
        wear_avg_start=8.0,
        wear_avg_end=10.0,
        wear_delta_avg=2.0,
        pit_this_lap=False,
        had_safety_car=False,
        start_position=3,
        end_position=3,
        positions_gained=0,
        weather=0,
        track_temperature=31,
        air_temperature=24,
    )


class DispositionTests(unittest.TestCase):
    def test_a_hole_behind_a_later_lap_is_skipped_at_once(self) -> None:
        self.assertEqual(
            lap_record_disposition(lap=17, newest=19, waited_polls=1, has_record=False, abandon_before=None),
            "skip",
        )

    def test_the_newest_lap_waits_then_skips(self) -> None:
        self.assertEqual(
            lap_record_disposition(lap=18, newest=18, waited_polls=1, has_record=False, abandon_before=None),
            "wait",
        )
        self.assertEqual(
            lap_record_disposition(
                lap=18,
                newest=18,
                waited_polls=LAP_RECORD_WAIT_POLLS,
                has_record=False,
                abandon_before=None,
            ),
            "skip",
        )

    def test_a_record_is_processed_and_a_restart_abandons_the_hole(self) -> None:
        self.assertEqual(
            lap_record_disposition(lap=18, newest=18, waited_polls=1, has_record=True, abandon_before=19),
            "process",
        )
        self.assertEqual(
            lap_record_disposition(lap=18, newest=18, waited_polls=1, has_record=False, abandon_before=19),
            "skip",
        )
        self.assertEqual(
            lap_record_disposition(lap=19, newest=19, waited_polls=1, has_record=False, abandon_before=19),
            "wait",
        )


class RecoveryReplayTests(unittest.TestCase):
    def setUp(self) -> None:
        self._patches = [
            mock.patch("telemetry.live_race_engineer.forecast", return_value={"available": False}),
            mock.patch("telemetry.live_race_engineer.simulate", side_effect=_stay_out_sim),
        ]
        for patch in self._patches:
            patch.start()
        for patch in self._patches:
            self.addCleanup(patch.stop)

    def _play(self, script: dict, *, sim=None) -> list[tuple]:
        if sim is not None:
            with mock.patch("telemetry.live_race_engineer.simulate", side_effect=sim):
                return self._drive(script)
        return self._drive(script)

    def _drive(self, script: dict) -> list[tuple]:
        snaps: list[LapSnapshot] = []
        src = MemoryLapSource(
            snaps,
            session_uid=int(script["session_uid"]),
            vehicle_idx=int(script["vehicle_idx"]),
            total_laps=int(script["total_laps"]),
        )
        orch = LiveOrchestrator(
            source=src,
            progress=MemoryProgress(),
            bundle=None,
            emit=False,
            strategy_prior=object(),
        )
        decided: list[tuple] = []
        for step in script["steps"]:
            op = step["op"]
            if op == "seed":
                orch.progress.set(src.session_uid, src.vehicle_idx, int(step["last_processed"]))
            elif op == "complete":
                for lap in step["laps"]:
                    src._all.append(_snap(script, int(lap), step))
                    src.complete(int(lap))
            elif op == "complete_untimed":
                src.complete(int(step["lap"]))
            elif op == "red_flag":
                orch.note_track_event(TrackEvent("red_flag", "red", lap=int(step["lap"]), session_time=1.0))
            elif op == "restart":
                orch.note_track_event(TrackEvent("restart", "green", lap=int(step["lap"]), session_time=2.0))
            elif op == "read_failure":
                src.fail_newest = True
            elif op == "hide_completed":
                src.hide_completed = True
            elif op == "show_completed":
                src.hide_completed = False
                src.fail_newest = False
            elif op == "tick":
                src.fail_newest = False if step.get("clear_failure") else src.fail_newest
                if op == "tick" and step.get("clear_failure"):
                    src.fail_newest = False
                out = orch.tick()
                if step.get("op") == "tick" and "read_failure" == step.get("after"):
                    src.fail_newest = False
                laps = [r.lap_number for r in out]
                self.assertEqual(laps, step["expect"], step)
                if "last" in step:
                    self.assertEqual(orch.last_processed_lap, step["last"], step)
                if step.get("rewound") is False:
                    self.assertIsNone(orch.rewound_to, step)
                for result in out:
                    call = (result.strategy or {}).get("call")
                    decided.append((src.session_uid, result.lap_number, result.decision.get("action"), call))
                src.fail_newest = False
            else:
                raise AssertionError(f"unknown step {op}")
        assert_unique_lap_decisions([(uid, lap) for uid, lap, _action, _call in decided])
        return decided

    def test_austria_red_flag_restart_does_not_stall_or_repeat(self) -> None:
        script = load_recovery_fixture(FIXTURES / "austria_red_flag_recovery.json")
        decided = self._play(script)
        laps = [lap for _uid, lap, _action, _call in decided]
        self.assertEqual(laps, [14, 15, 16, 19, 20, 21])
        self.assertNotIn(17, laps)
        self.assertNotIn(18, laps)
        self.assertTrue(all(call == "STAY_OUT" for _u, _l, _a, call in decided))
        self.assertEqual([a for _u, lap, a, _c in decided if lap == 19], ["NOT_AVAILABLE"])
        racing = [a for _u, lap, a, _c in decided if lap in (14, 15, 16, 20, 21)]
        self.assertTrue(racing)
        self.assertTrue(all(a != "BOX" for a in racing))

    def test_a_box_on_the_lap_before_the_flag_is_not_repeated(self) -> None:
        script = load_recovery_fixture(FIXTURES / "austria_red_flag_recovery.json")
        decided = self._play(script, sim=_box_on(16))
        boxes = [lap for _u, lap, _a, call in decided if call == "BOX"]
        self.assertEqual(boxes, [16])
        later = [call for _u, lap, _a, call in decided if lap >= 19]
        self.assertTrue(later)
        self.assertTrue(all(call == "STAY_OUT" for call in later))

    def test_barcelona_gap_is_not_a_flashback(self) -> None:
        script = load_recovery_fixture(FIXTURES / "barcelona_gap_recovery.json")
        decided = self._play(script)
        self.assertEqual([lap for _u, lap, _a, _c in decided], [1, 2, 3])

    def test_fixture_without_steps_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text("[]", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_recovery_fixture(path)


class TimeoutAndGapTests(unittest.TestCase):
    def _orch(self, laps: list[int]) -> tuple[LiveOrchestrator, MemoryLapSource]:
        snaps = [
            LapSnapshot(
                session_uid=99,
                vehicle_idx=21,
                lap_number=n,
                track="Austria",
                lap_time_ms=80_000 + n,
                compound_at_start=18,
                tyre_age_at_start=n - 1,
                stint_id=1,
                lap_in_stint=n,
                fuel_consumed_kg=1.2,
                wear_delta_avg=1.8,
            )
            for n in laps
        ]
        src = MemoryLapSource(snaps, session_uid=99, vehicle_idx=21, total_laps=36)
        orch = LiveOrchestrator(source=src, progress=MemoryProgress(), bundle=None, emit=False)
        return orch, src

    def test_newest_untimed_lap_is_skipped_after_the_wait_budget(self) -> None:
        orch, src = self._orch([])
        orch.progress.set(99, 21, 15)
        src.complete(16)
        with mock.patch("telemetry.live_race_engineer.decide", side_effect=AssertionError("no decision")):
            for _ in range(LAP_RECORD_WAIT_POLLS - 1):
                self.assertEqual(orch.tick(), [])
                self.assertEqual(orch.last_processed_lap, 15)
            self.assertEqual(orch.tick(), [])
        self.assertEqual(orch.last_processed_lap, 16)
        self.assertIn((99, 21, 16), orch._skipped)
        src._all.append(
            LapSnapshot(
                session_uid=99,
                vehicle_idx=21,
                lap_number=16,
                lap_time_ms=81_000,
                compound_at_start=18,
                stint_id=1,
                lap_in_stint=16,
            )
        )
        src.complete(17)
        src._all.append(
            LapSnapshot(
                session_uid=99,
                vehicle_idx=21,
                lap_number=17,
                lap_time_ms=81_200,
                compound_at_start=18,
                stint_id=1,
                lap_in_stint=17,
            )
        )
        out = orch.tick()
        self.assertEqual([r.lap_number for r in out], [17])

    def test_one_missing_read_does_not_rewind_or_redecide(self) -> None:
        orch, src = self._orch([12, 13])
        src.complete(13)
        first = orch.tick()
        self.assertEqual([r.lap_number for r in first], [12, 13])
        src.hide_completed = True
        self.assertEqual(orch.tick(), [])
        self.assertIsNone(orch.rewound_to)
        self.assertEqual(orch.last_processed_lap, 13)
        self.assertEqual(src.discarded_after, [])
        src.hide_completed = False
        self.assertEqual(orch.tick(), [])
        self.assertIsNone(orch.rewound_to)
        self.assertEqual([r.lap_number for r in orch.tick()], [])

    def test_a_failed_read_is_a_gap(self) -> None:
        orch, src = self._orch([12])
        src.complete(12)
        orch.tick()
        src.fail_newest = True
        self.assertEqual(orch.tick(), [])
        self.assertGreaterEqual(orch.gap_polls, 1)
        self.assertIsNone(orch.rewound_to)
        self.assertEqual(orch.last_processed_lap, 12)
        src.fail_newest = False
        self.assertEqual(orch.tick(), [])

    def test_the_same_lap_is_not_decided_twice_in_one_session(self) -> None:
        orch, src = self._orch([12, 13])
        src.complete(13)
        self.assertEqual([r.lap_number for r in orch.tick()], [12, 13])
        orch.progress.set(99, 21, 11)
        self.assertEqual(orch.tick(), [])
        self.assertEqual(orch.last_processed_lap, 13)


class RadioAndLoopTests(unittest.TestCase):
    def test_a_queued_box_is_dropped_on_the_red_flag_and_not_spoken_again(self) -> None:
        from telemetry.live_message_feed import publish_live_message, read_live_messages

        tel = {
            "session_uid": 99,
            "player_car_index": 21,
            "lap": {"current_lap_num": 17},
            "session": {"track_name": "Austria", "total_laps": 36},
            "fuel": {"in_tank": 40.0},
            "tyre_data": {"tyre_age_laps": 10},
            "race_state": {"lap_number": 17, "position": 4},
            "car_damage": {},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "live_messages.json"
            publish_live_message(
                lap_number=16,
                text="Box, box.",
                action="BOX",
                session_uid=99,
                vehicle_idx=21,
                path=path,
                speak=True,
            )
            publish_live_message(
                lap_number=16,
                text="Stay out.",
                action="STAY_OUT",
                session_uid=99,
                path=path,
                speak=True,
            )
            dropped = drop_stale_queued_messages(drop_actions={"BOX"}, path=path)
            self.assertEqual(dropped, 1)
            rows = read_live_messages(path)["messages"]
            by_action = {m["action"]: m["playback"] for m in rows}
            self.assertEqual(by_action["BOX"], "skipped")
            self.assertEqual(by_action["STAY_OUT"], "queued")

            clock = {"t": 0.0}
            pulser = InLapPulser(interval_s=20.0, fetch=lambda: tel, clock=lambda: clock["t"])
            pulser.last_decision = {"action": "BOX"}
            pulser.clear_carried_box()
            spoken = pulser.maybe_emit(emit=False)
            self.assertIsNotNone(spoken)
            self.assertNotEqual(spoken.decision.get("action"), "BOX")
            pulser.resume_after_interruption()
            clock["t"] = 1.0
            again = pulser.maybe_emit(emit=False)
            self.assertIsNotNone(again)
            self.assertNotEqual(again.decision.get("action"), "BOX")

    def test_a_new_session_drops_the_old_queue(self) -> None:
        from telemetry.live_message_feed import publish_live_message, read_live_messages

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "live_messages.json"
            publish_live_message(lap_number=10, text="old box", action="BOX", session_uid=1, path=path)
            # drop_stale reads the default path unless we pass path. The loop uses the default,
            # so this test calls the helper the loop calls.
            dropped = drop_stale_queued_messages(other_than=2, path=path)
            self.assertEqual(dropped, 1)
            self.assertEqual(read_live_messages(path)["messages"][0]["playback"], "skipped")

    def test_a_telemetry_gap_keeps_the_session_and_a_real_change_switches(self) -> None:
        from telemetry import live_race_engineer as lre

        snaps = {
            11: [
                LapSnapshot(
                    session_uid=11,
                    vehicle_idx=21,
                    lap_number=n,
                    track="Austria",
                    lap_time_ms=80_000,
                    compound_at_start=18,
                    stint_id=1,
                    lap_in_stint=n,
                    fuel_consumed_kg=1.2,
                    wear_delta_avg=1.5,
                )
                for n in (1, 2)
            ],
            22: [
                LapSnapshot(
                    session_uid=22,
                    vehicle_idx=21,
                    lap_number=1,
                    track="Catalunya",
                    lap_time_ms=77_693,
                    compound_at_start=17,
                    stint_id=1,
                    lap_in_stint=1,
                    fuel_consumed_kg=1.2,
                    wear_delta_avg=1.5,
                )
            ],
        }
        made: list[LiveOrchestrator] = []
        real = lre.LiveOrchestrator

        def build(*args, **kwargs):
            orch = real(*args, **kwargs)
            orch.emit = False
            bound = orch.tick

            def wrapped():
                out = bound()
                seen.extend((orch.source.session_uid, r.lap_number) for r in out)
                return out

            orch.tick = wrapped  # type: ignore[method-assign]
            made.append(orch)
            return orch

        class Rec:
            def __init__(self, *args, **kwargs):
                self.enabled = False
                self.items = [{"session_uid": 11, "completed_lap": 1}]

            def drop_queued(self, **kwargs):
                n = len(self.items)
                self.items.clear()
                return n

            def submit(self, snap):
                self.items.append(snap)
                return "queued"

        polls = [
            {"session_uid": 11, "player_car_index": 21},
            None,
            {"session_uid": 11, "player_car_index": 21},
            {"session_uid": 22, "player_car_index": 21},
        ]
        seen: list[tuple] = []

        def factory(uid, vid):
            src = MemoryLapSource(snaps[uid], session_uid=uid, vehicle_idx=vid, total_laps=36)
            for snap in snaps[uid]:
                src.complete(snap.lap_number)
            return src

        with (
            mock.patch.object(lre, "fetch_live_telemetry", side_effect=polls),
            mock.patch.object(lre, "LiveOrchestrator", side_effect=build),
            mock.patch.object(lre, "load_bundle_excluding", return_value=None),
            mock.patch.object(lre, "load_strategy_excluding", return_value=(None, None)),
            mock.patch.object(lre, "session_pit_loss", return_value=None),
            mock.patch.object(lre, "load_next_stint_excluding", return_value=None),
            mock.patch.object(lre, "load_fresh_pace_excluding", return_value=None),
            mock.patch.object(lre, "load_pit_window", return_value=None),
            mock.patch.object(lre, "SnapshotRecorder", Rec),
            mock.patch.object(lre, "ShadowStrategyWorker", return_value=mock.Mock()),
            mock.patch.object(lre.InLapPulser, "maybe_emit", return_value=None),
            mock.patch.object(lre, "drop_stale_queued_messages", return_value=0),
        ):
            lre.run_loop(
                session_uid=None,
                vehicle_idx=None,
                poll_interval=0.0,
                from_lap=None,
                once=False,
                progress=MemoryProgress(),
                source_factory=factory,
                diagnose=False,
                max_polls=4,
            )

        self.assertEqual([o.source.session_uid for o in made], [11, 22])
        self.assertEqual(made[0].gap_polls, 1)
        assert_unique_lap_decisions(seen)
        self.assertEqual(seen.count((11, 1)), 1)
        self.assertEqual(seen.count((11, 2)), 1)
        self.assertEqual(seen.count((22, 1)), 1)
        self.assertEqual(made[0].snapshot_recorder.items, [])

    def test_a_gap_packet_does_not_end_a_safety_car(self) -> None:
        from telemetry.live_race_engineer import react_to_track_events

        watcher = TrackStatusWatcher(debounce=1)
        green = {
            "session_uid": 111,
            "session_time": 1.0,
            "lap": {"current_lap_num": 10},
            "session_data": {"safety_car_status": 0},
            "events_recent": [],
        }
        safety = dict(green)
        safety["session_data"] = {"safety_car_status": 1}
        safety["session_time"] = 2.0
        with mock.patch("telemetry.live_race_engineer.publish_radio"), mock.patch(
            "telemetry.live_race_engineer.read_brief", return_value={}
        ):
            react_to_track_events(watcher, green)
            react_to_track_events(watcher, safety)
            held = react_to_track_events(
                watcher,
                {"session_uid": 0, "session_data": {"safety_car_status": 0}},
            )
        self.assertEqual(held, [])
        self.assertEqual(watcher.phase, PHASE_SC)


if __name__ == "__main__":
    unittest.main()
