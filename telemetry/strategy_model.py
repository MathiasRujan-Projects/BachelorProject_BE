"""
PHASE 5 — Multi-horizon pace / tyre / fuel forecast.

One per-lap model, rolled forward lap by lap. Every horizon comes from the
same model, so a pit plan can later be simulated with it. PHASE 4
(``ml_models``) stays untouched as the comparison baseline.

CLI (from the Backend directory)::

    python -m telemetry.strategy_model --evaluate
    python -m telemetry.strategy_model --train

Per-lap model at lap L, for L+j (j >= 1)
----------------------------------------
lap_time(L+j) = anchor + slope * (age(L+j) - anchor_age)
                + FUEL_EFFECT_MS_PER_KG * fuel_mid(L+j)

anchor       mean fuel-corrected time of the last <= ANCHOR_LAPS clean laps
             of the current stint (<= L), at their mean tyre age
slope        ms lost per lap of tyre age. Prior = Ridge over other races
             (compound softness + track temperature, one row per stint),
             blended with the slope observed in the current stint.
wear(L+h)    wear_end(L) + h * wear_rate. Rate = recency-weighted mean of the
             current stint's usable per-lap wear (half-life
             WEAR_HALF_LIFE_LAPS). The cross-race wear prior is only a
             fallback when the stint has no usable wear lap yet.
fuel(L+h)    fuel_end(L) - h * fuel_rate. Rate = recent green mean.

Versions
--------
phase5_v1  wear rate = prior blended with the whole-stint mean. Chosen a
           priori; its LORO results are kept in models/phase5/v1/.
phase5_v2  wear rule above. Decided AFTER the v1 LORO run (wear prior did
           not transfer across circuits; per-lap wear falls with tyre age),
           so v2 LORO numbers are not a clean test. Races recorded after
           this change are the clean held-out test.

Softness uses the actual compound (C6 = 6, C5 = 5 .. C0 = 0): a C3 is the same tyre
at every circuit, so stints pool across tracks. Inter / wet have no softness
and use the fallback slope.

Fixed assumptions (not fitted)
------------------------------
FUEL_EFFECT_MS_PER_KG  fuel load and tyre age both grow linearly inside a
                       stint; this corpus cannot separate them.
Blend weights, clean-lap margin and wear cliff are set a priori and are not
tuned on LORO results.

Evaluation
----------
Leave-one-race-out. A horizon-h target at lap L exists only if L and
L+1..L+h are all green and in the same stint as L (no pit, no SC, no race
end inside the window). Every model is scored on the same rows.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

import joblib
import numpy as np
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from telemetry.lap_builder import find_backend_dir
from telemetry.ml_models import is_usable_for_degradation, to_jsonable
from telemetry.race_state import (
    LapSnapshot,
    group_by_car,
    is_green_lap,
    is_start_affected,
    recent_fuel_mean_kg,
    snapshots_from_db,
)

logger = logging.getLogger("telemetry.strategy_model")

MODEL_VERSION = "phase5_v2"
HORIZONS: tuple[int, ...] = (1, 3, 10, 15, 20, 30)

FUEL_EFFECT_MS_PER_KG = 30.0
ANCHOR_LAPS = 3
CLEAN_LAP_MARGIN_MS = 2500.0
MIN_STINT_LAPS_FOR_SLOPE = 5
MIN_LIVE_LAPS_FOR_SLOPE = 3
SLOPE_PRIOR_WEIGHT_LAPS = 8.0
WEAR_HALF_LIFE_LAPS = 3.0
MIN_LIVE_WEAR_LAPS = 3
MIN_PRIOR_STINTS = 4
MIN_PRIOR_WEAR_LAPS = 20
WEAR_CLIFF_PCT = 70.0
RIDGE_ALPHA = 1.0

COMPOUND_SOFTNESS: dict[int, float] = {22: 6.0, 16: 5.0, 17: 4.0, 18: 3.0, 19: 2.0, 20: 1.0, 21: 0.0}

SLOPE_FEATURES: tuple[str, ...] = ("softness", "track_temperature")
WEAR_FEATURES: tuple[str, ...] = ("softness", "track_temperature", "tyre_age")

EVAL_MODELS: tuple[str, ...] = ("phase5", "naive_last", "naive_stint_mean")
EVAL_TARGETS: dict[str, str] = {
    "cum_time_ms": "ms",
    "wear_end_pct": "percent",
    "fuel_end_kg": "kg",
}


def softness(code: Optional[int]) -> Optional[float]:
    if code is None:
        return None
    return COMPOUND_SOFTNESS.get(int(code))


def fuel_mid_kg(s: LapSnapshot) -> Optional[float]:
    if s.fuel_at_start_kg is None or s.fuel_at_end_kg is None:
        return None
    return (float(s.fuel_at_start_kg) + float(s.fuel_at_end_kg)) / 2.0


def corrected_time_ms(s: LapSnapshot) -> Optional[float]:
    """Lap time with the fuel load removed (as if the tank were empty)."""
    fm = fuel_mid_kg(s)
    if s.lap_time_ms is None or fm is None:
        return None
    return float(s.lap_time_ms) - FUEL_EFFECT_MS_PER_KG * fm


def _opt(v: Any) -> float:
    return float("nan") if v is None else float(v)


def clean_stint_laps(history: Sequence[LapSnapshot], current: LapSnapshot) -> list[LapSnapshot]:
    """Green laps of ``current``'s stint up to L with a corrected time and a tyre age.

    Mistake / traffic laps slower than the stint median + CLEAN_LAP_MARGIN_MS are dropped, and
    race-start laps under the active race-start rule (race_state.is_start_affected).
    """
    if current.stint_id is None:
        return []
    laps = sorted(
        (
            s
            for s in history
            if s.lap_number <= current.lap_number
            and s.stint_id == current.stint_id
            and is_green_lap(s)
            and not is_start_affected(s, history)
            and s.tyre_age_at_start is not None
            and corrected_time_ms(s) is not None
        ),
        key=lambda s: s.lap_number,
    )
    if not laps:
        return []
    med = float(np.median([corrected_time_ms(s) for s in laps]))
    return [s for s in laps if corrected_time_ms(s) <= med + CLEAN_LAP_MARGIN_MS]  # type: ignore[operator]


def ols_slope(x: Sequence[float], y: Sequence[float]) -> Optional[float]:
    if len(x) < 2:
        return None
    xa = np.asarray(x, dtype=float)
    ya = np.asarray(y, dtype=float)
    xc = xa - xa.mean()
    den = float(np.sum(xc**2))
    if den <= 0.0:
        return None
    return float(np.sum(xc * (ya - ya.mean())) / den)


def _lap_wear_delta(s: LapSnapshot) -> Optional[float]:
    if s.wear_delta_worst is not None:
        return float(s.wear_delta_worst)
    if s.wear_delta_avg is not None:
        return float(s.wear_delta_avg)
    return None


def wear_level_end(s: LapSnapshot) -> Optional[float]:
    """Wear % for cliff/stint planning: worst corner when known, else lap average."""
    if s.wear_worst_end is not None:
        return float(s.wear_worst_end)
    if s.wear_avg_end is not None:
        return float(s.wear_avg_end)
    return None


def _prior_wear_distance_scale(
    total_laps: Optional[int], track_id: Optional[int], *, full_map: Optional[dict[int, int]] = None
) -> float:
    from telemetry.strategy_sim import FULL_RACE_LAPS

    table = full_map or FULL_RACE_LAPS
    if track_id is None or total_laps is None:
        return 1.0
    full = table.get(int(track_id))
    if not full or int(total_laps) <= 0:
        return 1.0
    return max(1.0, float(full) / float(total_laps))


def _stint_wear_deltas(history: Sequence[LapSnapshot], current: LapSnapshot) -> list[float]:
    if current.stint_id is None:
        return []
    seen = [s for s in history if s.lap_number <= current.lap_number]
    out: list[float] = []
    for s in seen:
        if s.stint_id != current.stint_id or not is_usable_for_degradation(s, seen):
            continue
        delta = _lap_wear_delta(s)
        if delta is not None:
            out.append(delta)
    return out


@dataclass
class StintRow:
    session_uid: int
    track: Optional[str]
    softness: float
    track_temperature: Optional[float]
    slope_ms_per_lap: float
    n_laps: int


@dataclass
class WearRow:
    session_uid: int
    softness: float
    track_temperature: Optional[float]
    tyre_age: float
    wear_delta_pct: float


def stint_slope_rows(snapshots: Sequence[LapSnapshot]) -> list[StintRow]:
    rows: list[StintRow] = []
    for key in sorted(group_by_car(snapshots)):
        hist = sorted(group_by_car(snapshots)[key], key=lambda s: s.lap_number)
        last_by_stint: dict[int, LapSnapshot] = {}
        for s in hist:
            if s.stint_id is not None:
                last_by_stint[s.stint_id] = s
        for stint_id in sorted(last_by_stint):
            last = last_by_stint[stint_id]
            clean = clean_stint_laps(hist, last)
            soft = softness(clean[0].compound_at_start) if clean else None
            if len(clean) < MIN_STINT_LAPS_FOR_SLOPE or soft is None:
                continue
            slope = ols_slope(
                [float(s.tyre_age_at_start) for s in clean],  # type: ignore[arg-type]
                [corrected_time_ms(s) for s in clean],  # type: ignore[misc]
            )
            if slope is None:
                continue
            temps = [float(s.track_temperature) for s in clean if s.track_temperature is not None]
            rows.append(
                StintRow(
                    session_uid=last.session_uid,
                    track=last.track,
                    softness=soft,
                    track_temperature=float(np.mean(temps)) if temps else None,
                    slope_ms_per_lap=slope,
                    n_laps=len(clean),
                )
            )
    return rows


def wear_rows(snapshots: Sequence[LapSnapshot]) -> list[WearRow]:
    rows: list[WearRow] = []
    for key in sorted(group_by_car(snapshots)):
        hist = sorted(group_by_car(snapshots)[key], key=lambda s: s.lap_number)
        for s in hist:
            soft = softness(s.compound_at_start)
            if soft is None or s.tyre_age_at_start is None:
                continue
            if not is_usable_for_degradation(s, hist):
                continue
            delta = _lap_wear_delta(s)
            if delta is None:
                continue
            rows.append(
                WearRow(
                    session_uid=s.session_uid,
                    softness=soft,
                    track_temperature=None if s.track_temperature is None else float(s.track_temperature),
                    tyre_age=float(s.tyre_age_at_start),
                    wear_delta_pct=float(delta),
                )
            )
    return rows


def _ridge() -> Pipeline:
    return Pipeline(
        [
            ("imputer", SimpleImputer(strategy="median", keep_empty_features=True)),
            ("scaler", StandardScaler()),
            ("model", Ridge(alpha=RIDGE_ALPHA)),
        ]
    )


@dataclass
class StrategyPrior:
    """What the other races say about degradation, wear and fuel. Live data refines it."""

    slope_model: Optional[Pipeline]
    slope_fallback_ms: float
    wear_model: Optional[Pipeline]
    wear_fallback_pct: float
    fuel_rate_kg: Optional[float]
    train_session_uids: list[int]
    train_tracks: list[str]
    n_stints: int
    n_wear_laps: int
    model_version: str = MODEL_VERSION
    expected_mae: dict[str, dict[str, Optional[float]]] = field(default_factory=dict)

    def slope_ms(self, soft: Optional[float], track_temperature: Optional[float]) -> float:
        if self.slope_model is None or soft is None:
            return self.slope_fallback_ms
        X = np.asarray([[soft, _opt(track_temperature)]], dtype=float)
        return float(self.slope_model.predict(X)[0])

    def wear_rate_pct(
        self, soft: Optional[float], track_temperature: Optional[float], tyre_age: Optional[float]
    ) -> float:
        if self.wear_model is None or soft is None:
            return self.wear_fallback_pct
        X = np.asarray([[soft, _opt(track_temperature), _opt(tyre_age)]], dtype=float)
        return max(0.0, float(self.wear_model.predict(X)[0]))


def fit_prior(snapshots: Sequence[LapSnapshot]) -> StrategyPrior:
    stints = stint_slope_rows(snapshots)
    slope_model: Optional[Pipeline] = None
    if stints:
        weights = np.asarray([r.n_laps for r in stints], dtype=float)
        slopes = np.asarray([r.slope_ms_per_lap for r in stints], dtype=float)
        slope_fallback = float(np.average(slopes, weights=weights))
    else:
        slope_fallback = 0.0
    if len(stints) >= MIN_PRIOR_STINTS:
        X = np.asarray([[r.softness, _opt(r.track_temperature)] for r in stints], dtype=float)
        slope_model = _ridge()
        slope_model.fit(X, slopes, model__sample_weight=weights)

    wrows = wear_rows(snapshots)
    wear_model: Optional[Pipeline] = None
    wear_fallback = float(np.mean([r.wear_delta_pct for r in wrows])) if wrows else 0.0
    if len(wrows) >= MIN_PRIOR_WEAR_LAPS:
        X = np.asarray([[r.softness, _opt(r.track_temperature), r.tyre_age] for r in wrows], dtype=float)
        wear_model = _ridge()
        wear_model.fit(X, np.asarray([r.wear_delta_pct for r in wrows], dtype=float))

    fuel_vals = [
        float(s.fuel_consumed_kg) for s in snapshots if is_green_lap(s) and s.fuel_consumed_kg is not None
    ]
    return StrategyPrior(
        slope_model=slope_model,
        slope_fallback_ms=slope_fallback,
        wear_model=wear_model,
        wear_fallback_pct=wear_fallback,
        fuel_rate_kg=float(np.mean(fuel_vals)) if fuel_vals else None,
        train_session_uids=sorted({s.session_uid for s in snapshots}),
        train_tracks=sorted({s.track for s in snapshots if s.track}),
        n_stints=len(stints),
        n_wear_laps=len(wrows),
    )


def _blend(prior: float, prior_weight: float, observed: Optional[float], observed_weight: float) -> float:
    if observed is None or observed_weight <= 0:
        return prior
    return (prior_weight * prior + observed_weight * observed) / (prior_weight + observed_weight)


def recent_weighted_mean(values: Sequence[float], half_life: float) -> Optional[float]:
    """Oldest first. The newest value has weight 1, one ``half_life`` older has 0.5."""
    if not values:
        return None
    ages = np.arange(len(values), dtype=float)[::-1]
    return float(np.average(np.asarray(values, dtype=float), weights=0.5 ** (ages / half_life)))


@dataclass
class LiveState:
    """Everything the rollout needs at the end of lap L. Built from laps <= L only."""

    session_uid: int
    lap_number: int
    softness: Optional[float]
    track_temperature: Optional[float]
    tyre_age_at_start: float
    anchor_ms: float
    anchor_age: float
    anchor_fuel_mid_kg: float
    slope_ms_per_lap: float
    slope_prior_ms: float
    slope_observed_ms: Optional[float]
    n_slope_laps: int
    wear_end_pct: Optional[float]
    wear_rate_pct: float
    wear_prior_pct: float
    n_wear_laps: int
    fuel_end_kg: Optional[float]
    fuel_rate_kg: Optional[float]


def build_state(
    current: LapSnapshot,
    history: Sequence[LapSnapshot],
    prior: StrategyPrior,
    *,
    total_laps: Optional[int] = None,
    track_id: Optional[int] = None,
    allow_provisional: bool = False,
) -> Optional[LiveState]:
    """None when the current stint has no clean lap yet (e.g. right after a stop).

    With ``allow_provisional``, falls back to packet compound/age and the cross-race
    prior when the stint has not yet produced a clean lap (immediately after a stop).
    """
    seen = sorted((s for s in history if s.lap_number <= current.lap_number), key=lambda s: s.lap_number)
    clean = clean_stint_laps(seen, current)
    if not clean:
        if not allow_provisional:
            return None
        soft = softness(current.compound_at_start)
        temp = None if current.track_temperature is None else float(current.track_temperature)
        age_l = 0.0 if current.tyre_age_at_start is None else float(current.tyre_age_at_start)
        scale = _prior_wear_distance_scale(total_laps, track_id)
        wear_prior = prior.wear_rate_pct(soft, temp, age_l) * scale
        last = seen[-1] if seen else current
        anchor_ms = float(corrected_time_ms(last)) if corrected_time_ms(last) is not None else 90_000.0  # type: ignore[arg-type]
        return LiveState(
            session_uid=current.session_uid,
            lap_number=current.lap_number,
            softness=soft,
            track_temperature=temp,
            tyre_age_at_start=age_l,
            anchor_ms=anchor_ms,
            anchor_age=age_l,
            anchor_fuel_mid_kg=fuel_mid_kg(last) or 50.0,  # type: ignore[arg-type]
            slope_ms_per_lap=prior.slope_ms(soft, temp),
            slope_prior_ms=prior.slope_ms(soft, temp),
            slope_observed_ms=None,
            n_slope_laps=0,
            wear_end_pct=wear_level_end(current),
            wear_rate_pct=wear_prior,
            wear_prior_pct=wear_prior,
            n_wear_laps=0,
            fuel_end_kg=None if current.fuel_at_end_kg is None else float(current.fuel_at_end_kg),
            fuel_rate_kg=prior.fuel_rate_kg,
        )
    anchor_laps = clean[-ANCHOR_LAPS:]
    soft = softness(current.compound_at_start)
    temp = None if current.track_temperature is None else float(current.track_temperature)
    if current.tyre_age_at_start is not None:
        age_l = float(current.tyre_age_at_start)
    else:
        last = clean[-1]
        age_l = float(last.tyre_age_at_start) + (current.lap_number - last.lap_number)  # type: ignore[arg-type]

    slope_prior = prior.slope_ms(soft, temp)
    slope_obs: Optional[float] = None
    if len(clean) >= MIN_LIVE_LAPS_FOR_SLOPE:
        slope_obs = ols_slope(
            [float(s.tyre_age_at_start) for s in clean],  # type: ignore[arg-type]
            [corrected_time_ms(s) for s in clean],  # type: ignore[misc]
        )
    slope = _blend(slope_prior, SLOPE_PRIOR_WEIGHT_LAPS, slope_obs, float(len(clean) - 2))

    wear_obs = _stint_wear_deltas(seen, current)
    scale = _prior_wear_distance_scale(total_laps, track_id)
    wear_prior = prior.wear_rate_pct(soft, temp, age_l) * scale
    wear_live = recent_weighted_mean(wear_obs, WEAR_HALF_LIFE_LAPS)
    n_wear = len(wear_obs)
    if wear_live is None or n_wear < MIN_LIVE_WEAR_LAPS:
        if wear_live is None or n_wear == 0:
            wear_rate = wear_prior
        else:
            wear_rate = _blend(wear_prior, float(MIN_LIVE_WEAR_LAPS), wear_live, float(n_wear))
    else:
        wear_rate = wear_live
    wear_end = wear_level_end(current)
    if wear_end is not None and age_l > 0:
        implied = wear_end / max(1.0, age_l + 1)
        if n_wear < MIN_LIVE_WEAR_LAPS or wear_rate < implied * 0.85:
            wear_rate = max(wear_rate, implied)

    fuel_rate, _n = recent_fuel_mean_kg(seen, current.lap_number)
    if fuel_rate is None:
        fuel_rate = prior.fuel_rate_kg

    return LiveState(
        session_uid=current.session_uid,
        lap_number=current.lap_number,
        softness=soft,
        track_temperature=temp,
        tyre_age_at_start=age_l,
        anchor_ms=float(np.mean([corrected_time_ms(s) for s in anchor_laps])),  # type: ignore[misc]
        anchor_age=float(np.mean([float(s.tyre_age_at_start) for s in anchor_laps])),  # type: ignore[arg-type]
        anchor_fuel_mid_kg=float(np.mean([fuel_mid_kg(s) for s in anchor_laps])),  # type: ignore[misc]
        slope_ms_per_lap=slope,
        slope_prior_ms=slope_prior,
        slope_observed_ms=slope_obs,
        n_slope_laps=len(clean),
        wear_end_pct=wear_level_end(current),
        wear_rate_pct=wear_rate,
        wear_prior_pct=wear_prior,
        n_wear_laps=len(wear_obs),
        fuel_end_kg=None if current.fuel_at_end_kg is None else float(current.fuel_at_end_kg),
        fuel_rate_kg=fuel_rate,
    )


def fuel_mid_ahead(state: LiveState, j: int) -> float:
    if state.fuel_end_kg is None or state.fuel_rate_kg is None:
        return state.anchor_fuel_mid_kg
    return max(0.0, state.fuel_end_kg - (j - 0.5) * state.fuel_rate_kg)


def predicted_lap_ms(state: LiveState, j: int) -> float:
    """Lap time of L+j on the current tyres (no stop)."""
    age = state.tyre_age_at_start + j
    return (
        state.anchor_ms
        + state.slope_ms_per_lap * (age - state.anchor_age)
        + FUEL_EFFECT_MS_PER_KG * fuel_mid_ahead(state, j)
    )


def rollout(state: LiveState, horizon: int, total_laps: Optional[int] = None) -> dict[str, Any]:
    laps = [predicted_lap_ms(state, j) for j in range(1, horizon + 1)]
    wear = None if state.wear_end_pct is None else state.wear_end_pct + horizon * state.wear_rate_pct
    fuel = None
    if state.fuel_end_kg is not None and state.fuel_rate_kg is not None:
        fuel = state.fuel_end_kg - horizon * state.fuel_rate_kg
    flags: list[str] = []
    if total_laps is not None and state.lap_number + horizon > int(total_laps):
        flags.append("past_race_end")
    if wear is not None and wear >= WEAR_CLIFF_PCT:
        flags.append("wear_above_cliff")
    if fuel is not None and fuel < 0.0:
        flags.append("fuel_short")
    return {
        "horizon": horizon,
        "target_lap": state.lap_number + horizon,
        "cum_time_ms": float(sum(laps)),
        "mean_lap_ms": float(np.mean(laps)),
        "last_lap_ms": float(laps[-1]),
        "wear_end_pct": wear,
        "fuel_end_kg": fuel,
        "tyre_age_end": state.tyre_age_at_start + horizon,
        "flags": flags,
    }


def forecast(
    current: LapSnapshot,
    history: Sequence[LapSnapshot],
    prior: StrategyPrior,
    *,
    total_laps: Optional[int] = None,
    horizons: Sequence[int] = HORIZONS,
) -> dict[str, Any]:
    """JSON-ready multi-horizon forecast at the end of lap L. Future rows in ``history`` are ignored."""
    state = build_state(current, history, prior)
    out: dict[str, Any] = {
        "model_version": prior.model_version,
        "session_uid": str(current.session_uid),
        "lap_number": current.lap_number,
        "available": state is not None,
        "train_session_uids": [str(u) for u in prior.train_session_uids],
    }
    if state is None:
        out["reason"] = "no clean lap in the current stint yet"
        return to_jsonable(out)
    out["state"] = asdict(state)
    out["horizons"] = {}
    for h in horizons:
        block = rollout(state, int(h), total_laps)
        block["expected_mae"] = prior.expected_mae.get(str(h))
        out["horizons"][str(h)] = block
    return to_jsonable(out)


# --------------------------------------------------------------------------- evaluation


@dataclass
class HorizonTarget:
    cum_time_ms: float
    wear_end_pct: Optional[float]
    fuel_end_kg: Optional[float]


def horizon_target(current: LapSnapshot, by_lap: dict[int, LapSnapshot], horizon: int) -> Optional[HorizonTarget]:
    if not is_green_lap(current) or current.stint_id is None:
        return None
    window: list[LapSnapshot] = []
    for j in range(1, horizon + 1):
        nxt = by_lap.get(current.lap_number + j)
        if nxt is None or not is_green_lap(nxt) or nxt.stint_id != current.stint_id:
            return None
        window.append(nxt)
    end = window[-1]
    return HorizonTarget(
        cum_time_ms=float(sum(float(s.lap_time_ms) for s in window)),  # type: ignore[arg-type]
        wear_end_pct=None if end.wear_avg_end is None else float(end.wear_avg_end),
        fuel_end_kg=None if end.fuel_at_end_kg is None else float(end.fuel_at_end_kg),
    )


def naive_last(current: LapSnapshot, history: Sequence[LapSnapshot], horizon: int) -> dict[str, Optional[float]]:
    """Lap L repeated h times; wear and fuel extrapolate lap L's own delta."""
    cum = None if current.lap_time_ms is None else horizon * float(current.lap_time_ms)
    wear = None
    if current.wear_avg_end is not None and current.wear_delta_avg is not None:
        wear = float(current.wear_avg_end) + horizon * float(current.wear_delta_avg)
    fuel = None
    if current.fuel_at_end_kg is not None and current.fuel_consumed_kg is not None:
        fuel = float(current.fuel_at_end_kg) - horizon * float(current.fuel_consumed_kg)
    return {"cum_time_ms": cum, "wear_end_pct": wear, "fuel_end_kg": fuel}


