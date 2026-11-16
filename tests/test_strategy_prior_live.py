import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telemetry.engineer_v2.tools_registry import ToolSession, plan_for_pit_tool
from telemetry.strategy_model import PRIOR_FILE, StrategyPrior, fit_prior, models_dir
from telemetry.strategy_prior_live import (
    LIVE_PRIOR_MANIFEST,
    clear_live_prior_cache,
    publish_live_db_prior,
    resolve_prior_for_plan_for_pit,
)
from tests.test_phase5_review_outcomes import PlanForPitToolTests


class StrategyPriorLiveTests(unittest.TestCase):
    def tearDown(self) -> None:
        clear_live_prior_cache()

    def test_resolve_joblib_when_manifest_absent(self) -> None:
        prior = fit_prior([])
        with mock.patch("telemetry.strategy_prior_live.load_prior", return_value=prior):
            got, source = resolve_prior_for_plan_for_pit({"session_uid": 99})
        self.assertEqual(source, "joblib")
        self.assertIs(got, prior)

    def test_resolve_live_db_refit_in_process(self) -> None:
        prior = fit_prior([])
        publish_live_db_prior(42, prior)
        got, source = resolve_prior_for_plan_for_pit({"session_uid": 42})
        self.assertEqual(source, "live_db_refit")
        self.assertEqual(got.n_stints, prior.n_stints)

    def test_resolve_persisted_live_db_refit_cross_process(self) -> None:
        prior = fit_prior([])
        clear_live_prior_cache()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            phase5 = root / "models" / "phase5"
            phase5.mkdir(parents=True)
            with mock.patch("telemetry.strategy_model.models_dir", return_value=phase5):
                with mock.patch("telemetry.strategy_prior_live.models_dir", return_value=phase5):
                    publish_live_db_prior(77, prior)
            with mock.patch("telemetry.strategy_prior_live.load_prior", return_value=prior):
                with mock.patch(
                    "telemetry.strategy_prior_live._manifest_path",
                    return_value=phase5 / LIVE_PRIOR_MANIFEST,
                ):
                    got, source = resolve_prior_for_plan_for_pit({"session_uid": 77})
            self.assertEqual(source, "live_db_refit")
            self.assertIs(got, prior)

    def test_plan_for_pit_uses_live_db_refit_prior_source(self) -> None:
        brief = PlanForPitToolTests()._live_brief()
        brief["session_uid"] = 1001
        session = ToolSession(snapshot={}, brief=brief, shadow=None)
        prior = fit_prior([])
        publish_live_db_prior(1001, prior)
        report = plan_for_pit_tool(session, {"pit_lap": 18, "compound": "C4"})
        trace = (report.result or {}).get("trace") or {}
        self.assertEqual(trace.get("prior_source"), "live_db_refit")

    def test_plan_for_pit_no_prior_when_empty(self) -> None:
        brief = PlanForPitToolTests()._live_brief()
        session = ToolSession(snapshot={}, brief=brief, shadow=None)
        with mock.patch("telemetry.strategy_prior_live.load_prior", return_value=None):
            with mock.patch(
                "telemetry.strategy_prior_live._manifest_for_session",
                return_value=None,
            ):
                report = plan_for_pit_tool(session, {"pit_lap": 18, "compound": "C4"})
        trace = (report.result or {}).get("trace") or {}
        self.assertEqual(trace.get("prior_source"), "no_prior")


if __name__ == "__main__":
    unittest.main()