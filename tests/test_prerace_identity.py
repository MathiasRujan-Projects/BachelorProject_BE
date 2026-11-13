"""Phase 10 snapshot identity once a circuit can be selected before UDP."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from telemetry.prerace_strategy import handoff, load_snapshot, save_snapshot, store_provisional_plan
from telemetry.voice_talkback.context import RaceContext, build_context
from telemetry.voice_talkback.v2.tools import prerace_strategy_snapshot


def _plan(track_id, session_uid, stops=1):
    return {
        "current": {
            "status": "ready",
            "version": "phase10_prerace_v1",
            "time_basis": "relative",
            "session": {"session_uid": session_uid, "track_id": track_id, "track_name": "Mexico" if track_id == 19 else "other"},
            "recommended": {"stops": stops, "pit_laps": [30], "compounds": ["MEDIUM"]},
        }
    }


class ContextLabelTests(unittest.TestCase):
    def test_an_empty_context_does_not_invent_a_circuit(self) -> None:
        ctx = build_context({})
        self.assertIsNone(ctx.session_uid)
        self.assertEqual(ctx.lifecycle_phase, "idle")
        self.assertFalse(ctx.lifecycle_provisional)
        self.assertIsNone(ctx.provisional_track_id)
        self.assertFalse(ctx.bound_to_session)

    def test_a_provisional_lifecycle_block_is_labelled_provisional(self) -> None:
        ctx = build_context(
            {
                "session_lifecycle": {
                    "phase": "pre_race_provisional",
                    "user_choice": {"track_id": 19, "track_name": "Mexico"},
                    "binding": {"bound_to_session": False, "session_uid": None, "track_id": None},
                }
            }
        )
        self.assertTrue(ctx.lifecycle_provisional)
        self.assertEqual(ctx.lifecycle_phase, "pre_race_provisional")
        self.assertEqual(ctx.provisional_track_id, 19)
        self.assertEqual(ctx.provisional_track_name, "Mexico")
        self.assertIsNone(ctx.session_uid)
        self.assertFalse(ctx.bound_to_session)


class AdapterIdentityTests(unittest.TestCase):
    def test_provisional_track_match_is_returned_and_not_bound(self) -> None:
        fixture = _plan(19, None)
        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
            ctx = RaceContext(
                session_uid=None,
                lifecycle_phase="pre_race_provisional",
                lifecycle_provisional=True,
                provisional_track_id=19,
                provisional_track_name="Mexico",
            )
            report = prerace_strategy_snapshot(ctx)
        self.assertTrue(report.available)
        self.assertEqual(report.result["identity"], "provisional_track_match")
        self.assertFalse(report.result["bound_to_session"])
        self.assertFalse(report.result["operational_promoted"])
        self.assertEqual(report.result["recommended_stops"], 1)
        self.assertEqual(report.result["track_id"], 19)

    def test_provisional_without_a_snapshot_track_stays_unverified(self) -> None:
        fixture = _plan(None, "race-123")
        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
            ctx = RaceContext(session_uid=None, lifecycle_phase="pre_race_provisional", provisional_track_id=19)
            report = prerace_strategy_snapshot(ctx)
        self.assertFalse(report.available)
        self.assertEqual(report.source, "identity_unverified")
        self.assertFalse(report.result["operational_promoted"])

    def test_a_different_track_is_not_a_provisional_match(self) -> None:
        fixture = _plan(19, None)
        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
            ctx = RaceContext(session_uid=None, lifecycle_phase="pre_race_provisional", provisional_track_id=17)
            report = prerace_strategy_snapshot(ctx)
        self.assertFalse(report.available)
        self.assertEqual(report.source, "identity_unverified")

    def test_another_session_uid_is_not_accepted_just_because_the_track_matches(self) -> None:
        fixture = _plan(19, "race-old")
        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
            ctx = RaceContext(
                session_uid="race-new",
                lifecycle_phase="pre_race_provisional",
                provisional_track_id=19,
            )
            report = prerace_strategy_snapshot(ctx)
        self.assertFalse(report.available)
        self.assertEqual(report.source, "other_session")

    def test_mismatch_does_not_expose_the_provisional_plan_as_live(self) -> None:
        fixture = _plan(19, None)
        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
            ctx = RaceContext(
                session_uid="555",
                lifecycle_phase="mismatch",
                provisional_track_id=19,
                bound_to_session=False,
            )
            report = prerace_strategy_snapshot(ctx)
        self.assertFalse(report.available)
        self.assertEqual(report.source, "mismatch")
        self.assertFalse(report.result["bound_to_session"])
        self.assertFalse(report.result["operational_promoted"])

    def test_live_confirmed_still_requires_a_session_match(self) -> None:
        fixture = _plan(19, "race-1")
        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
            wrong = prerace_strategy_snapshot(
                RaceContext(session_uid="race-2", lifecycle_phase="live_confirmed", bound_to_session=False)
            )
        self.assertFalse(wrong.available)
        self.assertEqual(wrong.source, "other_session")
        fixture_missing = _plan(19, None)
        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture_missing):
            missing = prerace_strategy_snapshot(
                RaceContext(session_uid="race-1", lifecycle_phase="live_confirmed", bound_to_session=False)
            )
        self.assertFalse(missing.available)
        self.assertEqual(missing.source, "identity_unverified")
        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
            matched = prerace_strategy_snapshot(
                RaceContext(session_uid="race-1", lifecycle_phase="live_confirmed", bound_to_session=False)
            )
        self.assertTrue(matched.available)
        self.assertEqual(matched.result["identity"], "session_match")
        self.assertFalse(matched.result["bound_to_session"])
        self.assertFalse(matched.result["operational_promoted"])

    def test_a_verified_binding_accepts_the_plan_without_inventing_a_uid(self) -> None:
        fixture = _plan(19, None)
        ctx = RaceContext(
            session_uid="555",
            lifecycle_phase="live_confirmed",
            bound_to_session=True,
            bound_session_uid="555",
            bound_track_id=19,
            provisional_track_id=19,
        )
        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
            report = prerace_strategy_snapshot(ctx)
        self.assertTrue(report.available)
        self.assertEqual(report.result["identity"], "verified_binding")
        self.assertTrue(report.result["bound_to_session"])
        self.assertFalse(report.result["operational_promoted"])
        self.assertIsNone(report.result["session_uid"])

    def test_a_verified_binding_accepts_a_prior_uid_from_the_same_selection(self) -> None:
        fixture = _plan(19, "100")
        ctx = RaceContext(
            session_uid="200",
            lifecycle_phase="live_confirmed",
            bound_to_session=True,
            bound_session_uid="200",
            bound_track_id=19,
            bound_prior_session_uids=("100",),
        )
        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
            report = prerace_strategy_snapshot(ctx)
        self.assertTrue(report.available)
        self.assertEqual(report.result["identity"], "verified_binding")
        self.assertTrue(report.result["bound_to_session"])
        self.assertFalse(report.result["operational_promoted"])

    def test_a_verified_binding_rejects_an_unrelated_session(self) -> None:
        fixture = _plan(19, "999")
        ctx = RaceContext(
            session_uid="200",
            lifecycle_phase="live_confirmed",
            bound_to_session=True,
            bound_session_uid="200",
            bound_track_id=19,
            bound_prior_session_uids=("100",),
        )
        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
            report = prerace_strategy_snapshot(ctx)
        self.assertFalse(report.available)
        self.assertEqual(report.source, "other_session")
        self.assertFalse(report.result["operational_promoted"])

    def test_idle_without_a_context_uid_stays_unverified(self) -> None:
        fixture = _plan(19, "race-123")
        with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
            report = prerace_strategy_snapshot(RaceContext(session_uid=None))
        self.assertFalse(report.available)
        self.assertEqual(report.source, "identity_unverified")
        self.assertIn("context session_uid missing", report.error or "")


class SnapshotStoreTests(unittest.TestCase):
    def test_a_provisional_plan_does_not_replace_a_known_session(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "snapshot.json"
            save_snapshot(
                {
                    "status": "ready",
                    "operational_promoted": False,
                    "recommended": {"stops": 2},
                    "session": {"session_uid": "5", "track_id": 19, "total_laps": 71},
                },
                path=path,
            )
            stored = store_provisional_plan(
                {
                    "status": "ready",
                    "operational_promoted": False,
                    "recommended": {"stops": 1},
                    "session": {"session_uid": None, "track_id": 17, "identity": "provisional", "bound_to_session": False},
                },
                path=path,
            )
            self.assertFalse(stored["overwrote_current"])
            loaded = load_snapshot(path=path)
            self.assertEqual(loaded["current"]["session"]["session_uid"], "5")
            self.assertEqual(loaded["current"]["session"]["track_id"], 19)
            self.assertEqual(loaded["provisional_plan"]["session"]["track_id"], 17)
            self.assertFalse(loaded["provisional_plan"]["operational_promoted"])

    def test_handoff_mismatch_is_not_a_live_match(self) -> None:
        document = {
            "recommended": {"stops": 2},
            "session": {"track_id": 19, "total_laps": 71, "start_compound": 17},
            "status": "ready",
        }
        result = handoff(
            document,
            {"session_uid": "8", "total_laps": 71, "start_compound": 17, "track_id": 17},
            lifecycle={"phase": "mismatch", "bound_to_session": False, "user_choice": {"track_id": 19}},
        )
        self.assertEqual(result["status"], "stale")
        self.assertIn("circuit_mismatch", result["reasons"])
        self.assertNotIn("matches_live_session", result["reasons"])
        self.assertFalse(result["operational_promoted"])


if __name__ == "__main__":
    unittest.main()
