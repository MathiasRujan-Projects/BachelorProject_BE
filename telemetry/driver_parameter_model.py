"""
PHASE 7.3 — Explicit driver-specific parameter model (offline).

Estimates identifiable characteristics from 5–7 earlier races and optionally
adapts them after completed stints in the current race. Predictions still go
through unmodified Phase 5 v2 rollout (``_phase5_prediction``) with a
constructed ``StrategyPrior``.

Does not change live BOX, Phase 5 production files, Driver DNA JSON, ns1
freeze, or Phase 7.2 artifacts.
"""
from __future__ import annotations

import copy
import hashlib
import logging
import math
import statistics
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any, Optional, Sequence

import numpy as np

from telemetry.driver_dna import (
    MAX_RACES as DNA_MAX_RACES,
    MIN_RACES as DNA_MIN_RACES,
    intensity,
    parse_uid,
    theil_sen_slope,
    uid_str,
)
from telemetry.feature_validator import COMPOUND_NAMES
from telemetry.lap_builder import find_backend_dir
from telemetry.personalized_ml import (
    ExperimentCorpus,
    RaceBundle,
    _eligible_dev_races,
    _filter_rows,
    _prior_snaps,
    assert_earlier_only,
    chronological_races,
    clustered_mae_diff,
    compound_label,
    group_metrics,
    select_profile_history,
)
from telemetry.race_state import LapSnapshot, is_green_lap
from telemetry.strategy_model import (
    FUEL_EFFECT_MS_PER_KG,
    MIN_LIVE_LAPS_FOR_SLOPE,
    MIN_STINT_LAPS_FOR_SLOPE,
    MODEL_VERSION as PHASE5_VERSION,
    StrategyPrior,
    _phase5_prediction,
    clean_stint_laps,
    corrected_time_ms,
    fit_prior,
    horizon_target,
    ols_slope,
    softness,
    stint_slope_rows,
    wear_rows,
)

logger = logging.getLogger("telemetry.driver_parameter_model")

SCHEMA_VERSION = "driver_parameter_model_v1"
MIN_PROFILE_RACES = DNA_MIN_RACES
MAX_PROFILE_RACES = DNA_MAX_RACES
HORIZONS: tuple[int, ...] = (1, 3, 5)
APPROACHES: tuple[str, ...] = ("A", "B", "C", "D")
POOL_N0 = 2.0
MIN_COMPOUND_STINTS = 2
MIN_FRESH_TRANSITIONS = 3
MIN_INTENSITY_PAIRS = 40
ADAPT_MIN_STINT_LAPS = 5
ANOMALY_K = 3.0
APRIORI_RESIDUAL_MAD_MS = 600.0
PRACTICAL_PACE_MAE_MS = 50.0

PHASE5_ASSESSMENT = {
    "already_driver_specific": {
        "historical_slope_prior": (
            "fit_prior Ridge(softness, track_temperature) on this driver's earlier "
            "stints. With one human in the corpus this IS historical personalization."
        ),
        "historical_wear_prior": (
            "Wear Ridge exists but Phase 5 v2 only uses it when the current stint "
            "has no usable wear lap. Live wear dominates."
        ),
        "historical_fuel_prior": "Mean green-lap burn from earlier races; live recent mean overrides it.",
        "online_pace_anchor": "Last ≤3 clean laps of the current stint (fuel-corrected).",
        "online_slope_blend": "Prior weight 8 laps vs observed OLS on current-stint clean laps.",
        "online_wear": "Recency-weighted current-stint wear; prior is fallback only.",
        "online_fuel": "Recent green mean; historical mean only if none.",
    },
    "fixed_assumptions": {
        "fuel_effect_ms_per_kg": FUEL_EFFECT_MS_PER_KG,
        "blend_weights": "a priori, not fitted on LORO",
        "clean_lap_margin_ms": 2500.0,
    },
    "not_in_phase5": [
        "compound-specific hierarchical slope (partial pooling)",
        "explicit residual MAD / forecast intervals",
        "fresh-tyre offset after a stop",
        "cross-stint adaptation inside the current race",
        "intensity-conditioned wear or fuel",
    ],
    "one_driver": (
        "Historical priors cannot be separated into 'this driver' vs 'F1 26 cars'. "
        "Variant B therefore uses Phase 5's empty-corpus fallbacks (slope 0, wear 0, "
        "no fuel prior), not a multi-driver population model."
    ),
}


def artifact_dir(root=None):
    from pathlib import Path

    return (root or find_backend_dir()) / "models" / "phase7" / "driver_parameter_model_v1"


def main(argv=None):
    from telemetry.driver_parameter_eval import main as eval_main

    return eval_main(argv)


def code_hash() -> str:
    from pathlib import Path

    return hashlib.sha256(Path(__file__).resolve().read_bytes()).hexdigest()


# --------------------------------------------------------------------------- estimates


