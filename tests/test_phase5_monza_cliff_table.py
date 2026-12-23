"""Monza 27-lap wear-cap plans: laps 1-20, both priors."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_RADIO_PLANNER", "rules")

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.engineer_v2.tools_registry import ToolSession, plan_for_pit_tool  # noqa: E402
from telemetry.phase5_build21_backtest import _raw_best_legal  # noqa: E402
from telemetry.phase5_monza_fixture import monza_27_scenario  # noqa: E402
from telemetry.strategy_model import fit_prior  # noqa: E402
from telemetry.strategy_sim import (  # noqa: E402
    COMPOUND_CHANGE_REQUIRED,
    _rule_ok,
    brief_strategy,
    parse_compound_token,
    plan_wear_cap_pct,
    simulate,
)
from tests.test_strategy_model import _race  # noqa: E402


def _max_wear(best: dict) -> float:
    wears = [float(w) for w in (best.get("stint_wear_end_pct") or []) if w is not None]
    return max(wears) if wears else 0.0


class MonzaWearCapPlans(unittest.TestCase):
    def _plans_table(self, prior, label: str) -> list[dict]:
        race = monza_27_scenario()
        cap = plan_wear_cap_pct()
        rows: list[dict] = []
        for idx in range(min(20, len(race))):
            sim = simulate(
                race[idx],
                race[: idx + 1],
                prior,
                total_laps=27,
                session_type=15,
                track_id=11,
                weather=0,
            )
            if not sim.get("available"):
                rows.append({"lap": race[idx].lap_number, "prior": label, "plan": None})
                continue
            best = sim.get("best") or {}
            flags = list(best.get("flags") or [])
            mx = _max_wear(best)
            ok = mx <= cap or "cliff_exceeded" in flags or "wear_above_cap" in flags
            rows.append(
                {
                    "lap": race[idx].lap_number,
                    "prior": label,
                    "plan": brief_strategy(sim).get("plan"),
                    "max_wear_pct": round(mx, 2),
                    "cap_pct": cap,
                    "flags": flags,
                    "within_cap": mx <= cap + 1e-6,
                }
            )
            self.assertTrue(ok, msg=f"lap {race[idx].lap_number} max wear {mx} without cliff_exceeded")
        return rows

    def test_laps_1_20_test_and_fixture_prior(self) -> None:
        race = monza_27_scenario()
        table = self._plans_table(
            fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C")),
            "test_prior",
        )
        table += self._plans_table(fit_prior(race), "fixture_prior")
        # Emit table for docs / CI logs (deterministic ordering).
        for row in table:
            self.assertIn("lap", row)
        self.assertEqual(len(table), 40)
        self.assertGreaterEqual(len([r for r in table if r.get("plan")]), 36)

    def test_no_10_lap_c5_final_under_cap_when_feasible(self) -> None:
        race = monza_27_scenario()
        cap = plan_wear_cap_pct()
        priors = (
            ("test_prior", fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C"))),
            ("fixture_prior", fit_prior(race)),
        )
        from telemetry.strategy_sim import plan_stint_lap_counts

        for _label, prior in priors:
            for idx in range(20):
                sim = simulate(
                    race[idx], race[: idx + 1], prior, total_laps=27, session_type=15, track_id=11, weather=0
                )
                if not sim.get("available"):
                    continue
                best = sim.get("best") or {}
                flags = list(best.get("flags") or [])
                wears = best.get("stint_wear_end_pct") or []
                stops_json = best.get("stops") or []
                stops_tuples = [(int(s["lap"]), int(s["compound"])) for s in stops_json if isinstance(s, dict)]
                counts = plan_stint_lap_counts(int(sim["lap_number"]), int(sim["total_laps"]), stops_tuples)
                self.assertEqual(sum(counts), int(sim["total_laps"]) - int(sim["lap_number"]))
                if wears:
                    final_wear = float(wears[-1])
                    if "cliff_exceeded" not in flags and "wear_above_cap" not in flags:
                        self.assertLessEqual(final_wear, cap + 1e-6, msg=f"prior={_label} lap={sim['lap_number']}")
                if "cliff_exceeded" in flags:
                    continue
                for s_idx, stop in enumerate(stops_json):
                    if int(stop.get("compound") or 0) != 16:
                        continue
                    stint_n = counts[s_idx + 1] if s_idx + 1 < len(counts) else counts[-1]
                    if stint_n >= 10:
                        idx_wear = s_idx + 1
                        if idx_wear < len(wears):
                            self.assertLessEqual(
                                float(wears[idx_wear]),
                                cap,
                                msg=f"prior={_label} lap={sim['lap_number']}",
                            )


class RawLegalityMetric(unittest.TestCase):
    def test_two_compound_rule_rejects_c5_only_finish(self) -> None:
        self.assertFalse(_rule_ok({16}, [], compound_rule=COMPOUND_CHANGE_REQUIRED))

    def test_raw_best_legal_uses_forced_two_compound_rule(self) -> None:
        race = monza_27_scenario()
        prior = fit_prior(race)
        cur = race[10]
        sim = simulate(cur, race[:11], prior, total_laps=27, session_type=15, track_id=11, weather=0)
        self.assertTrue(sim.get("available"))
        self.assertTrue(
            _raw_best_legal(
                sim,
                cur=cur,
                race=race,
                prior=prior,
                total_laps=27,
                track_id=11,
                compound_rule=COMPOUND_CHANGE_REQUIRED,
            )
        )


class PlanForPitCompoundTests(unittest.TestCase):
    def _session(self) -> ToolSession:
        race = monza_27_scenario()
        prior = fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C"))
        sim = simulate(race[9], race[:10], prior, total_laps=27, session_type=15, track_id=11, weather=0)
        brief = {"lap": 10, "strategy": dict(sim), "forecast": {"available": True, "state": sim.get("state") or {}}}
        return ToolSession(snapshot={}, brief=brief, shadow=None)

    def test_load_prior_none_uses_no_prior(self) -> None:
        with (
            mock.patch("telemetry.strategy_prior_live._try_live_db_refit", return_value=None),
            mock.patch("telemetry.strategy_prior_live.load_prior", return_value=None),
        ):
            report = plan_for_pit_tool(self._session(), {"pit_lap": 18, "compound": "C4"})
        self.assertEqual(report.source, "phase5_sim")
        trace = (report.result or {}).get("trace") or {}
        self.assertEqual(trace.get("prior_source"), "no_prior")

    def test_parse_compound_tokens(self) -> None:
        basis = {"tyre_labels": {"17": "softs", "18": "mediums"}, "models": {"17": {}, "18": {}}}
        self.assertEqual(parse_compound_token("C5", basis), 16)
        self.assertEqual(parse_compound_token("soft", basis), 17)
        self.assertEqual(parse_compound_token("morbida", basis), 17)
        self.assertEqual(parse_compound_token("16", basis), 16)
        self.assertEqual(parse_compound_token("mediums", basis), 18)

    def test_illegal_c5_returns_explanation(self) -> None:
        with (
            mock.patch("telemetry.strategy_prior_live._try_live_db_refit", return_value=None),
            mock.patch("telemetry.strategy_prior_live.load_prior", return_value=None),
        ):
            report = plan_for_pit_tool(self._session(), {"pit_lap": 17, "compound": "C5"})
        result = report.result or {}
        self.assertIn("explanation", result)
        self.assertIsNotNone(result.get("requested_compound"))

    def test_c5_at_lap_12_legal_false_with_best_alternative(self) -> None:
        race = monza_27_scenario()
        prior = fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C"))
        sim = simulate(race[10], race[:11], prior, total_laps=27, session_type=15, track_id=11, weather=0)
        brief = {"lap": 11, "strategy": dict(sim), "forecast": {"available": True, "state": sim.get("state") or {}}}
        session = ToolSession(snapshot={}, brief=brief, shadow=None)
        with (
            mock.patch("telemetry.strategy_prior_live._try_live_db_refit", return_value=None),
            mock.patch("telemetry.strategy_prior_live.load_prior", return_value=None),
        ):
            report = plan_for_pit_tool(session, {"pit_lap": 12, "compound": "C5"})
        result = report.result or {}
        self.assertTrue(result.get("available"))
        self.assertFalse(result.get("legal"))
        self.assertFalse(result.get("requested_feasible"))
        self.assertEqual(result.get("requested_compound"), 16)
        self.assertIsNotNone(result.get("best_alternative_compound"))
        self.assertIsNotNone(result.get("best_alternative_plan"))


if __name__ == "__main__":
    unittest.main()