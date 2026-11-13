"""Pre-race session identity. No database, no UDP socket, and no invented circuit."""
from __future__ import annotations

import unittest

from telemetry.parser import PACKET_ID_EVENT, PACKET_ID_FINAL_CLASSIFICATION, PACKET_ID_LAP_DATA, PACKET_ID_SESSION
from telemetry.session_lifecycle import (
    SessionLifecycle,
    get_lifecycle,
    note_authoritative_udp_session,
    reset_lifecycle,
)
from telemetry.state import TelemetryState


def _view(result: dict) -> dict:
    return result["lifecycle"]


class StartupTests(unittest.TestCase):
    def test_startup_is_idle_and_has_no_circuit(self) -> None:
        life = SessionLifecycle()
        view = life.view()
        self.assertEqual(view["phase"], "idle")
        self.assertFalse(view["provisional"])
        self.assertIsNone(view["user_choice"])
        self.assertIsNone(view["live"])
        self.assertEqual(view["session_count"], 0)
        self.assertFalse(view["bound_to_session"])
        self.assertFalse(view["operational_promoted"])
        self.assertIn("Idle", view["label"])

    def test_an_unknown_track_is_refused(self) -> None:
        life = SessionLifecycle()
        refused = life.select_provisional(999, source="manual", track_name="Nowhere")
        self.assertFalse(refused["ok"])
        self.assertIn("No circuit was assumed", refused["error"])
        self.assertEqual(life.view()["phase"], "idle")
        self.assertEqual(life.view()["session_count"], 0)

    def test_a_conflicting_track_name_is_refused(self) -> None:
        life = SessionLifecycle()
        refused = life.select_provisional(19, source="manual", track_name="Monaco")
        self.assertFalse(refused["ok"])
        self.assertEqual(life.view()["phase"], "idle")
        self.assertIsNone(life.view()["user_choice"])

    def test_a_snapshot_without_a_track_is_refused(self) -> None:
        life = SessionLifecycle()
        refused = life.adopt_saved_snapshot({"current": {"session": {"session_uid": "99"}, "recommended": {"stops": 1}}})
        self.assertFalse(refused["ok"])
        self.assertIsNone(life.view()["user_choice"])
        self.assertIsNone(life.view()["live"])
        self.assertEqual(life.view()["phase"], "idle")


class ProvisionalTests(unittest.TestCase):
    def test_manual_selection_is_provisional_until_udp(self) -> None:
        life = SessionLifecycle()
        selected = life.select_provisional(19, source="manual")
        view = _view(selected)
        self.assertEqual(view["phase"], "pre_race_provisional")
        self.assertTrue(view["provisional"])
        self.assertEqual(view["user_choice"]["track_id"], 19)
        self.assertEqual(view["user_choice"]["track_name"], "Mexico")
        self.assertEqual(view["user_choice"]["source"], "manual")
        self.assertIsNone(view["live"])
        self.assertFalse(view["bound_to_session"])
        self.assertFalse(view["operational_promoted"])
        self.assertIn("Provisional", view["label"])

    def test_a_saved_snapshot_adopts_its_track_and_not_its_uid(self) -> None:
        life = SessionLifecycle()
        adopted = life.adopt_saved_snapshot(
            {"current": {"session": {"track_id": 19, "track_name": "Mexico", "session_uid": "previous-race"}}}
        )
        view = _view(adopted)
        self.assertEqual(view["phase"], "pre_race_provisional")
        self.assertEqual(view["user_choice"]["source"], "saved_snapshot")
        self.assertEqual(view["user_choice"]["snapshot_session_uid"], "previous-race")
        self.assertIsNone(view["live"])
        self.assertFalse(view["bound_to_session"])
        self.assertEqual(view["session_count"], 0)

    def test_clear_returns_to_idle(self) -> None:
        life = SessionLifecycle()
        life.select_provisional(19, source="manual")
        cleared = life.clear_provisional()
        self.assertEqual(_view(cleared)["phase"], "idle")
        self.assertIsNone(_view(cleared)["user_choice"])