def naive_stint_mean(
    current: LapSnapshot, history: Sequence[LapSnapshot], horizon: int
) -> dict[str, Optional[float]]:
    """Mean raw time of the last clean stint laps; mean stint wear; recent fuel mean."""
    seen = [s for s in history if s.lap_number <= current.lap_number]
    clean = clean_stint_laps(seen, current)[-ANCHOR_LAPS:]
    cum = horizon * float(np.mean([float(s.lap_time_ms) for s in clean])) if clean else None  # type: ignore[arg-type]
    wear_obs = _stint_wear_deltas(seen, current)
    wear = None
    if current.wear_avg_end is not None and wear_obs:
        wear = float(current.wear_avg_end) + horizon * float(np.mean(wear_obs))
    fuel_rate, _n = recent_fuel_mean_kg(seen, current.lap_number)
    fuel = None
    if current.fuel_at_end_kg is not None and fuel_rate is not None:
        fuel = float(current.fuel_at_end_kg) - horizon * fuel_rate
    return {"cum_time_ms": cum, "wear_end_pct": wear, "fuel_end_kg": fuel}


def _phase5_prediction(
    current: LapSnapshot, history: Sequence[LapSnapshot], prior: StrategyPrior, horizon: int
) -> dict[str, Optional[float]]:
    state = build_state(current, history, prior)
    if state is None:
        return {k: None for k in EVAL_TARGETS}
    r = rollout(state, horizon)
    return {k: r[k] for k in EVAL_TARGETS}


