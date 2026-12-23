import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import joblib

from telemetry.engineer_v2.tools_registry import ToolSession, plan_for_pit_tool
from telemetry.race_brief import empty_brief, plan_radio
from telemetry.strategy_model import PRIOR_FILE, StrategyPrior, fit_prior, models_dir
from telemetry.strategy_prior_live import (
    LIVE_MANIFEST,
    LIVE_PRIOR_FILE,
    clear_live_prior_cache,
    live_dir,
    publish_live_db_prior,
    resolve_prior_for_plan_for_pit,
)
from tests.test_phase5_review_outcomes import PlanForPitToolTests

REPO = Path(__file__).resolve().parents[1]
TRACKED_MANIFEST = REPO / "models" / "phase5" / "train_manifest.json"


class _TempPhase5(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.phase5 = Path(self._td.name) / "phase5"
        self.phase5.mkdir(parents=True)
        shutil.copy(TRACKED_MANIFEST, self.phase5 / "train_manifest.json")
        self._manifest_before = (self.phase5 / "train_manifest.json").read_bytes()
        self._models_patch = mock.patch("telemetry.strategy_model.models_dir", return_value=self.phase5)
        self._live_patch = mock.patch("telemetry.strategy_prior_live.models_dir", return_value=self.phase5)
        self._models_patch.start()
        self._live_patch.start()
        clear_live_prior_cache()

    def tearDown(self) -> None:
        clear_live_prior_cache()
        self._live_patch.stop()
        self._models_patch.stop()
        self._td.cleanup()


class StrategyPriorLiveTests(_TempPhase5):
    def test_publish_does_not_touch_tracked_train_manifest_or_offline_joblib(self) -> None:
        offline = self.phase5 / PRIOR_FILE
        offline.write_bytes(b"offline-prior-marker")
        prior = fit_prior([])
        publish_live_db_prior(42, prior, track="11")
        self.assertEqual((self.phase5 / "train_manifest.json").read_bytes(), self._manifest_before)
        self.assertEqual(offline.read_bytes(), b"offline-prior-marker")
        self.assertTrue((live_dir() / LIVE_PRIOR_FILE).is_file())
        self.assertTrue((live_dir() / LIVE_MANIFEST).is_file())

    def test_resolve_live_db_refit_when_session_and_track_match(self) -> None:
        prior = fit_prior([])
        publish_live_db_prior(42, prior, track="11")
        clear_live_prior_cache()
        got, source = resolve_prior_for_plan_for_pit({"session_uid": 42, "track_id": 11})
        self.assertEqual(source, "live_db_refit")
        self.assertEqual(got.n_stints, prior.n_stints)

    def test_mismatch_track_ignores_live_uses_joblib(self) -> None:
        prior = fit_prior([])
        publish_live_db_prior(42, prior, track="11")
        clear_live_prior_cache()
        offline = fit_prior([])
        with mock.patch("telemetry.strategy_prior_live.load_prior", return_value=offline):
            got, source = resolve_prior_for_plan_for_pit({"session_uid": 42, "track_id": 12})
        self.assertEqual(source, "joblib")
        self.assertIs(got, offline)

    def test_mismatch_session_ignores_live(self) -> None:
        prior = fit_prior([])
        publish_live_db_prior(42, prior, track="11")
        clear_live_prior_cache()
        with mock.patch("telemetry.strategy_prior_live.load_prior", return_value=None):
            got, source = resolve_prior_for_plan_for_pit({"session_uid": 99, "track_id": 11})
        self.assertEqual(source, "no_prior")

    def test_torn_live_joblib_falls_through_to_joblib(self) -> None:
        prior = fit_prior([])
        publish_live_db_prior(5, prior, track="7")
        clear_live_prior_cache()
        (live_dir() / LIVE_PRIOR_FILE).write_bytes(b"not-a-joblib")
        offline = fit_prior([])
        with mock.patch("telemetry.strategy_prior_live.load_prior", return_value=offline):
            got, source = resolve_prior_for_plan_for_pit({"session_uid": 5, "track_id": 7})
        self.assertEqual(source, "joblib")

    def test_publish_failure_keeps_in_memory_prior(self) -> None:
        prior = fit_prior([])
        with mock.patch(
            "telemetry.strategy_prior_live._atomic_replace",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaises(OSError):
                publish_live_db_prior(100, prior, track="11")
        got, source = resolve_prior_for_plan_for_pit({"session_uid": 100, "track_id": 11})
        self.assertEqual(source, "live_db_refit")

    def test_plan_for_pit_e2e_race_brief_live_db_refit(self) -> None:
        sim_core = PlanForPitToolTests()._live_brief()
        telemetry = {"session": {"track_id": 11}, "session_uid": "1001", "player_car_index": 0}
        brief = plan_radio(
            empty_brief(),
            lap=10,
            live_lap=11,
            session_uid=1001,
            vehicle_idx=0,
            strategy=sim_core.get("strategy"),
            forecast=sim_core.get("forecast"),
            telemetry=telemetry,
        )
        self.assertEqual(brief.get("track_id"), 11)
        prior = fit_prior([])
        publish_live_db_prior(1001, prior, track="11")
        clear_live_prior_cache()
        session = ToolSession(snapshot=telemetry, brief=brief, shadow=None)
        report = plan_for_pit_tool(session, {"pit_lap": 18, "compound": "C4"})
        trace = (report.result or {}).get("trace") or {}
        self.assertEqual(trace.get("prior_source"), "live_db_refit")

    def test_plan_for_pit_e2e_mismatch_track_uses_offline_not_live(self) -> None:
        sim_core = PlanForPitToolTests()._live_brief()
        telemetry = {"session": {"track_id": 12}, "session_uid": "1001", "player_car_index": 0}
        brief = plan_radio(
            empty_brief(),
            lap=10,
            live_lap=11,
            session_uid=1001,
            vehicle_idx=0,
            strategy=sim_core.get("strategy"),
            forecast=sim_core.get("forecast"),
            telemetry=telemetry,
        )
        prior = fit_prior([])
        publish_live_db_prior(1001, prior, track="11")
        clear_live_prior_cache()
        offline = fit_prior([])
        session = ToolSession(snapshot=telemetry, brief=brief, shadow=None)
        with mock.patch("telemetry.strategy_prior_live.load_prior", return_value=offline):
            report = plan_for_pit_tool(session, {"pit_lap": 18, "compound": "C4"})
        trace = (report.result or {}).get("trace") or {}
        self.assertEqual(trace.get("prior_source"), "joblib")

    def test_plan_for_pit_no_prior_when_empty(self) -> None:
        brief = PlanForPitToolTests()._live_brief()
        session = ToolSession(snapshot={}, brief=brief, shadow=None)
        with mock.patch("telemetry.strategy_prior_live.load_prior", return_value=None):
            report = plan_for_pit_tool(session, {"pit_lap": 18, "compound": "C4"})
        trace = (report.result or {}).get("trace") or {}
        self.assertEqual(trace.get("prior_source"), "no_prior")


if __name__ == "__main__":
    unittest.main()