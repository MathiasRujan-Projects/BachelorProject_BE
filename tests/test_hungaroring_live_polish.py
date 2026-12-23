"""Hungaroring retest (29 Nov 2026) live-race polish regressions."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telemetry.engineer_v2.arbiter import RadioArbiter
from telemetry.engineer_v2.contract import (
    AUDIO_DYNAMIC,
    PRIORITY_CONVERSATION,
    Utterance,
    make_radio_check_logical_key,
)
from telemetry.formation_hold import REGISTRY, pre_race_start_cue_hold
from telemetry.live_race_engineer import (
    LiveOrchestrator,
    MemoryLapSource,
    MemoryProgress,
    ProcessResult,
    player_in_pit_lane,
    suppress_false_stay_out_in_pit_lane,
)
from telemetry.phase9_radio import RaceCues
from telemetry.race_state import LapSnapshot
from telemetry.userdb import config as userdb_config
from telemetry.voice_talkback.audio_bus import claim_event, finish_event


def _race_tel(*, safety: int = 0, uid: int = 42, **extra: object) -> dict:
    tel = {
        "session_uid": uid,
        "player_car_index": 21,
        "lap": {"current_lap_num": 1},
        "session": {"session_type": 15, "total_laps": 70, "safety_car_status": safety},
        "session_data": {"safety_car_status": safety, "session_type": 15, "total_laps": 70},
        "race_state": {"pit_status": 0, "lap_number": 1},
    }
    tel.update(extra)
    return tel


def _snap(lap: int, *, pit_this_lap: bool = False) -> LapSnapshot:
    return LapSnapshot(
        session_uid=99,
        vehicle_idx=21,
        lap_number=lap,
        track="Hungaroring",
        lap_time_ms=79_000,
        is_outlap=False,
        is_inlap=False,
        compound_at_start=17,
        tyre_age_at_start=lap,
        fuel_at_start_kg=50.0,
        fuel_at_end_kg=49.0,
        fuel_consumed_kg=1.0,
        delta_previous_lap_ms=None,
        rolling_mean_3_lap_ms=None,
        rolling_median_3_lap_ms=None,
        rolling_mean_5_lap_ms=None,
        pace_delta_from_stint_baseline_ms=None,
        stint_id=1,
        lap_in_stint=lap,
        wear_avg_start=10.0,
        wear_avg_end=12.0,
        wear_delta_avg=2.0,
        pit_this_lap=pit_this_lap,
        had_safety_car=False,
        start_position=5,
        end_position=5,
        positions_gained=0,
        weather=0,
        track_temperature=30,
        air_temperature=25,
    )


class PitLaneLapRadioTests(unittest.TestCase):
    def test_player_in_pit_lane_statuses(self) -> None:
        for pit in (1, 2):
            tel = _race_tel()
            tel["race_state"] = {"pit_status": pit}
            self.assertTrue(player_in_pit_lane(tel))
        tel = _race_tel()
        tel["race_state"] = {"pit_status": 0}
        self.assertFalse(player_in_pit_lane(tel))

    def test_suppress_only_false_stay_out_not_pit_lap_row(self) -> None:
        tel = _race_tel()
        tel["race_state"] = {"pit_status": 1}
        tel["lap"] = {"current_lap_num": 18}
        cross = ProcessResult(
            lap_number=17,
            history_max_lap=17,
            state={"is_pit_lap": False},
            decision={"action": "STAY_OUT"},
            message="",
            strategy={"call_reason": "window_hysteresis"},
            radio={"radio_line": "Understood, staying out.", "action": "STAY_OUT"},
        )
        pit_lap = ProcessResult(
            lap_number=12,
            history_max_lap=12,
            state={"is_pit_lap": True},
            decision={"action": "STAY_OUT"},
            message="",
            strategy={"call_reason": "window_hysteresis"},
            radio={"radio_line": "Understood, staying out.", "action": "STAY_OUT"},
        )
        self.assertTrue(suppress_false_stay_out_in_pit_lane(tel, cross))
        self.assertFalse(suppress_false_stay_out_in_pit_lane(tel, pit_lap))

    def test_tick_commits_brief_but_mutes_false_stay_out_in_pit_lane(self) -> None:
        src = MemoryLapSource([_snap(17)], session_uid=99, vehicle_idx=21)
        src.complete(17)
        orch = LiveOrchestrator(source=src, progress=MemoryProgress(), bundle=None, emit=True)
        orch.last_telemetry = {
            "session_uid": 99,
            "player_car_index": 21,
            "race_state": {"pit_status": 1, "lap_number": 17},
            "lap": {"current_lap_num": 18},
        }
        tel = dict(orch.last_telemetry)

        def _fake_process(lap_number: int) -> ProcessResult:
            return ProcessResult(
                lap_number=lap_number,
                history_max_lap=lap_number,
                state={"is_pit_lap": False},
                decision={"action": "STAY_OUT", "reason": "window_hysteresis"},
                message="",
                strategy={"call": "STAY_OUT", "call_reason": "window_hysteresis"},
                radio={
                    "lap": lap_number,
                    "live_lap": lap_number + 1,
                    "action": "STAY_OUT",
                    "radio_line": "Understood, staying out.",
                    "speak": True,
                    "importance": 5,
                    "strategy": {"call": "STAY_OUT", "call_reason": "window_hysteresis"},
                },
            )

        with (
            mock.patch.object(orch, "process_completed_lap", side_effect=_fake_process),
            mock.patch("telemetry.live_race_engineer.fetch_live_telemetry", return_value=tel),
            mock.patch("telemetry.live_race_engineer.lifecycle_phase_from_telemetry", return_value=None),
            mock.patch(
                "telemetry.live_race_engineer.orchestrate",
                return_value={"text": "Understood, staying out.", "planner": "rules", "clips": []},
            ),
            mock.patch("telemetry.live_race_engineer.commit_radio") as commit,
            mock.patch("telemetry.live_race_engineer.publish_live_message") as feed,
        ):
            orch.tick()

        self.assertTrue(commit.called)
        feed.assert_not_called()
        self.assertTrue(suppress_false_stay_out_in_pit_lane(tel, _fake_process(17)))


class FormationStartCueTests(unittest.TestCase):
    def setUp(self) -> None:
        REGISTRY.reset()

    def test_green_suppressed_at_live_confirmed_before_formation(self) -> None:
        tel = _race_tel(safety=0)
        tel["session_lifecycle"] = {"phase": "live_confirmed", "bound_to_session": True, "operational_promoted": False}
        self.assertTrue(pre_race_start_cue_hold(tel))
        self.assertIsNone(RaceCues().consider(tel))

    def test_green_still_plays_without_lifecycle_block(self) -> None:
        cue = RaceCues().consider(_race_tel(safety=0))
        self.assertIsNotNone(cue)
        self.assertEqual(cue.kind, "green")  # type: ignore[union-attr]

    def test_no_formation_green_after_lgot_while_live_confirmed(self) -> None:
        tel = _race_tel(safety=0)
        tel["session_lifecycle"] = {"phase": "live_confirmed", "bound_to_session": True, "operational_promoted": True}
        tel["events"] = {"event_type": "LGOT", "timestamp": 120.0}
        self.assertFalse(pre_race_start_cue_hold(tel))
        cue = RaceCues().consider(tel)
        self.assertIsNotNone(cue)
        self.assertEqual(cue.kind, "green")  # type: ignore[union-attr]


class RadioCheckDedupTests(unittest.TestCase):
    def test_two_radio_checks_both_claim(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            a = make_radio_check_logical_key("evt_a")
            b = make_radio_check_logical_key("evt_b")
            self.assertTrue(claim_event("evt_a", a, "browser", path=path)["granted"])
            finish_event("evt_a", "played", owner="browser", path=path)
            second = claim_event("evt_b", b, "browser", path=path)
            self.assertTrue(second.get("granted"), second.get("reason"))

    def test_arbiter_allows_back_to_back_radio_checks(self) -> None:
        arbiter = RadioArbiter()
        first = Utterance(
            text="Loud and clear.",
            priority=PRIORITY_CONVERSATION,
            audio=AUDIO_DYNAMIC,
            topic="RADIO_CHECK",
            logical_key=make_radio_check_logical_key("turn_1"),
        )
        second = Utterance(
            text="Loud and clear.",
            priority=PRIORITY_CONVERSATION,
            audio=AUDIO_DYNAMIC,
            topic="RADIO_CHECK",
            logical_key=make_radio_check_logical_key("turn_2"),
        )
        self.assertTrue(arbiter.submit(first, duration_s=0.5).granted)
        arbiter.finish(arbiter._active.token_id)  # type: ignore[union-attr]
        dup = arbiter.submit(second, duration_s=0.5)
        self.assertTrue(dup.granted, dup.reason)


class UserdbBuildTagTests(unittest.TestCase):
    def test_resolve_build_tag_env_then_git(self) -> None:
        with mock.patch.dict("os.environ", {"F1_BUILD_TAG": "hungaroring-test"}, clear=False):
            self.assertEqual(userdb_config.resolve_build_tag(), "hungaroring-test")
        with mock.patch.dict("os.environ", {}, clear=True):
            tag = userdb_config.resolve_build_tag()
            self.assertTrue(tag)

    def test_load_settings_includes_build_tag(self) -> None:
        with mock.patch.dict("os.environ", {"F1_BUILD_TAG": "build-test"}, clear=False):
            self.assertEqual(userdb_config.load_settings()["build_tag"], "build-test")


if __name__ == "__main__":
    unittest.main()