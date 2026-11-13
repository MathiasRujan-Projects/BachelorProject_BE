"""Session identity and DRS for the live race engineer. No database and no UDP socket.

The engineer records an authoritative session once, and passes the player's
DRS open flag into the battle rule. Phase 5 is not asked to decide here.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.decision_engine import GapContext  # noqa: E402
from telemetry.live_race_engineer import (  # noqa: E402
    MemoryLapSource,
    MemoryProgress,
    ProcessResult,
    note_live_session,
    radio_from_completed,
    radio_from_inlap,
)
from telemetry.race_brief import plan_radio as real_plan_radio  # noqa: E402
from telemetry.race_state import get_race_start_rule, set_race_start_rule  # noqa: E402
from telemetry.session_lifecycle import get_lifecycle, reset_lifecycle  # noqa: E402

_UNSIGNED_NEG_FIVE = (1 << 64) - 5


def _packet(uid, track_id, track_name, *, packet_uid=None):
    data_uid = uid if packet_uid is None else packet_uid
    return {
        "session_uid": uid,
        "player_car_index": 21,
        "session": {"track_id": track_id, "track_name": track_name},
        "session_data": {"session_uid": data_uid, "track_id": track_id},
    }


def _completed_result() -> ProcessResult:
    return ProcessResult(
        lap_number=3,
        history_max_lap=3,
        state={"position": {"end": 4}},
        decision={"action": "ATTACK", "reason": "pace"},
        message="",
    )


def _inlap_telemetry(**extra):
    tel = {
        "session_uid": 9,
        "player_car_index": 0,
        "lap": {"current_lap_num": 4},
        "race_state": {"position": 4, "delta_to_car_in_front": 1300},
    }
    tel.update(extra)
    return tel


class SessionHookTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_lifecycle()

    def tearDown(self) -> None:
        reset_lifecycle()

    def test_called_once_for_a_new_session_and_not_for_a_gap(self) -> None:
        packet = _packet(11, 4, "Catalunya")
        noted = note_live_session(packet, None)
        noted = note_live_session(packet, noted)
        noted = note_live_session(None, noted)
        noted = note_live_session({"session_uid": 0, "session": {"track_id": 4, "track_name": "Catalunya"}}, noted)
        noted = note_live_session({}, noted)
        view = get_lifecycle().view()
        self.assertEqual(view["phase"], "live_confirmed")
        self.assertEqual(view["session_count"], 1)
        row = view["sessions"][0]
        self.assertEqual(row["session_uid"], "11")
        self.assertEqual(row["track_id"], 4)
        self.assertEqual(row["track_name"], "Catalunya")
        self.assertEqual(row["observations"], 1)
        self.assertEqual(noted, (11, 4))

    def test_a_zero_uid_and_an_unknown_track_are_not_recorded(self) -> None:
        self.assertIsNone(note_live_session({"session_uid": 0}, None))
        self.assertIsNone(
            note_live_session(_packet(11, 99, "Nowhere"), None)
        )
        self.assertEqual(get_lifecycle().view()["session_count"], 0)
        self.assertEqual(get_lifecycle().view()["phase"], "idle")

    def test_a_track_from_another_session_is_not_applied(self) -> None:
        noted = note_live_session(_packet(22, 5, "Monaco", packet_uid=11), None)
        self.assertIsNone(noted)
        self.assertEqual(get_lifecycle().view()["session_count"], 0)

    def test_the_same_uid_in_signed_form_is_not_a_second_session(self) -> None:
        noted = note_live_session(_packet(-5, 4, "Catalunya"), None)
        noted = note_live_session(_packet(_UNSIGNED_NEG_FIVE, 4, "Catalunya", packet_uid=-5), noted)
        view = get_lifecycle().view()
        self.assertEqual(view["session_count"], 1)
        self.assertEqual(view["sessions"][0]["observations"], 1)
        self.assertEqual(view["sessions"][0]["session_uid"], "-5")
        self.assertEqual(noted, (-5, 4))

    def test_a_changed_track_is_recorded_again(self) -> None:
        noted = note_live_session(_packet(11, 4, "Catalunya"), None)
        note_live_session(_packet(11, 5, "Monaco"), noted)
        view = get_lifecycle().view()
        self.assertEqual(view["session_count"], 1)
        self.assertEqual(view["sessions"][0]["observations"], 2)
        self.assertEqual(view["sessions"][0]["track_id"], 4)
        self.assertEqual(view["phase"], "mismatch")

    def test_the_call_passes_uid_track_and_name(self) -> None:
        with mock.patch("telemetry.live_race_engineer.note_authoritative_udp_session") as note:
            note_live_session(_packet(11, 4, "Catalunya"), None)
        note.assert_called_once_with(11, 4, track_name="Catalunya")

    def test_the_race_engineer_loop_records_each_authoritative_session_once(self) -> None:
        from telemetry import live_race_engineer as lre

        polls = [
            _packet(11, 99, "Nowhere"),
            _packet(11, 4, "Catalunya"),
            _packet(11, 4, "Catalunya"),
            None,
            {"session_uid": 0, "session": {"track_id": 4, "track_name": "Catalunya"}, "session_data": {"session_uid": 0, "track_id": 4}},
            _packet(22, 4, "Catalunya", packet_uid=11),
            _packet(22, 5, "Monaco"),
        ]
        made: list[int] = []

        def factory(uid, vid):
            made.append(uid)
            return MemoryLapSource([], session_uid=uid, vehicle_idx=vid)

        class Rec:
            def __init__(self, *args, **kwargs):
                self.enabled = False

            def drop_queued(self, **kwargs):
                return 0

        previous_rule = get_race_start_rule()
        try:
            with (
                mock.patch.object(lre, "fetch_live_telemetry", side_effect=polls),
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
                    max_polls=len(polls),
                )
        finally:
            set_race_start_rule(previous_rule)

        self.assertEqual(made, [11, 22])
        view = get_lifecycle().view()
        sessions = {row["session_uid"]: row for row in view["sessions"]}
        self.assertEqual(set(sessions), {"11", "22"})
        self.assertEqual(sessions["11"]["observations"], 1)
        self.assertEqual(sessions["11"]["track_id"], 4)
        self.assertEqual(sessions["11"]["track_name"], "Catalunya")
        self.assertEqual(sessions["11"]["outcome"], "interrupted")
        self.assertEqual(sessions["22"]["observations"], 1)
        self.assertEqual(sessions["22"]["track_id"], 5)
        self.assertEqual(sessions["22"]["track_name"], "Monaco")
        self.assertEqual(view["live"]["session_uid"], "22")
        self.assertEqual(view["phase"], "live_confirmed")
        self.assertIsNone(view["track_conflict"])
        self.assertFalse(view["operational_promoted"])


class DrsAheadTests(unittest.TestCase):
    def _completed(self, telemetry):
        result = _completed_result()
        with mock.patch("telemetry.live_race_engineer.plan_radio", wraps=real_plan_radio) as planned:
            brief = radio_from_completed(
                result,
                GapContext(avg_delta_to_front_ms=1300),
                4000,
                {},
                session_uid=9,
                vehicle_idx=0,
                telemetry=telemetry,
            )
        self.assertEqual(result.decision["action"], "ATTACK")
        return brief, planned.call_args.kwargs["drs_ahead"]

    def _inlap(self, telemetry):
        with mock.patch("telemetry.live_race_engineer.plan_radio", wraps=real_plan_radio) as planned:
            brief = radio_from_inlap(telemetry, "ATTACK", [], {})
        return brief, planned.call_args.kwargs["drs_ahead"]

    def test_open_drs_from_a_completed_lap_reaches_battle_radio(self) -> None:
        brief, drs = self._completed({"driver_inputs": {"drs": 1}, "player_car_index": 0})
        self.assertIs(drs, True)
        self.assertTrue(brief["battle"]["ahead"])
        self.assertFalse(brief["speak"])
        self.assertNotEqual(brief["radio_code"], "attack")

    def test_closed_drs_does_not_make_the_gap_a_fight(self) -> None:
        brief, drs = self._completed({"driver_inputs": {"drs": 0}, "player_car_index": 0})
        self.assertIs(drs, False)
        self.assertFalse(brief["battle"]["ahead"])
        self.assertTrue(brief["speak"])
        self.assertEqual(brief["radio_code"], "attack")

    def test_a_missing_drs_flag_is_passed_as_none(self) -> None:
        brief, drs = self._completed({"player_car_index": 0})
        self.assertIsNone(drs)
        self.assertFalse(brief["battle"]["ahead"])
        none_brief, none_drs = self._completed(None)
        self.assertIsNone(none_drs)
        self.assertFalse(none_brief["battle"]["ahead"])

    def test_the_player_car_telemetry_row_is_used_when_inputs_have_no_flag(self) -> None:
        brief, drs = self._completed(
            {
                "player_car_index": 0,
                "cars_telemetry": [
                    {"index": 1, "drs": 1},
                    {"index": 0, "drs": 1},
                ],
            }
        )
        self.assertIs(drs, True)
        self.assertTrue(brief["battle"]["ahead"])

    def test_the_car_ahead_flag_is_not_the_player_flag(self) -> None:
        _brief, drs = self._completed(
            {
                "player_car_index": 0,
                "cars_telemetry": [{"index": 1, "drs": 1}],
            }
        )
        self.assertIsNone(drs)
        closed, closed_drs = self._completed(
            {
                "player_car_index": 0,
                "cars_telemetry": [
                    {"index": 0, "drs": 0},
                    {"index": 1, "drs": 1},
                ],
            }
        )
        self.assertIs(closed_drs, False)
        self.assertFalse(closed["battle"]["ahead"])

    def test_open_drs_from_the_inlap_reaches_battle_radio(self) -> None:
        brief, drs = self._inlap(_inlap_telemetry(driver_inputs={"drs": 1}))
        self.assertIs(drs, True)
        self.assertTrue(brief["battle"]["ahead"])
        self.assertFalse(brief["speak"])
        self.assertNotEqual(brief["radio_code"], "attack")

    def test_an_inlap_without_drs_passes_none(self) -> None:
        brief, drs = self._inlap(_inlap_telemetry())
        self.assertIsNone(drs)
        self.assertFalse(brief["battle"]["ahead"])
        self.assertEqual(brief["radio_code"], "attack")


if __name__ == "__main__":
    unittest.main()
