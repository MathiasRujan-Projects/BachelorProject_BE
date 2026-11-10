"""Phase 7.4 personalized driver-model lifecycle: calibration, registry, shadow, fallback."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.driver_dna import uid_str  # noqa: E402
from telemetry.driver_model_lifecycle import (  # noqa: E402
    KIND_REAL,
    KIND_SYNTHETIC,
    LIVE_ACTIVATION_REASON,
    SCHEMA_VERSION,
    activation_status,
    adaptation_trace,
    calibrate,
    compare_models,
    data_fingerprint,
    deselect_model,
    get_model,
    list_models,
    load_registry,
    refuse_activation,
    resolve_shadow_prior,
    select_model,
    selected_status,
    shadow_prediction,
)
from telemetry.race_state import LapSnapshot  # noqa: E402
from telemetry.strategy_model import (  # noqa: E402
    FUEL_EFFECT_MS_PER_KG,
    _phase5_prediction,
    fit_prior,
)
from telemetry.synthetic_race import (  # noqa: E402
    SCENARIO_IDS,
    STYLES,
    generate_fixed_race,
    is_synthetic_session_uid,
    snapshots_only,
    toy_calibration,
    scenario_specs,
)

BURN_KG = 1.5
FUEL0_KG = 100.0
SRC = (BACKEND / "telemetry" / "driver_model_lifecycle.py").read_text(encoding="utf-8")


def _race(
    uid: int,
    track: str,
    n: int = 36,
    *,
    base_ms: float = 80_000.0,
    slope_ms: float = 60.0,
    wear_rate: float = 1.2,
    compound: int = 18,
    fuel: float = BURN_KG,
) -> list[LapSnapshot]:
    laps: list[LapSnapshot] = []
    age, wear = 0, 0.0
    for i in range(1, n + 1):
        fuel_start = FUEL0_KG - fuel * (i - 1)
        fuel_end = fuel_start - fuel
        fuel_mid = (fuel_start + fuel_end) / 2
        lap_ms = base_ms + FUEL_EFFECT_MS_PER_KG * fuel_mid + slope_ms * age
        laps.append(
            LapSnapshot(
                session_uid=uid,
                vehicle_idx=21,
                lap_number=i,
                track=track,
                lap_time_ms=int(round(lap_ms)),
                is_outlap=i == 1,
                is_inlap=False,
                compound_at_start=compound,
                tyre_age_at_start=age,
                fuel_at_start_kg=fuel_start,
                fuel_at_end_kg=fuel_end,
                fuel_consumed_kg=fuel,
                stint_id=1,
                lap_in_stint=age + 1,
                wear_avg_start=wear,
                wear_avg_end=wear + wear_rate,
                wear_delta_avg=wear_rate,
                pit_this_lap=False,
                end_position=3,
                weather=0,
                track_temperature=35,
                air_temperature=25,
            )
        )
        wear += wear_rate
        age += 1
    return laps


def _inv(uid: int, track: str, n: int = 36, *, eligible: bool = True, synthetic: bool = False) -> dict:
    return {
        "session_uid": uid_str(uid),
        "track": track,
        "first_seen_at": f"2026-01-{uid:02d}T00:00:00+00:00",
        "n_laps": n,
        "n_green_laps": n - 1,
        "n_stints": 1,
        "compounds": ["C3"],
        "eligible": eligible,
        "synthetic": synthetic,
        "eligibility_reasons": [] if eligible else ["too_few_green_laps"],
    }


def _calibrate(tmp: Path, uids: list[int], snaps: list[LapSnapshot], tracks: list[str], **kw):
    inv = [_inv(u, t) for u, t in zip(uids, tracks)]
    return calibrate(uids, snapshots=snaps, inventory=inv, backend=tmp, **kw)


class ProvenanceTests(unittest.TestCase):
    def test_real_calibration_rejects_synthetic_uid(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            uids = [-7_110_261_100_000_000_000 - i for i in range(1, 6)]
            self.assertTrue(all(is_synthetic_session_uid(u) for u in uids))
            with self.assertRaises(ValueError):
                calibrate(uids, backend=tmp)

    def test_synthetic_kind_requires_allow_flag(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            snaps = _race(1, "A")
            with self.assertRaises(ValueError):
                calibrate(
                    [1],
                    kind=KIND_SYNTHETIC,
                    snapshots=snaps,
                    backend=tmp,
                    min_races=1,
                )


class SelectionFloorTests(unittest.TestCase):
    def test_requires_five_real_races(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            snaps = []
            uids = list(range(1, 5))
            for u in uids:
                snaps.extend(_race(u, "A"))
            with self.assertRaises(ValueError):
                _calibrate(tmp, uids, snaps, ["A"] * 4)

    def test_rejects_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            with self.assertRaises(ValueError):
                calibrate([1, 1, 2, 3, 4], backend=Path(raw))


class CalibrationTests(unittest.TestCase):
    def test_parameter_units_and_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            uids = list(range(1, 6))
            snaps = []
            for u in uids:
                snaps.extend(_race(u, f"T{u}", slope_ms=90.0, wear_rate=1.6, fuel=1.3))
            model = _calibrate(tmp, uids, snaps, [f"T{u}" for u in uids], label="unit-test")
            self.assertEqual(model["schema_version"], SCHEMA_VERSION)
            self.assertFalse(model["dna_scores_used"])
            self.assertFalse(model["live_strategy_affected"])
            self.assertFalse(model["activation_eligible"])
            params = model["parameters"]
            self.assertEqual(params["slope_unit"], "ms/lap")
            self.assertEqual(params["wear_unit"], "%/lap")
            self.assertEqual(params["fuel_unit"], "kg/lap")
            self.assertTrue(params["slope_identifiable"])
            self.assertGreater(params["slope_fallback_ms"], 50.0)
            self.assertAlmostEqual(params["fuel_rate_kg"], 1.3, places=2)
            self.assertEqual(model["n_races"], 5)
            self.assertEqual(len(model["data_fingerprint"]), 64)

    def test_fingerprint_changes_when_races_change(self) -> None:
        a = data_fingerprint([_inv(1, "A"), _inv(2, "B")])
        b = data_fingerprint([_inv(1, "A"), _inv(3, "C")])
        self.assertNotEqual(a, b)


class RegistryTests(unittest.TestCase):
    def test_versioned_persist_select_and_deselect(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            uids = list(range(1, 6))
            snaps = []
            for u in uids:
                snaps.extend(_race(u, "A"))
            m1 = _calibrate(tmp, uids, snaps, ["A"] * 5, label="one")
            m2 = _calibrate(tmp, uids, snaps, ["A"] * 5, label="two")
            self.assertNotEqual(m1["model_id"], m2["model_id"])
            listed = list_models(tmp)
            self.assertGreaterEqual(len(listed["models"]), 2)
            sel = select_model(m2["model_id"], tmp)
            self.assertEqual(sel["selected_model_id"], m2["model_id"])
            self.assertEqual(sel["prior_source"], "personalized_driver_model")
            self.assertFalse(sel["live_strategy_affected"])
            gone = deselect_model(tmp)
            self.assertIsNone(gone["selected_model_id"])
            self.assertEqual(gone["prior_source"], "phase5_corpus")

    def test_activation_always_blocked(self) -> None:
        st = activation_status()
        self.assertFalse(st["available"])
        refused = refuse_activation("pdm_x")
        self.assertFalse(refused["activated"])
        self.assertIn("blocked", refused["reason"].lower())
        self.assertEqual(refused["reason"], LIVE_ACTIVATION_REASON)

    def test_concurrent_calibrations_keep_valid_registry(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            uids = list(range(1, 6))
            snaps = []
            for u in uids:
                snaps.extend(_race(u, "A"))

            def work(_i: int) -> str:
                return _calibrate(tmp, uids, snaps, ["A"] * 5)["model_id"]

            with ThreadPoolExecutor(max_workers=6) as pool:
                ids = list(pool.map(work, range(6)))
            listed = list_models(tmp)
            self.assertEqual(len({*ids}), 6)
            self.assertEqual(len(listed["models"]), 6)
            json.loads((tmp / "models" / "phase7" / "driver_models" / "registry.json").read_text(encoding="utf-8"))


class ShadowForecastTests(unittest.TestCase):
    def test_two_calibration_sets_change_early_stint_forecast(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            mild = []
            hot = []
            for u in range(1, 6):
                mild.extend(_race(u, "M", slope_ms=40.0, wear_rate=0.8, fuel=1.1))
            for u in range(11, 16):
                hot.extend(_race(u, "H", slope_ms=180.0, wear_rate=2.4, fuel=1.5))
            m_mild = _calibrate(tmp, list(range(1, 6)), mild, ["M"] * 5, label="mild")
            m_hot = _calibrate(tmp, list(range(11, 16)), hot, ["H"] * 5, label="hot")
            cmp_ = compare_models([m_mild["model_id"], m_hot["model_id"]], tmp)
            self.assertGreater(
                abs(
                    cmp_["parameters"]["slope_fallback_ms"][m_hot["model_id"]]
                    - cmp_["parameters"]["slope_fallback_ms"][m_mild["model_id"]]
                ),
                50.0,
            )
            target = _race(99, "Z", slope_ms=80.0)
            early = target[4]
            prefix = [s for s in target if s.lap_number <= early.lap_number]
            from telemetry.driver_model_lifecycle import load_model_prior

            p_m, _ = load_model_prior(m_mild["model_id"], tmp)
            p_h, _ = load_model_prior(m_hot["model_id"], tmp)
            y_m = shadow_prediction(early, prefix, p_m, 5)
            y_h = shadow_prediction(early, prefix, p_h, 5)
            self.assertIsNotNone(y_m["cum_time_ms"])
            self.assertGreater(abs(float(y_h["cum_time_ms"]) - float(y_m["cum_time_ms"])), 80.0)

            late = target[24]
            prefix_l = [s for s in target if s.lap_number <= late.lap_number]
            y_m2 = shadow_prediction(late, prefix_l, p_m, 1)
            y_h2 = shadow_prediction(late, prefix_l, p_h, 1)
            early_gap = abs(float(y_h["cum_time_ms"]) - float(y_m["cum_time_ms"]))
            late_gap = abs(float(y_h2["cum_time_ms"]) - float(y_m2["cum_time_ms"]))
            self.assertLess(late_gap, early_gap)

    def test_inactive_matches_phase5_estimator(self) -> None:
        hist = []
        for u in range(1, 6):
            hist.extend(_race(u, "A", slope_ms=70.0))
        prior = fit_prior(hist)
        target = _race(9, "Z")
        current = target[10]
        prefix = [s for s in target if s.lap_number <= current.lap_number]
        a = _phase5_prediction(current, prefix, prior, 1)
        b = shadow_prediction(current, prefix, prior, 1)
        self.assertAlmostEqual(a["cum_time_ms"], b["cum_time_ms"], places=6)

    def test_corrupt_registry_raises(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            path = tmp / "models" / "phase7" / "driver_models" / "registry.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{not-json", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_registry(tmp)

    def test_corrupt_model_falls_back(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            d = tmp / "models" / "phase7" / "driver_models" / "pdm_corrupt"
            d.mkdir(parents=True, exist_ok=True)
            (d / "model.json").write_text("{broken", encoding="utf-8")
            hist = []
            for u in range(1, 6):
                hist.extend(_race(u, "A"))
            with patch("telemetry.driver_model_lifecycle.baseline_prior", return_value=fit_prior(hist)):
                _prior, meta = resolve_shadow_prior(selected_model_id="pdm_corrupt", backend=tmp)
                self.assertIn("incompatible_or_missing", str(meta["fallback_reason"]))

    def test_missing_model_falls_back(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            hist = []
            for u in range(1, 6):
                hist.extend(_race(u, "A"))
            with patch("telemetry.driver_model_lifecycle.baseline_prior", return_value=fit_prior(hist)) as mocked:
                prior, meta = resolve_shadow_prior(selected_model_id="pdm_does_not_exist", backend=tmp)
                self.assertIsNotNone(prior)
                self.assertIn("incompatible_or_missing", str(meta["fallback_reason"]))
                mocked.assert_called()

    def test_no_future_lap_in_shadow(self) -> None:
        hist = _race(1, "A")
        prior = fit_prior(hist)
        current = hist[5]
        with self.assertRaises(AssertionError):
            shadow_prediction(current, hist, prior, 1)


class TraceTests(unittest.TestCase):
    def test_trace_records_blend_weights(self) -> None:
        hist = []
        for u in range(1, 6):
            hist.extend(_race(u, "A", slope_ms=50.0))
        prior = fit_prior(hist)
        target = _race(9, "Z", slope_ms=50.0)
        current = target[12]
        prefix = [s for s in target if s.lap_number <= current.lap_number]
        tr = adaptation_trace(current, prefix, prior, model_id=None, prior_source="phase5_corpus")
        self.assertTrue(tr["available"])
        self.assertEqual(tr["slope_prior_weight_laps"], 8.0)
        self.assertGreater(tr["usable_stint_laps"], 3)
        self.assertEqual(tr["wear_source"], "current_stint_live")
        self.assertEqual(tr["fuel_source"], "current_stint_live")
        self.assertIn("not used", tr["diagnostic_only"]["driver_dna_scores"])


class SyntheticIsolationTests(unittest.TestCase):
    def test_four_styles_are_encoded_not_discovered(self) -> None:
        self.assertEqual(STYLES["B_aggressive"].wear_scale, 1.28)
        self.assertEqual(STYLES["C_smooth"].wear_scale, 0.78)
        self.assertLess(STYLES["B_aggressive"].pace_offset_ms, STYLES["C_smooth"].pace_offset_ms)

    def test_toy_scenarios_differ_in_wear(self) -> None:
        cal = toy_calibration(total_laps=20)
        specs = scenario_specs()
        races = {sid: generate_fixed_race(cal, specs[sid]) for sid in SCENARIO_IDS}
        wears = {}
        for sid, race in races.items():
            snaps = snapshots_only(race)
            green = [s.wear_delta_avg for s in snaps if s.wear_delta_avg is not None and not s.is_inlap and not s.is_outlap]
            wears[sid] = float(sum(green) / len(green))
        self.assertGreater(wears["B_aggressive"], wears["A_normal"])
        self.assertLess(wears["C_smooth"], wears["A_normal"])

    def test_synthetic_calibrate_isolated_registry(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            cal = toy_calibration(total_laps=24)
            spec = scenario_specs()["B_aggressive"]
            race = generate_fixed_race(cal, spec)
            snaps = snapshots_only(race)
            model = calibrate(
                [spec.session_uid],
                kind=KIND_SYNTHETIC,
                allow_synthetic=True,
                min_races=1,
                snapshots=snaps,
                inventory=[
                    {
                        "session_uid": uid_str(spec.session_uid),
                        "track": "Catalunya",
                        "n_laps": len(snaps),
                        "n_green_laps": 20,
                        "n_stints": 2,
                        "eligible": False,
                        "synthetic": True,
                        "eligibility_reasons": ["synthetic_session"],
                    }
                ],
                backend=tmp,
                label="synthetic-aggressive",
            )
            self.assertEqual(model["kind"], KIND_SYNTHETIC)
            real = list_models(tmp, kind=KIND_REAL)
            self.assertEqual(real["models"], [])
            with self.assertRaises(ValueError):
                select_model(model["model_id"], tmp)


class ProductionGuardTests(unittest.TestCase):
    def test_source_has_no_dml(self) -> None:
        blob = SRC.upper()
        for needle in ("INSERT INTO", "UPDATE LAP", "DELETE FROM", "DROP TABLE"):
            self.assertNotIn(needle, blob)

    def test_no_active_json_created(self) -> None:
        self.assertFalse((BACKEND / "models" / "phase7" / "driver_models" / "active.json").exists())
        self.assertFalse((BACKEND / "models" / "phase7" / "personalization_lifecycle_v1" / "active.json").exists())

    def test_get_model_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            uids = list(range(1, 6))
            snaps = []
            for u in uids:
                snaps.extend(_race(u, "A"))
            model = _calibrate(tmp, uids, snaps, ["A"] * 5)
            loaded = get_model(model["model_id"], tmp)
            self.assertEqual(loaded["model_id"], model["model_id"])
            self.assertFalse(loaded["activation"]["available"])


if __name__ == "__main__":
    unittest.main()