def _err_stats(errors: Sequence[float]) -> dict[str, Any]:
    e = np.asarray(errors, dtype=float)
    if not e.size:
        return {"n": 0, "mae": None, "rmse": None, "bias": None}
    return {
        "n": int(e.size),
        "mae": float(np.mean(np.abs(e))),
        "rmse": float(np.sqrt(np.mean(e**2))),
        "bias": float(np.mean(e)),
    }


def score_session(
    snapshots: Sequence[LapSnapshot], prior: StrategyPrior, horizons: Sequence[int] = HORIZONS
) -> dict[int, dict[str, dict[str, list[float]]]]:
    """Signed errors (pred - true) per horizon / target / model. Rows kept only if every model predicts."""
    errors: dict[int, dict[str, dict[str, list[float]]]] = {
        h: {t: defaultdict(list) for t in EVAL_TARGETS} for h in horizons
    }
    for key in sorted(group_by_car(snapshots)):
        hist = sorted(group_by_car(snapshots)[key], key=lambda s: s.lap_number)
        by_lap = {s.lap_number: s for s in hist}
        for current in hist:
            seen = [s for s in hist if s.lap_number <= current.lap_number]
            for h in horizons:
                target = horizon_target(current, by_lap, h)
                if target is None:
                    continue
                preds = {
                    "phase5": _phase5_prediction(current, seen, prior, h),
                    "naive_last": naive_last(current, seen, h),
                    "naive_stint_mean": naive_stint_mean(current, seen, h),
                }
                for t in EVAL_TARGETS:
                    truth = getattr(target, t)
                    vals = [preds[m][t] for m in EVAL_MODELS]
                    if truth is None or any(v is None or math.isnan(v) for v in vals):
                        continue
                    for m, v in zip(EVAL_MODELS, vals):
                        errors[h][t][m].append(float(v) - float(truth))  # type: ignore[arg-type]
    return errors