class ReconciliationTests(unittest.TestCase):
    def test_first_packet_matching_the_selection_binds_the_real_uid(self) -> None:
        life = SessionLifecycle()
        life.select_provisional(19, source="manual")
        seen = life.observe_session(555, 19, track_name="Mexico", session_type=15)
        view = _view(seen)
        self.assertTrue(seen["created"])
        self.assertEqual(view["phase"], "live_confirmed")
        self.assertFalse(view["provisional"])
        self.assertTrue(view["bound_to_session"])
        self.assertEqual(view["binding"]["session_uid"], "555")
        self.assertEqual(view["binding"]["track_id"], 19)
        self.assertEqual(view["live"]["session_uid"], "555")
        self.assertEqual(view["user_choice"]["track_id"], 19)
        self.assertFalse(view["operational_promoted"])
        self.assertEqual(view["session_count"], 1)

    def test_first_packet_on_another_circuit_is_a_mismatch(self) -> None:
        life = SessionLifecycle()
        life.select_provisional(19, source="manual")
        seen = life.observe_session(555, 17, track_name="Austria")
        view = _view(seen)
        self.assertEqual(view["phase"], "mismatch")
        self.assertEqual(view["user_choice"]["track_id"], 19)
        self.assertEqual(view["user_choice"]["track_name"], "Mexico")
        self.assertEqual(view["live"]["track_id"], 17)
        self.assertEqual(view["live"]["track_name"], "Austria")
        self.assertTrue(view["mismatch"]["user_choice_preserved"])
        self.assertFalse(view["bound_to_session"])
        self.assertFalse(view["operational_promoted"])
        self.assertIsNone(view["binding"]["session_uid"])

    def test_a_duplicate_packet_does_not_create_another_session(self) -> None:
        life = SessionLifecycle()
        life.select_provisional(19, source="manual")
        life.observe_session(555, 19)
        again = life.observe_session(555, 19)
        view = _view(again)
        self.assertTrue(again["duplicate"])
        self.assertFalse(again["created"])
        self.assertEqual(view["session_count"], 1)
        self.assertEqual(view["sessions"][0]["observations"], 2)
        self.assertEqual(view["phase"], "live_confirmed")
        self.assertTrue(view["bound_to_session"])

    def test_signed_and_unsigned_uids_are_one_session(self) -> None:
        life = SessionLifecycle()
        unsigned = (1 << 63) + 5
        signed = unsigned - (1 << 64)
        life.observe_session(unsigned, 19)
        again = life.observe_session(signed, 19)
        view = _view(again)
        self.assertTrue(again["duplicate"])
        self.assertEqual(view["session_count"], 1)
        self.assertEqual(view["sessions"][0]["observations"], 2)

    def test_a_zero_uid_or_unknown_track_does_not_become_a_session(self) -> None:
        life = SessionLifecycle()
        life.select_provisional(19, source="manual")
        missing_uid = life.observe_session(0, 19)
        missing_track = life.observe_session(80, -1)
        named_only = life.observe_session(80, None)
        self.assertTrue(missing_uid["ignored"])
        self.assertTrue(missing_track["ignored"])
        self.assertTrue(named_only["ignored"])
        view = life.view()
        self.assertEqual(view["phase"], "pre_race_provisional")
        self.assertEqual(view["session_count"], 0)
        self.assertIsNone(view["live"])

    def test_game_restart_on_the_same_circuit_rebinds_and_interrupts_the_old_uid(self) -> None:
        life = SessionLifecycle()
        life.select_provisional(19, source="manual")
        life.observe_session(100, 19)
        restarted = life.observe_session(200, 19)
        view = _view(restarted)
        self.assertTrue(restarted["created"])
        self.assertEqual(view["session_count"], 2)
        self.assertEqual(view["phase"], "live_confirmed")
        self.assertEqual(view["binding"]["session_uid"], "200")
        self.assertIn("100", view["binding"]["prior_session_uids"])
        outcomes = {row["session_uid"]: row["outcome"] for row in view["sessions"]}
        self.assertEqual(outcomes["100"], "interrupted")
        self.assertEqual(outcomes["200"], "live")
        self.assertTrue(view["bound_to_session"])

    def test_a_session_change_to_another_circuit_keeps_the_selection(self) -> None:
        life = SessionLifecycle()
        life.select_provisional(19, source="manual")
        life.observe_session(100, 19)
        changed = life.observe_session(300, 17)
        view = _view(changed)
        self.assertEqual(view["phase"], "mismatch")
        self.assertEqual(view["user_choice"]["track_id"], 19)
        self.assertEqual(view["live"]["track_id"], 17)
        self.assertEqual(view["live"]["session_uid"], "300")
        self.assertFalse(view["bound_to_session"])
        outcomes = {row["session_uid"]: row["outcome"] for row in view["sessions"]}
        self.assertEqual(outcomes["100"], "interrupted")
        self.assertEqual(outcomes["300"], "live")
        self.assertEqual(view["session_count"], 2)

    def test_the_same_uid_reporting_a_new_circuit_is_not_overwritten(self) -> None:
        life = SessionLifecycle()
        life.observe_session(5, 19)
        conflict = life.observe_session(5, 17)
        view = _view(conflict)
        self.assertEqual(view["phase"], "mismatch")
        self.assertEqual(view["session_count"], 1)
        self.assertEqual(view["live"]["track_id"], 19)
        self.assertEqual(view["track_conflict"]["packet_track_id"], 17)
        self.assertEqual(view["track_conflict"]["confirmed_track_id"], 19)
        self.assertFalse(view["bound_to_session"])

    def test_an_explicit_interrupt_can_resume_the_same_uid(self) -> None:
        life = SessionLifecycle()
        life.select_provisional(19, source="manual")
        life.observe_session(10, 19)
        stopped = life.note_interrupted(reason="game_restart")
        self.assertEqual(_view(stopped)["phase"], "interrupted")
        self.assertEqual(_view(stopped)["user_choice"]["track_id"], 19)
        self.assertFalse(_view(stopped)["bound_to_session"])
        self.assertEqual(_view(stopped)["sessions"][0]["outcome"], "interrupted")
        resumed = life.observe_session(10, 19)
        view = _view(resumed)
        self.assertEqual(view["phase"], "live_confirmed")
        self.assertTrue(view["bound_to_session"])
        self.assertEqual(view["session_count"], 1)
        self.assertEqual(view["sessions"][0]["outcome"], "live")

    def test_interrupt_does_nothing_before_a_live_session(self) -> None:
        life = SessionLifecycle()
        life.select_provisional(19, source="manual")
        stopped = life.note_interrupted(reason="game_restart")
        self.assertTrue(stopped["ignored"])
        self.assertEqual(life.view()["phase"], "pre_race_provisional")
        self.assertEqual(life.view()["session_count"], 0)

    def test_a_clean_end_stays_one_session_and_a_new_uid_does_not_inherit_it(self) -> None:
        life = SessionLifecycle()
        life.observe_session(10, 19)
        ended = life.note_ended(10, reason="final_classification")
        self.assertEqual(_view(ended)["phase"], "ended")
        self.assertEqual(_view(ended)["sessions"][0]["outcome"], "ended")
        replay = life.observe_session(10, 19)
        self.assertTrue(replay["duplicate"])
        self.assertEqual(_view(replay)["session_count"], 1)
        self.assertEqual(_view(replay)["phase"], "ended")
        nxt = life.observe_session(11, 17)
        view = _view(nxt)
        self.assertEqual(view["session_count"], 2)
        self.assertEqual(view["phase"], "live_confirmed")
        outcomes = {row["session_uid"]: row["outcome"] for row in view["sessions"]}
        self.assertEqual(outcomes["10"], "ended")
        self.assertEqual(outcomes["11"], "live")
        self.assertFalse(view["bound_to_session"])

    def test_an_end_event_for_an_unknown_uid_creates_nothing(self) -> None:
        life = SessionLifecycle()
        ended = life.note_ended(44, reason="session_ended")
        self.assertTrue(ended["ignored"])
        self.assertEqual(life.view()["phase"], "idle")
        self.assertEqual(life.view()["session_count"], 0)

    def test_choosing_the_live_circuit_after_a_mismatch_binds_it(self) -> None:
        life = SessionLifecycle()
        life.observe_session(1, 19)
        mismatched = life.select_provisional(17, source="manual")
        self.assertEqual(_view(mismatched)["phase"], "mismatch")
        self.assertEqual(_view(mismatched)["live"]["track_id"], 19)
        self.assertEqual(_view(mismatched)["user_choice"]["track_id"], 17)
        self.assertFalse(_view(mismatched)["bound_to_session"])
        corrected = life.select_provisional(19, source="manual")
        view = _view(corrected)
        self.assertEqual(view["phase"], "live_confirmed")
        self.assertTrue(view["bound_to_session"])
        self.assertEqual(view["binding"]["session_uid"], "1")
        self.assertEqual(view["live"]["track_id"], 19)

    def test_clearing_a_mismatch_leaves_the_live_session(self) -> None:
        life = SessionLifecycle()
        life.select_provisional(19, source="manual")
        life.observe_session(5, 17)
        cleared = life.clear_provisional()
        view = _view(cleared)
        self.assertEqual(view["phase"], "live_confirmed")
        self.assertIsNone(view["user_choice"])
        self.assertEqual(view["live"]["track_id"], 17)
        self.assertFalse(view["bound_to_session"])


class HookAndStateTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_lifecycle()

    def tearDown(self) -> None:
        reset_lifecycle()

    def test_the_public_hook_is_idempotent_and_ignores_a_false_name(self) -> None:
        first = note_authoritative_udp_session(8, 19, track_name="Mexico")
        second = note_authoritative_udp_session(8, 19, track_name="Monaco")
        self.assertTrue(first["created"])
        self.assertTrue(second["duplicate"])
        view = get_lifecycle().view()
        self.assertEqual(view["session_count"], 1)
        self.assertEqual(view["live"]["track_name"], "Mexico")
        self.assertEqual(view["phase"], "live_confirmed")

    def test_only_a_session_packet_confirms_identity(self) -> None:
        state = TelemetryState()
        state.update(
            {
                "packet_id": PACKET_ID_LAP_DATA,
                "session_uid": 42,
                "session": {"track_id": 19, "track_name": "Mexico"},
            }
        )
        self.assertEqual(get_lifecycle().view()["phase"], "idle")
        self.assertEqual(get_lifecycle().view()["session_count"], 0)
        state.update(
            {
                "packet_id": PACKET_ID_SESSION,
                "session_uid": 42,
                "session": {"track_id": 19, "track_name": "Mexico", "session_type": 15},
                "session_data": {"track_id": 19, "session_type": 15},
            }
        )
        state.update(
            {
                "packet_id": PACKET_ID_SESSION,
                "session_uid": 42,
                "session": {"track_id": 19, "track_name": "Mexico", "session_type": 15},
                "session_data": {"track_id": 19, "session_type": 15},
            }
        )
        view = state.get_latest()["session_lifecycle"]
        self.assertEqual(view["phase"], "live_confirmed")
        self.assertEqual(view["session_count"], 1)
        self.assertEqual(view["sessions"][0]["observations"], 2)
        self.assertEqual(view["live"]["track_id"], 19)
        self.assertFalse(view["operational_promoted"])

    def test_an_unknown_track_on_a_session_packet_stays_idle(self) -> None:
        state = TelemetryState()
        state.update(
            {
                "packet_id": PACKET_ID_SESSION,
                "session_uid": 8,
                "session": {"track_id": -1, "track_name": "Unknown"},
                "session_data": {"track_id": -1},
            }
        )
        view = get_lifecycle().view()
        self.assertEqual(view["phase"], "idle")
        self.assertEqual(view["session_count"], 0)
        self.assertIsNone(view["user_choice"])

    def test_final_classification_and_send_end_only_a_known_session(self) -> None:
        state = TelemetryState()
        state.update({"packet_id": PACKET_ID_FINAL_CLASSIFICATION, "session_uid": 4, "final_classification": {}})
        self.assertEqual(get_lifecycle().view()["session_count"], 0)
        state.update(
            {
                "packet_id": PACKET_ID_SESSION,
                "session_uid": 4,
                "session": {"track_id": 2, "track_name": "Shanghai"},
                "session_data": {"track_id": 2},
            }
        )
        state.update({"packet_id": PACKET_ID_FINAL_CLASSIFICATION, "session_uid": 4, "final_classification": {"position": 1}})
        self.assertEqual(get_lifecycle().view()["phase"], "ended")
        self.assertEqual(get_lifecycle().view()["session_count"], 1)
        reset_lifecycle()
        state.update(
            {
                "packet_id": PACKET_ID_SESSION,
                "session_uid": 6,
                "session": {"track_id": 5, "track_name": "Monaco"},
                "session_data": {"track_id": 5},
            }
        )
        state.update({"packet_id": PACKET_ID_EVENT, "session_uid": 6, "events": {"event_type": "SEND"}})
        self.assertEqual(get_lifecycle().view()["phase"], "ended")
        self.assertEqual(get_lifecycle().view()["sessions"][0]["outcome"], "ended")

    def test_a_provisional_selection_binds_when_the_session_packet_matches(self) -> None:
        from telemetry.session_lifecycle import select_provisional_circuit

        select_provisional_circuit(11, source="manual", track_name="Monza")
        state = TelemetryState()
        state.update({"packet_id": PACKET_ID_LAP_DATA, "session_uid": 70})
        self.assertEqual(get_lifecycle().view()["phase"], "pre_race_provisional")
        state.update(
            {
                "packet_id": PACKET_ID_SESSION,
                "session_uid": 70,
                "session": {"track_id": 11, "track_name": "Monza"},
                "session_data": {"track_id": 11, "session_type": 15},
            }
        )
        view = state.get_latest()["session_lifecycle"]
        self.assertEqual(view["phase"], "live_confirmed")
        self.assertTrue(view["bound_to_session"])
        self.assertEqual(view["binding"]["session_uid"], "70")
        self.assertEqual(view["user_choice"]["track_id"], 11)
        self.assertFalse(view["operational_promoted"])


if __name__ == "__main__":
    unittest.main()
