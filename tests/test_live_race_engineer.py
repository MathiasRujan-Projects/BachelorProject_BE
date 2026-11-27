"""PHASE 4.1 live Race Engineer: trigger, idempotency, leakage, formatter."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.decision_engine import GapContext  # noqa: E402
from telemetry.live_diagnostics import JsonlLog  # noqa: E402
from telemetry.live_race_engineer import (  # noqa: E402
    LiveOrchestrator,
    MemoryLapSource,
    MemoryProgress,
)
from telemetry.race_engineer_message import (  # noqa: E402
    NA,
    PRED_UNAVAILABLE,
    format_race_engineer_message,
)
from telemetry.race_state import LapSnapshot  # noqa: E402


def _s(n: int, **kwargs) -> LapSnapshot:
    base = dict(
        session_uid=99,
        vehicle_idx=21,
        lap_number=n,
        track="TestTrack",
        lap_time_ms=80_000 + 200 * n,
        is_outlap=False,
        is_inlap=False,
        compound_at_start=18,
        tyre_age_at_start=n - 1,
        fuel_at_start_kg=70.0 - 1.2 * (n - 1),
        fuel_at_end_kg=70.0 - 1.2 * n,
        fuel_consumed_kg=1.2,
        delta_previous_lap_ms=-214 if n > 1 else None,
        rolling_mean_3_lap_ms=80_200.0 if n >= 3 else None,
        rolling_median_3_lap_ms=80_200.0 if n >= 3 else None,
        rolling_mean_5_lap_ms=80_200.0 if n >= 5 else None,
        pace_delta_from_stint_baseline_ms=182.0 if n >= 3 else None,
        stint_id=1,
        lap_in_stint=n,
        wear_avg_start=8.0 + 1.8 * (n - 1),
        wear_avg_end=8.0 + 1.8 * n,
        wear_delta_avg=1.8,
        pit_this_lap=False,
        had_safety_car=False,
        start_position=3,
        end_position=3,
        positions_gained=0,
        weather=0,
        track_temperature=31,
        air_temperature=24,
    )
    base.update(kwargs)
    return LapSnapshot(**base)  # type: ignore[arg-type]


def _orch(laps: list[int], extra: list[LapSnapshot] | None = None) -> tuple[LiveOrchestrator, MemoryLapSource]:
    snaps = [_s(n) for n in laps]
    if extra:
        snaps.extend(extra)
    src = MemoryLapSource(snaps, session_uid=99, vehicle_idx=21)
    progress = MemoryProgress()
    orch = LiveOrchestrator(source=src, progress=progress, bundle=None, emit=False)
    return orch, src


class NewLapTests(unittest.TestCase):
    def test_processes_new_completed_lap(self) -> None:
        orch, src = _orch([12, 13, 14])
        orch.progress.set(99, 21, 12)
        src.complete(12)
        src.complete(13)
        out = orch.tick()
        self.assertEqual([r.lap_number for r in out], [13])
        self.assertEqual(orch.last_processed_lap, 13)
        self.assertIn("Previous lap: 13", out[0].message)
        self.assertIn("RACE ENGINEER -- LAP 14", out[0].message)


class IdempotencyTests(unittest.TestCase):
    def test_does_not_reprocess_same_lap(self) -> None:
        orch, src = _orch([12, 13])
        orch.progress.set(99, 21, 12)
        src.complete(13)
        first = orch.tick()
        second = orch.tick()
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0].lap_number, 13)
        self.assertEqual(second, [])
        self.assertEqual(orch.last_processed_lap, 13)
        self.assertEqual(src.refresh_calls, 1)


class FlashbackTests(unittest.TestCase):
    def test_rewound_laps_are_dropped_and_analysed_again(self) -> None:
        orch, src = _orch([12, 13, 14])
        orch.progress.set(99, 21, 12)
        src.complete(13)
        src.complete(14)
        self.assertEqual([r.lap_number for r in orch.tick()], [13, 14])
        src.flashback_to(14)
        # One lower reading is a gap. The same reading again is a flashback.
        self.assertEqual(orch.tick(), [])
        self.assertIsNone(orch.rewound_to)
        self.assertEqual(orch.last_processed_lap, 14)
        self.assertEqual(orch.tick(), [])
        self.assertEqual((orch.last_processed_lap, orch.rewound_to), (13, 13))
        self.assertEqual(src.discarded_after, [13])
        src.complete(14)
        self.assertEqual([r.lap_number for r in orch.tick()], [14])

    def test_rewind_to_the_first_lap(self) -> None:
        orch, src = _orch([1, 2])
        src.complete(1)
        orch.tick()
        src.flashback_to(1)
        self.assertEqual(orch.tick(), [])
        self.assertIsNone(orch.rewound_to)
        self.assertEqual(orch.tick(), [])
        self.assertEqual((orch.last_processed_lap, src.discarded_after), (0, [0]))
        src.complete(1)
        self.assertEqual([r.lap_number for r in orch.tick()], [1])

    def test_no_rewind_without_flashback(self) -> None:
        orch, src = _orch([12, 13])
        orch.progress.set(99, 21, 12)
        src.complete(12)
        orch.tick()
        self.assertEqual((src.discarded_after, orch.rewound_to), ([], None))


class LeakageTests(unittest.TestCase):
    def test_lap_14_does_not_enter_state_or_features_for_lap_13(self) -> None:
        future = _s(14, lap_time_ms=999_999, wear_delta_avg=50.0, fuel_consumed_kg=9.9)
        orch, src = _orch([12, 13], extra=[future])
        orch.progress.set(99, 21, 12)
        src.complete(13)
        out = orch.tick()
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].history_max_lap, 13)
        self.assertEqual(out[0].state["lap"], 13)
        self.assertEqual(out[0].state["pace"]["lap_time_ms"], _s(13).lap_time_ms)
        self.assertNotEqual(out[0].state["pace"]["lap_time_ms"], 999_999)
        self.assertNotIn("999999", out[0].message)
        self.assertNotIn("999_999", out[0].message)


class MissingDataTests(unittest.TestCase):
    def test_null_fields_are_na_and_do_not_crash(self) -> None:
        snap = _s(
            13,
            rolling_mean_3_lap_ms=None,
            pace_delta_from_stint_baseline_ms=None,
            end_position=None,
            fuel_consumed_kg=None,
            wear_delta_avg=None,
        )
        src = MemoryLapSource([_s(12), snap], session_uid=99)
        orch = LiveOrchestrator(source=src, progress=MemoryProgress(), bundle=None, emit=False)
        orch.progress.set(99, 21, 12)
        src.complete(13)
        out = orch.tick()
        self.assertEqual(len(out), 1)
        msg = out[0].message
        self.assertIn(NA, msg)
        self.assertIn(PRED_UNAVAILABLE, msg)
        self.assertIn("Gap behind:", msg)
        self.assertIn(f"Gap behind:            {NA}", msg)


class FailureTests(unittest.TestCase):
    def test_failed_processing_does_not_advance(self) -> None:
        orch, src = _orch([12, 13])
        orch.progress.set(99, 21, 12)
        src.complete(13)
        src.fail_refresh = True
        out = orch.tick()
        self.assertEqual(out, [])
        self.assertEqual(orch.last_processed_lap, 12)
        src.fail_refresh = False
        retry = orch.tick()
        self.assertEqual([r.lap_number for r in retry], [13])
        self.assertEqual(orch.last_processed_lap, 13)


class OrderingTests(unittest.TestCase):
    def test_12_13_13_14_processed_once_each(self) -> None:
        orch, src = _orch([12, 13, 14])
        processed: list[int] = []
        orch.progress.set(99, 21, 11)
        src.complete(12)
        processed.extend(r.lap_number for r in orch.tick())
        src.complete(13)
        processed.extend(r.lap_number for r in orch.tick())
        src.complete(13)
        processed.extend(r.lap_number for r in orch.tick())
        src.complete(14)
        processed.extend(r.lap_number for r in orch.tick())
        self.assertEqual(processed, [12, 13, 14])
        self.assertEqual(orch.last_processed_lap, 14)


class FormatterTests(unittest.TestCase):
    def test_deterministic_and_no_invention(self) -> None:
        state = {
            "track": "Montreal",
            "pace": {
                "lap_time_ms": 92418,
                "delta_previous_lap_ms": -214,
                "rolling_mean_3_lap_ms": 92600,
                "pace_delta_from_stint_baseline_ms": 182,
            },
            "tyres": {
                "compound": 18,
                "compound_name": "C3",
                "tyre_age_at_start": 8,
                "wear_avg_end": 14.4,
                "wear_delta_avg": 1.8,
            },
            "fuel": {
                "fuel_at_end_kg": 51.80,
                "fuel_consumed_kg": 1.21,
                "recent_mean_consumed_kg": 1.18,
            },
            "position": {"end": 3},
            "conditions": {"track_temperature": 32, "air_temperature": 22},
        }
        decision = {
            "action": "STAY_OUT",
            "confidence": 0.62,
            "predictions": {
                "next_lap_time_ms": 92600,
                "next_wear_delta": 1.9,
                "next_fuel_kg": 1.20,
            },
        }
        gaps = GapContext(avg_delta_to_front_ms=436.0, avg_delta_to_leader_ms=1200.0)
        a = format_race_engineer_message(
            processed_lap=13, state=state, decision=decision, gaps=gaps
        )
        b = format_race_engineer_message(
            processed_lap=13, state=state, decision=decision, gaps=gaps
        )
        self.assertEqual(a, b)
        self.assertIn("1:32.418", a)
        self.assertIn("-0.214 s", a)
        self.assertIn("+0.182 s", a)
        self.assertIn("C3", a)
        self.assertIn("P3", a)
        self.assertIn("0.436 s", a)
        self.assertIn("-> STAY OUT", a)
        self.assertIn("MEDIUM", a)
        self.assertIn("[observed]", a)
        self.assertIn("[derived]", a)
        self.assertIn("PREDICTED", a)
        empty = format_race_engineer_message(processed_lap=5, state={})
        self.assertIn(NA, empty)
        self.assertNotIn("1:32.418", empty)
        self.assertIn(PRED_UNAVAILABLE, empty)
        self.assertIn(f"Gap behind:            {NA}", empty)


class LiveMessageFeedTests(unittest.TestCase):
    def test_publish_then_read_keeps_last_n(self) -> None:
        import tempfile

        from telemetry.live_message_feed import publish_live_message, read_live_messages

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "live_messages.json"
            self.assertEqual(read_live_messages(path)["messages"], [])
            for i in range(5):
                publish_live_message(
                    lap_number=20 + i,
                    text=f"msg-{i}",
                    action="STAY_OUT",
                    confidence=0.5,
                    session_uid=99,
                    vehicle_idx=21,
                    path=path,
                    keep=3,
                )
            feed = read_live_messages(path)
            texts = [m["text"] for m in feed["messages"]]
            self.assertEqual(texts, ["msg-2", "msg-3", "msg-4"])
            self.assertEqual(feed["messages"][-1]["live_lap"], 25)
            self.assertEqual(feed["session_uid"], "99")
            self.assertEqual(feed["vehicle_idx"], 21)

            publish_live_message(
                lap_number=1,
                live_lap=1,
                text="in-a",
                kind="in_lap",
                replace_kind=True,
                path=path,
            )
            publish_live_message(
                lap_number=1,
                live_lap=1,
                text="in-b",
                kind="in_lap",
                replace_kind=True,
                path=path,
            )
            texts = [m["text"] for m in read_live_messages(path)["messages"]]
            self.assertEqual(texts[-1], "in-b")
            self.assertEqual(sum(1 for t in texts if t.startswith("in-")), 1)


    def test_a_new_session_starts_a_clean_feed(self) -> None:
        import tempfile

        from telemetry.live_message_feed import publish_live_message, read_live_messages

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "live_messages.json"
            publish_live_message(lap_number=10, text="old race", session_uid=1, path=path)
            publish_live_message(lap_number=11, text="old race 2", session_uid=1, path=path)
            publish_live_message(lap_number=3, text="new race", session_uid=2, path=path)
            texts = [m["text"] for m in read_live_messages(path)["messages"]]
            self.assertEqual(texts, ["new race"])

    def test_a_message_without_session_keeps_the_feed_session(self) -> None:
        import tempfile

        from telemetry.live_message_feed import publish_live_message, read_live_messages

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "live_messages.json"
            publish_live_message(lap_number=10, text="a", session_uid=7, path=path)
            publish_live_message(lap_number=10, text="b", path=path)
            publish_live_message(lap_number=11, text="c", session_uid=7, path=path)
            feed = read_live_messages(path)
            self.assertEqual([m["text"] for m in feed["messages"]], ["a", "b", "c"])
            self.assertEqual(feed["session_uid"], "7")


class InLapPulseTests(unittest.TestCase):
    def test_emits_box_for_broken_wing_on_current_lap(self) -> None:
        from telemetry.live_race_engineer import InLapPulser
        from telemetry.race_engineer_message import format_inlap_race_engineer_message, observed_repair_reasons

        tel = {
            "session_uid": 99,
            "player_car_index": 21,
            "lap": {"current_lap_num": 5, "current_ms": 22100, "car_position": 4},
            "session": {"track_name": "Melbourne"},
            "fuel": {"in_tank": 48.2, "remaining_laps": 9.1},
            "tyre_data": {"tyre_age_laps": 3, "tyre_compound_visual": 16, "tyre_wear_fl": 12.0},
            "race_state": {"lap_number": 5, "position": 4, "delta_to_car_in_front": 640, "delta_to_leader": 1800},
            "car_damage": {"front_wing_damage": 42, "rear_wing_damage": 0, "floor_damage": 0, "diffuser_damage": 0},
        }
        self.assertEqual(observed_repair_reasons(tel["car_damage"]), ["Front wing 42%"])
        msg = format_inlap_race_engineer_message(live_lap=5, telemetry=tel, last_decision={"action": "STAY_OUT"})
        self.assertIn("LAP 5  (in-lap, every 20s)", msg)
        self.assertIn("THIS lap", msg)
        self.assertIn("Front wing:            42 %", msg)
        self.assertIn("-> BOX", msg)
        self.assertIn("Observed damage this lap", msg)
        self.assertIn(f"Gap behind:            {NA}", msg)

        clock = {"t": 0.0}

        def fetch():
            return tel

        brief = {"strategy": {"call": "BOX"}, "updated_utc": "fresh"}
        with mock.patch("telemetry.live_race_engineer.read_brief", return_value=brief):
            pulser = InLapPulser(interval_s=20.0, fetch=fetch, clock=lambda: clock["t"])
            first = pulser.maybe_emit(emit=False)
            second = pulser.maybe_emit(emit=False)
        self.assertIsNotNone(first)
        self.assertEqual(first.decision.get("action"), "BOX")
        self.assertIsNone(second)
        clock["t"] = 20.0
        third = pulser.maybe_emit(emit=False)
        self.assertIsNotNone(third)

    def test_moderate_wing_on_a_short_race_does_not_box(self) -> None:
        from telemetry.live_race_engineer import InLapPulser
        from telemetry.race_engineer_message import format_inlap_race_engineer_message, repair_box_reasons

        tel = {
            "session_uid": 99,
            "player_car_index": 21,
            "lap": {"current_lap_num": 2},
            "session": {"track_name": "Mexico", "total_laps": 5},
            "pit_loss_s": 20.855,
            "car_damage": {"front_wing_damage": 27, "rear_wing_damage": 0, "floor_damage": 0},
            "race_state": {"position": 3},
        }
        self.assertEqual(
            repair_box_reasons(tel["car_damage"], total_laps=5, live_lap=2, pit_loss_s=20.855),
            [],
        )
        msg = format_inlap_race_engineer_message(live_lap=2, telemetry=tel, last_decision={"action": "STAY_OUT"})
        self.assertIn("-> STAY OUT", msg)
        pulser = InLapPulser(interval_s=20.0, fetch=lambda: tel, clock=lambda: 0.0, pit_loss_s=20.855)
        pulser.last_decision = {"action": "STAY_OUT"}
        emitted = pulser.maybe_emit(emit=False)
        self.assertEqual(emitted.decision.get("action"), "STAY_OUT")
        spoken = " ".join(emitted.radio.get("lines") or [])
        self.assertNotIn("Box, box", spoken)
        self.assertNotIn("Front wing 27%", spoken)

    def test_no_damage_keeps_last_de_action(self) -> None:
        from telemetry.race_engineer_message import format_inlap_race_engineer_message

        tel = {
            "session": {"track_name": "Melbourne"},
            "lap": {"current_lap_num": 5, "current_ms": 1000},
            "car_damage": {"front_wing_damage": 0, "rear_wing_damage": 0},
        }
        msg = format_inlap_race_engineer_message(
            live_lap=5, telemetry=tel, last_decision={"action": "STAY_OUT"}
        )
        self.assertIn("-> STAY OUT", msg)
        self.assertIn("last completed-lap Decision Engine", msg)

    def test_sentinels_are_na_not_p0_or_code0(self) -> None:
        from telemetry.race_engineer_message import format_inlap_race_engineer_message

        junk = format_inlap_race_engineer_message(
            live_lap=1,
            telemetry={
                "player_car_index": 0,
                "lap": {"current_lap_num": 1, "current_ms": 8000, "car_position": 0},
                "session": {"track_name": "Sakhir (Bahrain)"},
                "tyre_data": {"tyre_compound_visual": 0, "tyre_age_laps": 0},
                "race_state": {"position": 0, "delta_to_car_in_front": 0, "delta_to_leader": 0},
                "car_damage": {"front_wing_damage": 9},
            },
        )
        self.assertIn(f"Position:              {NA}", junk)
        self.assertIn(f"Gap ahead:             {NA}", junk)
        self.assertIn(f"Gap to leader:         {NA}", junk)
        self.assertIn(f"Compound:              {NA}", junk)
        self.assertNotIn("P0", junk)
        self.assertNotIn("code_0", junk)
        self.assertNotIn("0.000 s", junk)

        good = format_inlap_race_engineer_message(
            live_lap=1,
            telemetry={
                "player_car_index": 21,
                "lap": {"current_lap_num": 1, "current_ms": 8000, "car_position": 0},
                "cars_progress": [
                    {"index": 21, "position": 4, "delta_to_car_in_front_ms": 1640, "delta_to_leader_ms": 3200}
                ],
                "cars_compounds": [{"index": 21, "tyre_compound_visual": 16}],
                "car_damage": {"front_wing_damage": 9},
            },
        )
        self.assertIn("P4", good)
        self.assertIn("softs", good.lower())
        self.assertIn("1.640 s", good)


class WatchTargetTests(unittest.TestCase):
    def test_live_telemetry_beats_stale_db_session(self) -> None:
        from telemetry.live_race_engineer import DISCOVER_LATEST_SQL, resolve_watch_target

        self.assertIn("created_at DESC", DISCOVER_LATEST_SQL)
        self.assertNotIn("session_time DESC", DISCOVER_LATEST_SQL)

        uid, vid = resolve_watch_target(
            cli_session_uid=None,
            cli_vehicle_idx=None,
            telemetry={"session_uid": 4732649047480880726, "player_car_index": 0},
            db_session_uid=-4697599036954504297,
        )
        self.assertEqual(uid, 4732649047480880726)
        self.assertEqual(vid, 0)

    def test_cli_overrides_live(self) -> None:
        from telemetry.live_race_engineer import resolve_watch_target

        uid, vid = resolve_watch_target(
            cli_session_uid=111,
            cli_vehicle_idx=21,
            telemetry={"session_uid": 222, "player_car_index": 0},
            db_session_uid=333,
        )
        self.assertEqual(uid, 111)
        self.assertEqual(vid, 21)

    def test_db_fallback_when_no_live_session(self) -> None:
        from telemetry.live_race_engineer import DEFAULT_VEHICLE_IDX, resolve_watch_target

        uid, vid = resolve_watch_target(
            cli_session_uid=None,
            cli_vehicle_idx=None,
            telemetry={"session_uid": 0, "player_car_index": 0},
            db_session_uid=6150552979700733157,
        )
        self.assertEqual(uid, 6150552979700733157)
        self.assertEqual(vid, DEFAULT_VEHICLE_IDX)

        uid2, vid2 = resolve_watch_target(
            cli_session_uid=None,
            cli_vehicle_idx=None,
            telemetry=None,
            db_session_uid=6150552979700733157,
        )
        self.assertEqual(uid2, 6150552979700733157)
        self.assertEqual(vid2, DEFAULT_VEHICLE_IDX)


class MidSessionJoinTests(unittest.TestCase):
    def test_skips_missing_early_laps_when_joining_late(self) -> None:
        orch, src = _orch([4])
        src.complete(4)
        out = orch.tick()
        self.assertEqual([r.lap_number for r in out], [4])
        self.assertEqual(orch.last_processed_lap, 4)


def _stay_out_sim(current, *_args, **_kwargs) -> dict:
    """Fixed plan. The regression is the orchestrator, not the strategy model."""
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


class RedFlagRestartTests(unittest.TestCase):
    """Austria 2700679692537707: lap 17 interrupted, lap 18 never driven, racing from 19."""

    def _orch(self, laps: list[int]) -> tuple[LiveOrchestrator, MemoryLapSource, Path]:
        snaps = [_s(n) for n in laps]
        src = MemoryLapSource(snaps, session_uid=99, vehicle_idx=21, total_laps=36)
        orch = LiveOrchestrator(
            source=src,
            progress=MemoryProgress(),
            bundle=None,
            emit=False,
            strategy_prior=object(),
        )
        orch.diag_log = JsonlLog(self._log_root)
        return orch, src, self._log_root / "session_99" / "laps.jsonl"

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._log_root = Path(self._tmp.name)
        self._patches = [
            mock.patch("telemetry.live_race_engineer.forecast", return_value={"available": False}),
            mock.patch("telemetry.live_race_engineer.simulate", side_effect=_stay_out_sim),
        ]
        for patch in self._patches:
            patch.start()
        self.addCleanup(self._tmp.cleanup)
        for patch in self._patches:
            self.addCleanup(patch.stop)

    def _diag_laps(self, path: Path) -> list[int]:
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return [int(row["lap"]) for row in rows if row.get("kind") == "lap"]

    def test_newest_untimed_lap_still_waits(self) -> None:
        orch, src, _path = self._orch([])
        orch.progress.set(99, 21, 15)
        src.complete(16)
        self.assertEqual(orch.tick(), [])
        self.assertEqual(orch.last_processed_lap, 15)
        self.assertIsNone(orch.rewound_to)

    def test_red_flag_then_restart_resumes_through_the_chequered_flag(self) -> None:
        # Laps 14-16 are green. 17 is the interrupted lap (no time). 18 is the
        # lap number the restart skips. 19 is the restart outlap. 20-21 are
        # green racing, and 21 is the last lap with an official time before the flag.
        orch, src, path = self._orch([14, 15, 16, 20, 21])
        src._all.append(_s(19, is_outlap=True, lap_in_stint=1, stint_id=4))
        orch.progress.set(99, 21, 13)

        for lap in (14, 15, 16):
            src.complete(lap)
        before = orch.tick()
        self.assertEqual([r.lap_number for r in before], [14, 15, 16])
        self.assertTrue(all(r.decision["box_source"] == "phase5_strategy_sim" for r in before))
        self.assertTrue(all(r.strategy and r.strategy["call"] == "STAY_OUT" for r in before))
        self.assertEqual(orch.last_processed_lap, 16)
        self.assertIsNone(orch.rewound_to)
        self.assertEqual(src.discarded_after, [])

        # Red flag, still on the interrupted lap: nothing new is complete.
        held = orch.tick()
        self.assertEqual(held, [])
        self.assertEqual(orch.last_processed_lap, 16)
        self.assertIsNone(orch.rewound_to)

        # Restart lap has begun, so the detector's newest lap is the missing 18.
        # That hole must not be treated as a flashback, and it must not be processed.
        src.complete(18)
        during_restart = orch.tick()
        self.assertEqual(during_restart, [])
        self.assertEqual(orch.last_processed_lap, 16)
        self.assertIsNone(orch.rewound_to)
        self.assertEqual(src.discarded_after, [])

        # Lap 19 is complete. 17 and 18 stay untimed; 19-21 are processed.
        for lap in (19, 20, 21):
            src.complete(lap)
        after = orch.tick()
        self.assertEqual([r.lap_number for r in after], [19, 20, 21])
        self.assertEqual(after[0].decision["action"], "NOT_AVAILABLE")
        self.assertEqual(after[0].strategy["call"], "STAY_OUT")
        self.assertTrue(all(r.decision["box_source"] == "phase5_strategy_sim" for r in after[1:]))
        self.assertTrue(all(r.strategy and r.strategy["call"] == "STAY_OUT" for r in after[1:]))
        self.assertEqual(orch.last_processed_lap, 21)
        self.assertIsNone(orch.rewound_to)

        # Chequered flag: no further completed lap, and the log is left intact.
        self.assertEqual(orch.tick(), [])
        self.assertEqual(self._diag_laps(path), [14, 15, 16, 19, 20, 21])
        logged = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        last = logged[-1]
        self.assertEqual(last["lap"], 21)
        self.assertEqual(last["strategy"]["call"], "STAY_OUT")
        self.assertEqual(last["decision"]["box_source"], "phase5_strategy_sim")


if __name__ == "__main__":
    unittest.main()