def _summarise(errors: dict[int, dict[str, dict[str, list[float]]]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for h, by_target in errors.items():
        block: dict[str, Any] = {}
        for t, by_model in by_target.items():
            models = {m: _err_stats(by_model.get(m, [])) for m in EVAL_MODELS}
            if t == "cum_time_ms":
                for stats in models.values():
                    stats["mae_per_lap_ms"] = None if stats["mae"] is None else stats["mae"] / h
            p5 = models["phase5"]["mae"]
            nv = models["naive_last"]["mae"]
            block[t] = {
                "unit": EVAL_TARGETS[t],
                "n": models["phase5"]["n"],
                "models": models,
                "phase5_beats_naive_last": None if p5 is None or nv is None else p5 < nv,
            }
        out[str(h)] = block
    return out


def evaluate_loro(snapshots: Sequence[LapSnapshot], horizons: Sequence[int] = HORIZONS) -> dict[str, Any]:
    sessions = sorted({s.session_uid for s in snapshots})
    tracks = {s.session_uid: s.track for s in snapshots}
    pooled: dict[int, dict[str, dict[str, list[float]]]] = {
        h: {t: defaultdict(list) for t in EVAL_TARGETS} for h in horizons
    }
    per_race: list[dict[str, Any]] = []
    for held in sessions:
        train = [s for s in snapshots if s.session_uid != held]
        test = [s for s in snapshots if s.session_uid == held]
        if not train:
            logger.warning("skip LORO fold session=%s (no training races)", held)
            continue
        prior = fit_prior(train)
        if held in prior.train_session_uids:
            raise AssertionError(f"held-out session {held} leaked into training")
        errors = score_session(test, prior, horizons)
        for h in horizons:
            for t in EVAL_TARGETS:
                for m, vals in errors[h][t].items():
                    pooled[h][t][m].extend(vals)
        per_race.append(
            {
                "session_uid": str(held),
                "track": tracks.get(held),
                "prior": {
                    "n_stints": prior.n_stints,
                    "n_wear_laps": prior.n_wear_laps,
                    "slope_fallback_ms": prior.slope_fallback_ms,
                },
                "horizons": _summarise(errors),
            }
        )
    return {
        "protocol": "leave_one_race_out",
        "n_folds": len(per_race),
        "aggregate": _summarise(pooled),
        "per_race": per_race,
    }


def expected_mae_from(evaluation: dict[str, Any]) -> dict[str, dict[str, Optional[float]]]:
    out: dict[str, dict[str, Optional[float]]] = {}
    for h, block in evaluation.get("aggregate", {}).items():
        out[h] = {t: block[t]["models"]["phase5"]["mae"] for t in EVAL_TARGETS if t in block}
    return out


# --------------------------------------------------------------------------- artifacts


def models_dir() -> Path:
    return find_backend_dir() / "models" / "phase5"


PRIOR_FILE = "strategy_prior.joblib"


def config_payload() -> dict[str, Any]:
    return {
        "model_version": MODEL_VERSION,
        "horizons": list(HORIZONS),
        "fixed_assumptions": {
            "fuel_effect_ms_per_kg": FUEL_EFFECT_MS_PER_KG,
            "wear_cliff_pct": WEAR_CLIFF_PCT,
        },
        "live_blend": {
            "anchor_laps": ANCHOR_LAPS,
            "clean_lap_margin_ms": CLEAN_LAP_MARGIN_MS,
            "min_live_laps_for_slope": MIN_LIVE_LAPS_FOR_SLOPE,
            "slope_prior_weight_laps": SLOPE_PRIOR_WEIGHT_LAPS,
            "slope_observed_weight": "n_clean_laps - 2",
            "wear_rate": "recency-weighted mean of the stint's usable wear deltas; prior only if none",
            "wear_half_life_laps": WEAR_HALF_LIFE_LAPS,
        },
        "changes": {
            "phase5_v2": (
                "Wear rate no longer blends the cross-race prior and uses a recency-weighted "
                "stint mean. Decided after the phase5_v1 LORO run (results in models/phase5/v1/); "
                "v2 LORO is therefore not a clean test."
            ),
        },
        "prior": {
            "slope": {"features": list(SLOPE_FEATURES), "row": "one per stint", "weight": "clean laps"},
            "wear": {"features": list(WEAR_FEATURES), "row": "one per usable lap"},
            "ridge_alpha": RIDGE_ALPHA,
            "imputer": "median",
            "min_stints": MIN_PRIOR_STINTS,
            "min_stint_laps": MIN_STINT_LAPS_FOR_SLOPE,
            "min_wear_laps": MIN_PRIOR_WEAR_LAPS,
        },
        "compound_softness": {str(k): v for k, v in COMPOUND_SOFTNESS.items()},
        "eval_models": list(EVAL_MODELS),
        "note": "Constants set before any LORO run, except the phase5_v2 wear rule (see changes).",
    }


def write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(to_jsonable(payload), indent=2), encoding="utf-8")
    return path


def save_prior(prior: StrategyPrior, directory: Optional[Path] = None) -> Path:
    d = directory or models_dir()
    d.mkdir(parents=True, exist_ok=True)
    path = d / PRIOR_FILE
    # Plain dict: a pickled dataclass would record ``__main__`` when run via ``python -m``.
    joblib.dump({f: getattr(prior, f) for f in StrategyPrior.__dataclass_fields__}, path)
    write_json(
        d / "train_manifest.json",
        {
            "model_version": prior.model_version,
            "trained_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "train_session_uids": [str(u) for u in prior.train_session_uids],
            "train_tracks": prior.train_tracks,
            "n_stints": prior.n_stints,
            "n_wear_laps": prior.n_wear_laps,
            "slope_model": prior.slope_model is not None,
            "wear_model": prior.wear_model is not None,
            "slope_fallback_ms": prior.slope_fallback_ms,
            "wear_fallback_pct": prior.wear_fallback_pct,
            "fuel_rate_kg": prior.fuel_rate_kg,
            "expected_mae": prior.expected_mae,
        },
    )
    return path


def load_prior(directory: Optional[Path] = None) -> Optional[StrategyPrior]:
    path = (directory or models_dir()) / PRIOR_FILE
    if not path.exists():
        return None
    raw = joblib.load(path)
    if not isinstance(raw, dict) or raw.get("model_version") != MODEL_VERSION:
        logger.warning("ignoring %s: not a %s prior", path, MODEL_VERSION)
        return None
    return StrategyPrior(**raw)


def _print_summary(evaluation: dict[str, Any]) -> None:
    print(f"LORO folds: {evaluation['n_folds']}")
    print(f"{'h':>3} {'target':<13} {'n':>5} {'phase5':>12} {'naive_last':>12} {'stint_mean':>12}  beats")
    for h, block in evaluation["aggregate"].items():
        for t, row in block.items():
            m = row["models"]

            def fmt(name: str) -> str:
                v = m[name].get("mae_per_lap_ms") if t == "cum_time_ms" else m[name]["mae"]
                return "—" if v is None else f"{v:.3f}"

            beats = row["phase5_beats_naive_last"]
            print(
                f"{h:>3} {t:<13} {row['n']:>5} {fmt('phase5'):>12} {fmt('naive_last'):>12} "
                f"{fmt('naive_stint_mean'):>12}  {'-' if beats is None else beats}"
            )
    print("cum_time_ms is shown as MAE per lap (ms). Wear in percent, fuel in kg.")


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="PHASE 5 multi-horizon forecast.")
    p.add_argument("--evaluate", action="store_true", help="LORO evaluation, writes metrics.json")
    p.add_argument("--train", action="store_true", help="LORO evaluation, then fit on every race and save")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    if not (args.evaluate or args.train):
        args.evaluate = True
    snaps = snapshots_from_db()
    if not snaps:
        logger.error("no snapshots")
        return 1
    d = models_dir()
    write_json(d / "config.json", config_payload())
    evaluation = evaluate_loro(snaps)
    write_json(
        d / "metrics.json",
        {
            "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "model_version": MODEL_VERSION,
            "n_snapshots": len(snaps),
            **evaluation,
        },
    )
    _print_summary(evaluation)
    if args.train:
        prior = fit_prior(snaps)
        prior.expected_mae = expected_mae_from(evaluation)
        path = save_prior(prior, d)
        logger.info("saved %s (%s races)", path, len(prior.train_session_uids))
    return 0


if __name__ == "__main__":
    sys.exit(main())