@dataclass
class ParameterEstimate:
    name: str
    value: Optional[float]
    unit: str
    n: int
    se: Optional[float]
    identifiable: bool
    method: str
    missing: bool
    notes: str = ""

    def public(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DriverParameterProfile:
    schema_version: str
    session_uids: list[str]
    session_uids_pg: list[int]
    n_races: int
    n_stints: int
    n_green: int
    circuits: list[str]
    compounds: list[str]
    slope_global_ms: ParameterEstimate
    slope_by_softness: dict[str, ParameterEstimate]
    wear_global_pct: ParameterEstimate
    wear_by_softness: dict[str, ParameterEstimate]
    fuel_kg: ParameterEstimate
    residual_mad_ms: ParameterEstimate
    residual_sd_ms: ParameterEstimate
    fresh_offset_ms: ParameterEstimate
    intensity_median: ParameterEstimate
    intensity_wear_corr: ParameterEstimate
    insufficient_history: bool = False
    reason: Optional[str] = None

    def public(self) -> dict[str, Any]:
        d = asdict(self)
        return d


def _est(
    name: str,
    values: Sequence[float],
    unit: str,
    *,
    method: str,
    min_n: int,
    notes: str = "",
    robust: bool = False,
) -> ParameterEstimate:
    xs = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    if len(xs) < min_n:
        return ParameterEstimate(
            name=name,
            value=None,
            unit=unit,
            n=len(xs),
            se=None,
            identifiable=False,
            method=method,
            missing=True,
            notes=notes or "insufficient sample",
        )
    if robust:
        xs_s = sorted(xs)
        value = float(statistics.median(xs_s))
        mad = float(np.median(np.abs(np.asarray(xs_s) - value)))
        se = 1.4826 * mad / math.sqrt(len(xs)) if xs else None
    else:
        value = float(np.mean(xs))
        sd = float(np.std(xs, ddof=1)) if len(xs) > 1 else 0.0
        se = sd / math.sqrt(len(xs)) if xs else None
    return ParameterEstimate(
        name=name,
        value=value,
        unit=unit,
        n=len(xs),
        se=se,
        identifiable=True,
        method=method,
        missing=False,
        notes=notes,
    )


def _pool(group_mean: float, group_n: int, global_mean: float, n0: float = POOL_N0) -> float:
    return (group_n * group_mean + n0 * global_mean) / (group_n + n0)


def _soft_key(soft: Optional[float]) -> Optional[str]:
    if soft is None or not math.isfinite(float(soft)):
        return None
    return f"{float(soft):.0f}"


def _residual_ms(snaps: Sequence[LapSnapshot]) -> list[float]:
    """Fuel-and-age residuals on Phase 5 clean stint laps only (not raw green laps)."""
    by_stint: dict[Any, list[LapSnapshot]] = defaultdict(list)
    for s in snaps:
        if s.stint_id is None:
            continue
        by_stint[s.stint_id].append(s)
    out: list[float] = []
    for members in by_stint.values():
        members = sorted(members, key=lambda s: s.lap_number)
        if not members:
            continue
        clean = clean_stint_laps(members, members[-1])
        if len(clean) < MIN_STINT_LAPS_FOR_SLOPE:
            continue
        xs = [float(s.tyre_age_at_start) for s in clean if s.tyre_age_at_start is not None]
        ys = [float(corrected_time_ms(s)) for s in clean if corrected_time_ms(s) is not None]
        if len(xs) != len(ys) or len(xs) < MIN_STINT_LAPS_FOR_SLOPE:
            continue
        slope = theil_sen_slope(xs, ys) or 0.0
        intercept = float(np.median([y - slope * x for x, y in zip(xs, ys)]))
        out.extend(y - (intercept + slope * x) for x, y in zip(xs, ys))
    return out


def _stint_residual_mads(snaps: Sequence[LapSnapshot]) -> list[float]:
    by_stint: dict[Any, list[LapSnapshot]] = defaultdict(list)
    for s in snaps:
        if s.stint_id is None:
            continue
        by_stint[(s.session_uid, s.stint_id)].append(s)
    mads: list[float] = []
    for members in by_stint.values():
        members = sorted(members, key=lambda s: s.lap_number)
        if not members:
            continue
        clean = clean_stint_laps(members, members[-1])
        if len(clean) < MIN_STINT_LAPS_FOR_SLOPE:
            continue
        xs = [float(s.tyre_age_at_start) for s in clean if s.tyre_age_at_start is not None]
        ys = [float(corrected_time_ms(s)) for s in clean if corrected_time_ms(s) is not None]
        if len(xs) != len(ys) or len(xs) < MIN_STINT_LAPS_FOR_SLOPE:
            continue
        slope = theil_sen_slope(xs, ys) or 0.0
        intercept = float(np.median([y - slope * x for x, y in zip(xs, ys)]))
        res = [y - (intercept + slope * x) for x, y in zip(xs, ys)]
        med = float(np.median(res))
        mads.append(float(np.median(np.abs(np.asarray(res) - med))))
    return mads


def _fresh_offsets(snaps: Sequence[LapSnapshot]) -> list[float]:
    by_stint: dict[Any, list[LapSnapshot]] = defaultdict(list)
    for s in snaps:
        if s.stint_id is None:
            continue
        by_stint[s.stint_id].append(s)
    offsets: list[float] = []
    for members in by_stint.values():
        members = sorted(members, key=lambda s: s.lap_number)
        if not members:
            continue
        if min(s.lap_number for s in members) <= 1:
            continue
        green = [s for s in members if is_green_lap(s) and corrected_time_ms(s) is not None and s.tyre_age_at_start is not None]
        early = [s for s in green if int(s.tyre_age_at_start) <= 1]
        later = [s for s in green if 3 <= int(s.tyre_age_at_start) <= 10]
        if len(early) < 1 or len(later) < 3:
            continue
        later_xs = [float(s.tyre_age_at_start) for s in later]
        later_ys = [float(corrected_time_ms(s)) for s in later]
        slope = ols_slope(later_xs, later_ys) or 0.0
        intercept = float(np.mean([y - slope * x for x, y in zip(later_xs, later_ys)]))
        for s in early:
            expected = intercept + slope * float(s.tyre_age_at_start)
            offsets.append(float(corrected_time_ms(s)) - expected)
    return offsets


def _intensity_wear_pairs(laps: Sequence[dict[str, Any]]) -> list[tuple[float, float]]:
    pairs = []
    for row in laps:
        inten = intensity(row)
        wear = row.get("tyre_wear_delta_avg")
        if inten is None or wear is None:
            continue
        if float(wear) < -1.0:
            continue
        if not row.get("lap_time_ms") or row.get("is_outlap") or row.get("is_inlap") or row.get("pit_this_lap"):
            continue
        pairs.append((float(inten), float(wear)))
    return pairs


def estimate_profile(races: Sequence[RaceBundle]) -> DriverParameterProfile:
    """Driver parameters from these races only. Caller must exclude the target session."""
    snaps: list[LapSnapshot] = []
    laps: list[dict[str, Any]] = []
    for r in races:
        snaps.extend(r.snapshots_player)
        laps.extend(r.player_laps)
    stints = stint_slope_rows(snaps)
    wrows = wear_rows(snaps)
    slopes = [s.slope_ms_per_lap for s in stints]
    slope_global = _est("slope_global_ms", slopes, "ms/lap", method="weighted_stint_mean", min_n=2, robust=True)
    if stints:
        w = np.asarray([s.n_laps for s in stints], dtype=float)
        slope_global.value = float(np.average([s.slope_ms_per_lap for s in stints], weights=w))
        slope_global.method = "lap-weighted mean of stint OLS slopes"
        slope_global.identifiable = True
        slope_global.missing = False

    by_soft: dict[str, list[float]] = defaultdict(list)
    for s in stints:
        k = _soft_key(s.softness)
        if k:
            by_soft[k].append(s.slope_ms_per_lap)
    gval = slope_global.value if slope_global.value is not None else 0.0
    slope_map: dict[str, ParameterEstimate] = {}
    for k, vals in sorted(by_soft.items()):
        raw = _est(f"slope_softness_{k}", vals, "ms/lap", method="partial_pool", min_n=MIN_COMPOUND_STINTS)
        if raw.value is not None and slope_global.value is not None:
            raw.value = _pool(raw.value, raw.n, gval)
            raw.notes = f"James-Stein pool toward global with n0={POOL_N0}"
        slope_map[k] = raw

    wears = [w.wear_delta_pct for w in wrows]
    wear_global = _est("wear_global_pct", wears, "%/lap", method="mean_usable_laps", min_n=8, robust=True)
    wear_soft: dict[str, list[float]] = defaultdict(list)
    for w in wrows:
        k = _soft_key(w.softness)
        if k:
            wear_soft[k].append(w.wear_delta_pct)
    wg = wear_global.value if wear_global.value is not None else 0.0
    wear_map: dict[str, ParameterEstimate] = {}
    for k, vals in sorted(wear_soft.items()):
        raw = _est(f"wear_softness_{k}", vals, "%/lap", method="partial_pool", min_n=8)
        if raw.value is not None and wear_global.value is not None:
            raw.value = _pool(raw.value, raw.n, wg)
        wear_map[k] = raw

    fuels = [float(s.fuel_consumed_kg) for s in snaps if is_green_lap(s) and s.fuel_consumed_kg is not None]
    fuel = _est("fuel_kg_per_lap", fuels, "kg/lap", method="green_lap_median", min_n=10, robust=True)

    residuals = _residual_ms(snaps)
    stint_mads = _stint_residual_mads(snaps)
    mad = _est(
        "residual_mad_ms",
        stint_mads,
        "ms",
        method="median_of_per_stint_MAD",
        min_n=3,
        robust=True,
        notes="Equal-stint median of clean-lap residual MAD. Not pooled across circuits as if i.i.d.",
    )
    sd = _est("residual_sd_ms", residuals, "ms", method="pooled_clean_lap_SD", min_n=15)
    if residuals and len(residuals) >= 15:
        sd.value = float(np.std(residuals, ddof=1))
        sd.identifiable = True
        sd.missing = False

    fresh_vals = _fresh_offsets(snaps)
    fresh = _est(
        "fresh_tyre_offset_ms",
        fresh_vals,
        "ms",
        method="early_minus_projected_later",
        min_n=MIN_FRESH_TRANSITIONS,
        robust=True,
        notes="Positive = first green laps slower than later-stint projection. Race-start stints excluded.",
    )
    if fresh.identifiable and fresh.value is not None and abs(float(fresh.value)) > 1500.0:
        fresh.identifiable = False
        fresh.notes = (
            f"Estimated {fresh.value:.0f} ms but rejected: |offset| > 1500 ms is not a "
            "plausible warm-up; outlaps/traffic/compound changes are confounded. Phase 5 anchor kept."
        )

    ints = []
    for row in laps:
        v = intensity(row)
        if v is not None:
            ints.append(v)
    inten = _est("intensity_median", ints, "0-1", method="green_lap_median", min_n=20, robust=True)

    pairs = _intensity_wear_pairs(laps)
    corr_est = ParameterEstimate(
        name="intensity_wear_corr",
        value=None,
        unit="pearson_r",
        n=len(pairs),
        se=None,
        identifiable=False,
        method="pearson_uncontrolled",
        missing=True,
        notes="Not used as a wear multiplier unless identifiable after compound control.",
    )
    if len(pairs) >= MIN_INTENSITY_PAIRS:
        a = np.asarray([p[0] for p in pairs], dtype=float)
        b = np.asarray([p[1] for p in pairs], dtype=float)
        if float(np.std(a)) > 1e-9 and float(np.std(b)) > 1e-9:
            r = float(np.corrcoef(a, b)[0, 1])
            corr_est.value = r
            corr_est.missing = False
            # Circuit/compound confounding: do not treat as identifiable for prediction.
            corr_est.identifiable = False
            corr_est.notes = (
                f"r={r:.3f} on {len(pairs)} laps, not residualized by circuit/compound. "
                "Not applied to wear or slope."
            )

    circuits = sorted({r.track for r in races})
    compounds = sorted({c for r in races for c in (r.compounds or [])})
    return DriverParameterProfile(
        schema_version=SCHEMA_VERSION,
        session_uids=[uid_str(r.session_uid) for r in races],
        session_uids_pg=[int(r.session_uid) for r in races],
        n_races=len(races),
        n_stints=len(stints),
        n_green=sum(1 for s in snaps if is_green_lap(s)),
        circuits=circuits,
        compounds=compounds,
        slope_global_ms=slope_global,
        slope_by_softness=slope_map,
        wear_global_pct=wear_global,
        wear_by_softness=wear_map,
        fuel_kg=fuel,
        residual_mad_ms=mad,
        residual_sd_ms=sd,
        fresh_offset_ms=fresh,
        intensity_median=inten,
        intensity_wear_corr=corr_est,
        insufficient_history=len(races) < MIN_PROFILE_RACES,
        reason=None if len(races) >= MIN_PROFILE_RACES else "fewer than 5 earlier eligible races",
    )


def leave_one_race_stability(races: Sequence[RaceBundle]) -> dict[str, Any]:
    """Refit the driver profile after dropping each calibration race.

    Remaining races must still meet the 5-race floor. This is a one-driver
    jackknife of the historical window, not a multi-driver stability check.
    """
    races = list(races)
    keys = ("slope_global_ms", "wear_global_pct", "fuel_kg", "residual_mad_ms")
    if len(races) < MIN_PROFILE_RACES + 1:
        return {
            "n_races": len(races),
            "n_refits": 0,
            "reason": "need at least 6 races so dropping one still meets the 5-race floor",
        }
    full = estimate_profile(races)
    drops: list[dict[str, Any]] = []
    for i, dropped in enumerate(races):
        remaining = [r for j, r in enumerate(races) if j != i]
        prof = estimate_profile(remaining)
        if dropped.session_uid in prof.session_uids_pg:
            raise AssertionError("dropped calibration race leaked into leave-one-out profile")
        row: dict[str, Any] = {
            "dropped_session_uid": uid_str(dropped.session_uid),
            "dropped_track": dropped.track,
            "n_remaining": len(remaining),
        }
        for key in keys:
            fv = getattr(full, key).value
            lv = getattr(prof, key).value
            row[key] = {
                "full": fv,
                "loo": lv,
                "delta": None if fv is None or lv is None else float(lv) - float(fv),
            }
        drops.append(row)
    summary: dict[str, Any] = {}
    for key in keys:
        deltas = [r[key]["delta"] for r in drops if r[key]["delta"] is not None]
        summary[key] = {
            "n": len(deltas),
            "mean_abs_delta": float(np.mean(np.abs(deltas))) if deltas else None,
            "max_abs_delta": float(max(abs(d) for d in deltas)) if deltas else None,
            "min_delta": float(min(deltas)) if deltas else None,
            "max_delta": float(max(deltas)) if deltas else None,
        }
    return {
        "n_races": len(races),
        "n_refits": len(drops),
        "full": {k: getattr(full, k).public() for k in keys},
        "drops": drops,
        "summary": summary,
        "note": "One-driver leave-one-calibration-race-out. Not a multi-driver jackknife.",
    }


def profile_from_earlier(earlier: Sequence[RaceBundle], target: RaceBundle) -> Optional[DriverParameterProfile]:
    selected = select_profile_history(earlier)
    if selected is None:
        return None
    assert_earlier_only(target, selected)
    profile = estimate_profile(selected)
    if target.session_uid in profile.session_uids_pg:
        raise AssertionError("target session leaked into driver parameter profile")
    return profile


# --------------------------------------------------------------------------- priors


class HierarchicalLookup:
    """sklearn-like predictor: first column is compound softness."""

    def __init__(self, by_soft: dict[str, ParameterEstimate], global_value: Optional[float], fallback: float) -> None:
        self.by_soft = by_soft
        self.global_value = global_value
        self.fallback = fallback

    def predict(self, X: Any) -> np.ndarray:
        arr = np.asarray(X, dtype=float)
        if arr.ndim == 1:
            arr = arr.reshape(1, -1)
        out = []
        for row in arr:
            soft = row[0] if row.size else float("nan")
            key = _soft_key(soft)
            est = self.by_soft.get(key or "")
            if est is not None and est.identifiable and est.value is not None:
                out.append(float(est.value))
            elif self.global_value is not None:
                out.append(float(self.global_value))
            else:
                out.append(float(self.fallback))
        return np.asarray(out, dtype=float)


def impersonal_prior() -> StrategyPrior:
    """Phase 5 empty-corpus fallbacks. Not a multi-driver population model."""
    return StrategyPrior(
        slope_model=None,
        slope_fallback_ms=0.0,
        wear_model=None,
        wear_fallback_pct=0.0,
        fuel_rate_kg=None,
        train_session_uids=[],
        train_tracks=[],
        n_stints=0,
        n_wear_laps=0,
        model_version=PHASE5_VERSION,
    )


def prior_from_profile(profile: DriverParameterProfile) -> StrategyPrior:
    slope_fb = profile.slope_global_ms.value if profile.slope_global_ms.value is not None else 0.0
    wear_fb = profile.wear_global_pct.value if profile.wear_global_pct.value is not None else 0.0
    slope_model = HierarchicalLookup(profile.slope_by_softness, profile.slope_global_ms.value, slope_fb)
    wear_model = HierarchicalLookup(profile.wear_by_softness, profile.wear_global_pct.value, wear_fb)
    fuel = profile.fuel_kg.value if profile.fuel_kg.identifiable else None
    return StrategyPrior(
        slope_model=slope_model,
        slope_fallback_ms=float(slope_fb),
        wear_model=wear_model,
        wear_fallback_pct=float(wear_fb),
        fuel_rate_kg=None if fuel is None else float(fuel),
        train_session_uids=list(profile.session_uids_pg),
        train_tracks=list(profile.circuits),
        n_stints=profile.n_stints,
        n_wear_laps=profile.wear_global_pct.n,
        model_version=PHASE5_VERSION,
    )


# --------------------------------------------------------------------------- live adaptation


@dataclass
class LiveAdapter:
    """Updates persistent driver parameters after completed stints. Causal through L."""

    profile: DriverParameterProfile
    last_stint_id: Optional[int] = None
    last_committed_stint: Optional[int] = None

    def copy(self) -> "LiveAdapter":
        return LiveAdapter(profile=copy.deepcopy(self.profile), last_stint_id=self.last_stint_id, last_committed_stint=self.last_committed_stint)

    def observe(self, current: LapSnapshot, seen: Sequence[LapSnapshot]) -> None:
        if current.stint_id is None:
            return
        if self.last_stint_id is not None and current.stint_id != self.last_stint_id:
            prev = [s for s in seen if s.stint_id == self.last_stint_id and s.lap_number < current.lap_number]
            self._commit_stint(prev)
            self.last_committed_stint = self.last_stint_id
        self.last_stint_id = current.stint_id

    def _commit_stint(self, stint_laps: Sequence[LapSnapshot]) -> None:
        if not stint_laps:
            return
        last = max(stint_laps, key=lambda s: s.lap_number)
        clean = clean_stint_laps(stint_laps, last)
        if len(clean) < ADAPT_MIN_STINT_LAPS:
            return
        ages = [float(s.tyre_age_at_start) for s in clean if s.tyre_age_at_start is not None]
        ys = [corrected_time_ms(s) for s in clean]
        ys_f = [float(y) for y in ys if y is not None]
        if len(ages) != len(ys_f) or len(ages) < 3:
            return
        slope = ols_slope(ages, ys_f)
        if slope is None or not math.isfinite(slope):
            return
        mad = self.profile.residual_mad_ms.value or APRIORI_RESIDUAL_MAD_MS
        # Drop the stint if the slope is an extreme outlier vs historical global.
        hist = self.profile.slope_global_ms.value
        if hist is not None and abs(slope - hist) > ANOMALY_K * max(80.0, mad / 4.0):
            return
        soft = softness(clean[0].compound_at_start)
        self._update_slope(slope, _soft_key(soft))
        wears = [float(s.wear_delta_avg) for s in clean if s.wear_delta_avg is not None and s.wear_delta_avg > -1]
        if wears:
            self._update_wear(float(np.median(wears)), _soft_key(soft))
        fuels = [float(s.fuel_consumed_kg) for s in clean if s.fuel_consumed_kg is not None]
        if fuels and self.profile.fuel_kg.value is not None:
            live = float(np.median(fuels))
            n = max(self.profile.fuel_kg.n, 1)
            self.profile.fuel_kg.value = (n * self.profile.fuel_kg.value + live) / (n + 1)
            self.profile.fuel_kg.n = n + 1

    def _update_slope(self, slope: float, key: Optional[str]) -> None:
        g = self.profile.slope_global_ms
        if g.value is not None:
            n = max(g.n, 1)
            g.value = (n * g.value + slope) / (n + 1)
            g.n = n + 1
        if key is None:
            return
        est = self.profile.slope_by_softness.get(key)
        if est is None:
            self.profile.slope_by_softness[key] = ParameterEstimate(
                name=f"slope_softness_{key}",
                value=slope,
                unit="ms/lap",
                n=1,
                se=None,
                identifiable=False,
                method="live_stint_seed",
                missing=False,
                notes="Single current-race stint; not yet identifiable.",
            )
            return
        n = max(est.n, 1)
        base = est.value if est.value is not None else slope
        est.value = (n * base + slope) / (n + 1)
        est.n = n + 1

    def _update_wear(self, wear: float, key: Optional[str]) -> None:
        g = self.profile.wear_global_pct
        if g.value is not None:
            n = max(g.n, 1)
            g.value = (n * g.value + wear) / (n + 1)
            g.n = n + 1
        if key is None:
            return
        est = self.profile.wear_by_softness.get(key)
        if est is None or est.value is None:
            return
        n = max(est.n, 1)
        est.value = (n * est.value + wear) / (n + 1)
        est.n = n + 1

    def prior(self) -> StrategyPrior:
        return prior_from_profile(self.profile)


def apply_fresh_offset(
    pred: dict[str, Optional[float]],
    current: LapSnapshot,
    profile: DriverParameterProfile,
    horizon: int,
) -> dict[str, Optional[float]]:
    """Add a fresh-tyre offset only when the parameter is identifiable.

    Current-stint next-lap forecasts already include early laps in the Phase 5
    anchor, so the offset is applied only when the predicted window still sits
    on very new tyres (age at L+j <= 1) and the historical offset is identified.
    """
    out = dict(pred)
    est = profile.fresh_offset_ms
    if not est.identifiable or est.value is None or pred.get("cum_time_ms") is None:
        return out
    age0 = current.tyre_age_at_start
    if age0 is None:
        return out
    extra = 0.0
    for j in range(1, horizon + 1):
        if float(age0) + j <= 1.5:
            extra += float(est.value)
    if extra == 0.0:
        return out
    out["cum_time_ms"] = float(pred["cum_time_ms"]) + extra
    return out


# --------------------------------------------------------------------------- evaluation


def _predict(
    current: LapSnapshot,
    seen: Sequence[LapSnapshot],
    prior: StrategyPrior,
    horizon: int,
    profile: Optional[DriverParameterProfile],
) -> dict[str, Optional[float]]:
    pred = _phase5_prediction(current, seen, prior, horizon)
    if profile is not None:
        pred = apply_fresh_offset(pred, current, profile, horizon)
    return pred


def _sigma(profile: Optional[DriverParameterProfile], fallback: float) -> float:
    if profile and profile.residual_mad_ms.identifiable and profile.residual_mad_ms.value is not None:
        return max(50.0, 1.4826 * float(profile.residual_mad_ms.value))
    return fallback


def evaluate_ablation(corpus: ExperimentCorpus) -> dict[str, Any]:
    races = _eligible_dev_races(corpus)
    rows: list[dict[str, Any]] = []
    slope_rows: list[dict[str, Any]] = []
    fold_meta: list[dict[str, Any]] = []
    last_profile: Optional[DriverParameterProfile] = None
    stability_profiles: list[DriverParameterProfile] = []

    for i, race in enumerate(races):
        earlier = races[:i]
        if not earlier:
            fold_meta.append(
                {
                    "session_uid": uid_str(race.session_uid),
                    "track": race.track,
                    "n_earlier": 0,
                    "cd_available": False,
                    "reason": "no_earlier_races",
                }
            )
            continue
        prior_a = fit_prior(_prior_snaps(earlier))
        if race.session_uid in prior_a.train_session_uids:
            raise AssertionError("target leaked into Phase 5 prior")
        prior_b = impersonal_prior()
        profile = profile_from_earlier(earlier, race)
        cd_ok = profile is not None and not profile.insufficient_history
        if cd_ok and profile is not None:
            last_profile = profile
            stability_profiles.append(profile)
        adapter = LiveAdapter(copy.deepcopy(profile)) if cd_ok and profile is not None else None
        hist = sorted(race.snapshots_player, key=lambda s: s.lap_number)
        by_lap = {s.lap_number: s for s in hist}
        fold_n = 0
        for current in hist:
            seen = [s for s in hist if s.lap_number <= current.lap_number]
            if adapter is not None:
                adapter.observe(current, seen)
            prior_c = prior_from_profile(profile) if cd_ok and profile is not None else prior_a
            prior_d = adapter.prior() if adapter is not None else prior_c
            for h in HORIZONS:
                target = horizon_target(current, by_lap, h)
                if target is None or target.cum_time_ms is None:
                    continue
                preds = {
                    "A": _predict(current, seen, prior_a, h, None),
                    "B": _predict(current, seen, prior_b, h, None),
                    "C": _predict(current, seen, prior_c, h, profile if cd_ok else None),
                    "D": _predict(current, seen, prior_d, h, adapter.profile if adapter else None),
                }
                if preds["A"].get("cum_time_ms") is None:
                    continue
                if not cd_ok:
                    preds["C"] = dict(preds["A"])
                    preds["D"] = dict(preds["A"])
                sigma_a = APRIORI_RESIDUAL_MAD_MS * 1.4826
                sigma_c = _sigma(profile if cd_ok else None, sigma_a)
                sigma_d = _sigma(adapter.profile if adapter else None, sigma_c)
                row = {
                    "session_uid": uid_str(race.session_uid),
                    "track": race.track,
                    "lap_number": current.lap_number,
                    "stint_id": current.stint_id,
                    "compound": compound_label(current.compound_at_start),
                    "tyre_age": current.tyre_age_at_start,
                    "horizon": h,
                    "cd_available": cd_ok,
                    "true_mean_lap_ms": float(target.cum_time_ms) / float(h),
                    "true_wear": None if target.wear_end_pct is None else float(target.wear_end_pct),
                    "true_fuel": None if target.fuel_end_kg is None else float(target.fuel_end_kg),
                    "true_fuel_burn_kg": None
                    if current.fuel_consumed_kg is None
                    else float(current.fuel_consumed_kg),  # placeholder; overwritten for h=1 below
                    "sigma_A": sigma_a,
                    "sigma_B": sigma_a,
                    "sigma_C": sigma_c,
                    "sigma_D": sigma_d,
                    "fallback_C": not cd_ok,
                    "fallback_D": not cd_ok,
                }
                nxt = by_lap.get(current.lap_number + 1)
                if h == 1 and nxt is not None and nxt.fuel_consumed_kg is not None:
                    row["true_fuel_burn_kg"] = float(nxt.fuel_consumed_kg)
                else:
                    row["true_fuel_burn_kg"] = None
                for app in APPROACHES:
                    p = preds[app]
                    row[f"pred_pace_{app}"] = None if p.get("cum_time_ms") is None else float(p["cum_time_ms"]) / float(h)
                    row[f"pred_wear_{app}"] = None if p.get("wear_end_pct") is None else float(p["wear_end_pct"])
                    row[f"pred_fuel_{app}"] = None if p.get("fuel_end_kg") is None else float(p["fuel_end_kg"])
                    rate = None
                    # fuel burn: predicted next-lap consumption ≈ fuel_rate * 1 (from remaining)
                    if h == 1 and current.fuel_at_end_kg is not None and p.get("fuel_end_kg") is not None:
                        rate = float(current.fuel_at_end_kg) - float(p["fuel_end_kg"])
                    row[f"pred_burn_{app}"] = rate
                rows.append(row)
                fold_n += 1

        # Future-stint slope: OLS of each test stint vs prior at first clean lap.
        by_stint: dict[Any, list[LapSnapshot]] = defaultdict(list)
        for s in hist:
            if s.stint_id is not None:
                by_stint[s.stint_id].append(s)
        committed = 0
        for sid, members in by_stint.items():
            members = sorted(members, key=lambda s: s.lap_number)
            last = members[-1]
            clean = clean_stint_laps(members, last)
            if len(clean) < MIN_STINT_LAPS_FOR_SLOPE:
                continue
            pairs = [
                (float(s.tyre_age_at_start), float(corrected_time_ms(s)))
                for s in clean
                if s.tyre_age_at_start is not None and corrected_time_ms(s) is not None
            ]
            truth = ols_slope([p[0] for p in pairs], [p[1] for p in pairs]) if pairs else None
            if truth is None:
                continue
            first = clean[0]
            soft = softness(first.compound_at_start)
            temp = None if first.track_temperature is None else float(first.track_temperature)
            prior_c = prior_from_profile(profile) if cd_ok and profile is not None else prior_a
            # D: slope after previous stints in this race only. Approximate with
            # a throwaway adapter walked up to the lap before this stint.
            prior_d = prior_c
            if adapter is not None and profile is not None:
                tmp = LiveAdapter(copy.deepcopy(profile))
                pre = [s for s in hist if s.lap_number < first.lap_number]
                for s in pre:
                    seen_s = [x for x in pre if x.lap_number <= s.lap_number]
                    tmp.observe(s, seen_s)
                prior_d = tmp.prior()
            slope_rows.append(
                {
                    "session_uid": uid_str(race.session_uid),
                    "track": race.track,
                    "stint_id": sid,
                    "compound": compound_label(first.compound_at_start),
                    "n_clean": len(clean),
                    "true_slope_ms": truth,
                    "pred_A": prior_a.slope_ms(soft, temp),
                    "pred_B": prior_b.slope_ms(soft, temp),
                    "pred_C": prior_c.slope_ms(soft, temp),
                    "pred_D": prior_d.slope_ms(soft, temp),
                    "cd_available": cd_ok,
                    "stint_index_in_race": committed,
                }
            )
            committed += 1

        fold_meta.append(
            {
                "session_uid": uid_str(race.session_uid),
                "track": race.track,
                "first_seen_at": race.first_seen_at,
                "n_earlier": len(earlier),
                "n_profile_races": 0 if profile is None else profile.n_races,
                "profile_uids": [] if profile is None else profile.session_uids,
                "cd_available": cd_ok,
                "reason": None if cd_ok else "insufficient_profile_history",
                "n_points": fold_n,
                "parameters": None if not cd_ok or profile is None else {
                    "slope_global_ms": profile.slope_global_ms.public(),
                    "wear_global_pct": profile.wear_global_pct.public(),
                    "fuel_kg": profile.fuel_kg.public(),
                    "residual_mad_ms": profile.residual_mad_ms.public(),
                    "fresh_offset_ms": profile.fresh_offset_ms.public(),
                    "intensity_wear_corr": profile.intensity_wear_corr.public(),
                    "identifiable": {
                        k: getattr(profile, k).identifiable
                        for k in (
                            "slope_global_ms",
                            "wear_global_pct",
                            "fuel_kg",
                            "residual_mad_ms",
                            "fresh_offset_ms",
                        )
                    },
                },
            }
        )

    return _assemble(corpus, races, rows, slope_rows, fold_meta, last_profile, stability_profiles)


def _coverage(rows: Sequence[dict[str, Any]], pred_key: str, truth_key: str, sigma_key: str, z: float) -> Optional[float]:
    hits = 0
    n = 0
    for r in rows:
        if r.get(pred_key) is None or r.get(truth_key) is None or not r.get(sigma_key):
            continue
        n += 1
        if abs(float(r[pred_key]) - float(r[truth_key])) <= z * float(r[sigma_key]):
            hits += 1
    return None if n == 0 else hits / n


def _approach_table(rows: Sequence[dict[str, Any]], prefix: str, truth: str) -> dict[str, Any]:
    table: dict[str, Any] = {"n_predictions": len(rows), "n_races": len({r["session_uid"] for r in rows})}
    table["n_stints"] = len({(r["session_uid"], r.get("stint_id")) for r in rows})
    for app in APPROACHES:
        table[app] = group_metrics(rows, prefix + app, truth)
        if app != "A":
            table[app]["vs_A"] = clustered_mae_diff(rows, prefix + app, prefix + "A", truth)
            a = table["A"]["mae"]
            b = table[app]["mae"]
            table[app]["mae_delta_vs_A"] = None if a is None or b is None else b - a
        if prefix == "pred_pace_":
            table[app]["coverage_50"] = _coverage(rows, prefix + app, truth, f"sigma_{app}", 0.674)
            table[app]["coverage_90"] = _coverage(rows, prefix + app, truth, f"sigma_{app}", 1.645)
    return table


def _per_race(rows: Sequence[dict[str, Any]], prefix: str, truth: str) -> list[dict[str, Any]]:
    by: dict[str, list] = defaultdict(list)
    for r in rows:
        by[r["session_uid"]].append(r)
    out = []
    for uid, grp in by.items():
        rec = {"session_uid": uid, "track": grp[0]["track"], "n": len(grp), "cd_available": grp[0]["cd_available"]}
        for app in APPROACHES:
            rec[app] = group_metrics(grp, prefix + app, truth)
            if rec["A"]["mae"] is not None and rec[app]["mae"] is not None:
                rec[f"{app}_minus_A"] = rec[app]["mae"] - rec["A"]["mae"]
        out.append(rec)
    out.sort(key=lambda r: r["track"])
    return out


def _per_compound(rows: Sequence[dict[str, Any]], prefix: str, truth: str) -> dict[str, Any]:
    by: dict[str, list] = defaultdict(list)
    for r in rows:
        by[str(r.get("compound") or "unknown")].append(r)
    out = {}
    for name, grp in sorted(by.items(), key=lambda kv: -len(kv[1])):
        block = {"n": len(grp), "n_races": len({r["session_uid"] for r in grp})}
        for app in APPROACHES:
            block[app] = group_metrics(grp, prefix + app, truth)
        out[name] = block
    return out


def _parameter_stability(profiles: Sequence[DriverParameterProfile]) -> dict[str, Any]:
    if len(profiles) < 2:
        return {"n": len(profiles), "note": "need at least two causal profiles"}
    keys = ("slope_global_ms", "wear_global_pct", "fuel_kg", "residual_mad_ms", "fresh_offset_ms")
    out: dict[str, Any] = {"n_profiles": len(profiles)}
    for key in keys:
        vals = []
        ident = []
        for p in profiles:
            est: ParameterEstimate = getattr(p, key)
            ident.append(bool(est.identifiable))
            if est.value is not None:
                vals.append(float(est.value))
        if not vals:
            out[key] = {"n": 0, "identifiable_rate": float(np.mean(ident)) if ident else 0.0}
            continue
        out[key] = {
            "n": len(vals),
            "mean": float(np.mean(vals)),
            "std": float(np.std(vals, ddof=1)) if len(vals) > 1 else 0.0,
            "min": float(min(vals)),
            "max": float(max(vals)),
            "range": float(max(vals) - min(vals)),
            "identifiable_rate": float(np.mean(ident)),
        }
    out["note"] = (
        "Variation is sliding 5–7 race windows for one driver, plus live D updates are "
        "not included here. Not multi-driver stability. Leave-one-calibration-race-out "
        "is stored under leave_one_calibration_race."
    )
    return out


def recommend(results: dict[str, Any]) -> dict[str, Any]:
    matched = (((results.get("pace") or {}).get("1") or {}).get("abcd_matched")) or {}
    a = (matched.get("A") or {}).get("mae")
    evidence = {}
    winner = None
    for app in ("B", "C", "D"):
        block = matched.get(app) or {}
        mae = block.get("mae")
        vs = block.get("vs_A") or {}
        ci = vs.get("ci95")
        delta = None if a is None or mae is None else mae - a
        ci_better = bool(ci and ci[1] < 0)
        practical = bool(delta is not None and delta <= -PRACTICAL_PACE_MAE_MS)
        evidence[app] = {"mae": mae, "delta_vs_A": delta, "ci95": ci, "practical": practical, "detectable_better": ci_better}
        if practical and ci_better and winner is None:
            winner = app
    b_vs_a = evidence.get("B") or {}
    # If B is much worse, historical Phase 5 priors already personalize.
    historical_in_phase5 = bool(
        b_vs_a.get("delta_vs_A") is not None and b_vs_a["delta_vs_A"] >= PRACTICAL_PACE_MAE_MS
    )
    if winner == "C":
        choice, label = 3, "Adopt historical driver-parameter prior (exploratory)"
    elif winner == "D":
        choice, label = 4, "Adopt historical prior + live stint adaptation (exploratory)"
    elif winner == "B":
        choice, label = 2, "Prefer reduced-history prior (unexpected; inspect)"
    else:
        choice, label = 1, "Keep Phase 5 v2; treat the explicit parameter model as diagnostic"
    return {
        "choice": choice,
        "label": label,
        "evidence": evidence,
        "phase5_already_personalizes_via_priors": historical_in_phase5,
        "independent_confirmation": False,
        "rule": (
            f"Prefer C/D only if matched h=1 MAE drops by ≥{PRACTICAL_PACE_MAE_MS:.0f} ms "
            "and the race-clustered CI excludes zero. Exploratory; not independent confirmation."
        ),
    }


def _assemble(
    corpus: ExperimentCorpus,
    races: Sequence[RaceBundle],
    rows: Sequence[dict[str, Any]],
    slope_rows: Sequence[dict[str, Any]],
    fold_meta: Sequence[dict[str, Any]],
    last_profile: Optional[DriverParameterProfile],
    stability_profiles: Sequence[DriverParameterProfile],
) -> dict[str, Any]:
    pace = {}
    wear = {}
    fuel = {}
    burn = {}
    for h in HORIZONS:
        all_rows = _filter_rows(rows, horizon=h)
        matched = _filter_rows(rows, horizon=h, matched_cd=True)
        pace[str(h)] = {
            "ab_all": _approach_table(all_rows, "pred_pace_", "true_mean_lap_ms"),
            "abcd_matched": _approach_table(matched, "pred_pace_", "true_mean_lap_ms"),
            "per_race_matched": _per_race(matched, "pred_pace_", "true_mean_lap_ms"),
            "per_compound_matched": _per_compound(matched, "pred_pace_", "true_mean_lap_ms"),
        }
        w_all = _filter_rows(rows, horizon=h, wear=True)
        w_m = _filter_rows(rows, horizon=h, matched_cd=True, wear=True)
        wear[str(h)] = {
            "ab_all": _approach_table(w_all, "pred_wear_", "true_wear"),
            "abcd_matched": _approach_table(w_m, "pred_wear_", "true_wear"),
            "per_compound_matched": _per_compound(w_m, "pred_wear_", "true_wear"),
        }
        f_m = [r for r in matched if r.get("true_fuel") is not None and r.get("pred_fuel_A") is not None]
        fuel[str(h)] = {
            "abcd_matched": _approach_table(f_m, "pred_fuel_", "true_fuel"),
        }
        if h == 1:
            b_m = [r for r in matched if r.get("true_fuel_burn_kg") is not None and r.get("pred_burn_A") is not None]
            burn["1"] = {"abcd_matched": _approach_table(b_m, "pred_burn_", "true_fuel_burn_kg")}

    slope_matched = [r for r in slope_rows if r.get("cd_available")]
    slope_table = {
        "n": len(slope_matched),
        "n_races": len({r["session_uid"] for r in slope_matched}),
    }
    for app in APPROACHES:
        slope_table[app] = group_metrics(slope_matched, f"pred_{app}", "true_slope_ms")
        if app != "A":
            slope_table[app]["vs_A"] = clustered_mae_diff(slope_matched, f"pred_{app}", "pred_A", "true_slope_ms")

    n_cd = sum(1 for f in fold_meta if f.get("cd_available"))
    stab = _parameter_stability(stability_profiles)
    if last_profile is not None:
        by_uid = {int(r.session_uid): r for r in races}
        ordered = [by_uid[int(u)] for u in last_profile.session_uids_pg if int(u) in by_uid]
        stab["leave_one_calibration_race"] = leave_one_race_stability(ordered)
    else:
        stab["leave_one_calibration_race"] = {"n_refits": 0, "reason": "no last profile"}
    results = {
        "schema_version": SCHEMA_VERSION,
        "phase5_baseline": PHASE5_VERSION,
        "protocol": "forward_chronological_race_held_out",
        "independent_confirmation": False,
        "phase5_assessment": PHASE5_ASSESSMENT,
        "n_eligible_races": len(races),
        "n_eval_folds": sum(1 for f in fold_meta if (f.get("n_points") or 0) > 0),
        "n_cd_folds": n_cd,
        "n_predictions": len(rows),
        "circuits": sorted({r.track for r in races}),
        "compounds": sorted({c for r in races for c in (r.compounds or [])}),
        "fold_meta": list(fold_meta),
        "pace": pace,
        "wear": wear,
        "fuel": fuel,
        "fuel_burn": burn,
        "stint_slope": slope_table,
        "parameter_stability": stab,
        "last_profile": None if last_profile is None else last_profile.public(),
        "dataset": {
            "n_races": len(races),
            "n_player_laps": sum(len(r.player_laps) for r in races),
            "n_green": sum(r.n_green for r in races),
            "races": [
                {
                    "session_uid": r.uid_key,
                    "track": r.track,
                    "first_seen_at": r.first_seen_at,
                    "n_green": r.n_green,
                    "compounds": r.compounds,
                }
                for r in races
            ],
        },
    }
    results["recommendation"] = recommend(results)
    return results


if __name__ == "__main__":
    raise SystemExit(main())
