"""
PHASE 4 — Predictive ML layer.

Numeric estimates only. Does not emit BOX/STAY_OUT/actions.
Does not write ``lap`` / ``lap_feature``. No new tables.

CLI (from the Backend directory)::

    python -m telemetry.ml_models --all-races
    python -m telemetry.ml_models --write-artifacts
    python -m telemetry.ml_models --output-dir models/phase4/eval_full_corpus_YYYY-MM-DD

``--write-artifacts`` overwrites ``models/phase4/{config,feature_list,metrics}.json``.
``--output-dir`` writes an isolated copy and never touches those files.

Targets (constructed only when L+1 is a comparable racing lap)
--------------------------------------------------------------
next_lap_time_ms     lap_time of L+1, both L and L+1 green
next_wear_delta      tyre_wear_delta_avg of L+1, both usable_for_degradation,
                     same stint, not a wear reset
next_fuel_kg         fuel_consumed_kg of L+1, both L and L+1 green

Features are taken from lap L (and history <= L) only.

Split
-----
Leave-one-race-out is the primary protocol.
Holdout is locked a priori on 2025 calendar order of the seven stored races:
train = Melbourne..Jeddah (races 1–5), val = Miami, test = Montreal.
No row-level random split. No test-session row in training.

Models (no deep learning, no external checkpoints)
--------------------------------------------------
naive_previous, naive_rolling, naive_compound (wear only),
Ridge, RandomForest, HistGradientBoosting.

Decision Engine uses Ridge a priori (small n, residual-friendly).
That choice is not revised after seeing test metrics.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from telemetry.feature_validator import WEAR_RESET_THRESHOLD
from telemetry.lap_builder import find_backend_dir
from telemetry.race_state import (
    LapSnapshot,
    group_by_car,
    is_green_lap,
    is_race_stint,
    is_wear_reset_plausible,
    recent_fuel_mean_kg,
    snapshots_from_db,
)

logger = logging.getLogger("telemetry.ml_models")

MODEL_VERSION = "phase4_v1"
RANDOM_STATE = 0

# A priori calendar of the seven races in this corpus (F1 2025 rounds 1–7).
# Locked before metrics were computed. Not reordered after seeing test MAE.
CALENDAR_TRACK_ORDER: tuple[str, ...] = (
    "Melbourne",
    "Shanghai",
    "Suzuka",
    "Sakhir (Bahrain)",
    "Jeddah",
    "Miami",
    "Montreal",
)
HOLDOUT_VAL_TRACK = "Miami"
HOLDOUT_TEST_TRACK = "Montreal"

COMPOUND_ONEHOT: tuple[tuple[int, str], ...] = (
    (16, "compound_c5"),
    (17, "compound_c4"),
    (18, "compound_c3"),
    (19, "compound_c2"),
    (20, "compound_c1"),
    (21, "compound_c0"),
    (7, "compound_inter"),
    (8, "compound_wet"),
)

NUMERIC_FEATURES: tuple[str, ...] = (
    "lap_time_ms",
    "delta_previous_lap_ms",
    "rolling_mean_3_lap_ms",
    "rolling_median_3_lap_ms",
    "rolling_mean_5_lap_ms",
    "pace_delta_from_stint_baseline_ms",
    "tyre_age_at_start",
    "wear_avg_end",
    "wear_delta_avg",
    "fuel_at_end_kg",
    "fuel_consumed_kg",
    "recent_fuel_mean_kg",
    "end_position",
    "track_temperature",
    "air_temperature",
    "weather",
    "lap_number",
    "lap_in_stint",
)

FEATURE_COLUMNS: tuple[str, ...] = NUMERIC_FEATURES + tuple(name for _, name in COMPOUND_ONEHOT)

FORBIDDEN_FEATURE_TOKENS: tuple[str, ...] = (
    "next_",
    "future",
    "target",
    "l+1",
    "lead_",
    "ahead",
)

FEATURE_DOCS: dict[str, dict[str, str]] = {
    "lap_time_ms": {
        "unit": "ms",
        "origin": "lap.lap_time_ms",
        "transform": "none",
        "time": "<=L",
    },
    "delta_previous_lap_ms": {
        "unit": "ms",
        "origin": "lap_feature.delta_previous_lap_ms",
        "transform": "none (PHASE 2 causal)",
        "time": "<=L",
    },
    "rolling_mean_3_lap_ms": {
        "unit": "ms",
        "origin": "lap_feature.rolling_mean_3_lap_ms",
        "transform": "mean of up to 3 green times ending at L",
        "time": "<=L",
    },
    "rolling_median_3_lap_ms": {
        "unit": "ms",
        "origin": "lap_feature.rolling_median_3_lap_ms",
        "transform": "median of up to 3 green times ending at L",
        "time": "<=L",
    },
    "rolling_mean_5_lap_ms": {
        "unit": "ms",
        "origin": "lap_feature.rolling_mean_5_lap_ms",
        "transform": "mean of up to 5 green times ending at L",
        "time": "<=L",
    },
    "pace_delta_from_stint_baseline_ms": {
        "unit": "ms",
        "origin": "lap_feature.pace_delta_from_stint_baseline_ms",
        "transform": "L minus mean of prior same-stint timed laps",
        "time": "<=L",
    },
    "tyre_age_at_start": {
        "unit": "laps",
        "origin": "lap.tyre_age_at_start",
        "transform": "none",
        "time": "L start",
    },
    "wear_avg_end": {
        "unit": "percent",
        "origin": "lap_feature.tyre_wear_avg_end",
        "transform": "none",
        "time": "L",
    },
    "wear_delta_avg": {
        "unit": "percent",
        "origin": "lap_feature.tyre_wear_delta_avg",
        "transform": "end-start; pit resets are not training targets",
        "time": "L",
    },
    "fuel_at_end_kg": {
        "unit": "kg",
        "origin": "lap_feature.fuel_at_end_kg",
        "transform": "none",
        "time": "L",
    },
    "fuel_consumed_kg": {
        "unit": "kg",
        "origin": "lap_feature.fuel_consumed_kg",
        "transform": "none",
        "time": "L",
    },
    "recent_fuel_mean_kg": {
        "unit": "kg",
        "origin": "DERIVED race_state.recent_fuel_mean_kg",
        "transform": "mean of last <=3 green consumed values among 1..L",
        "time": "<=L",
    },
    "end_position": {
        "unit": "place",
        "origin": "lap_feature.end_position",
        "transform": "none",
        "time": "L",
    },
    "track_temperature": {
        "unit": "C",
        "origin": "lap_feature.track_temperature",
        "transform": "none",
        "time": "L",
    },
    "air_temperature": {
        "unit": "C",
        "origin": "lap_feature.air_temperature",
        "transform": "none",
        "time": "L",
    },
    "weather": {
        "unit": "enum",
        "origin": "lap_feature.weather",
        "transform": "integer code as stored",
        "time": "L",
    },
    "lap_number": {
        "unit": "lap",
        "origin": "lap.lap_number",
        "transform": "none",
        "time": "L",
    },
    "lap_in_stint": {
        "unit": "laps",
        "origin": "lap_feature.lap_in_stint",
        "transform": "none",
        "time": "L",
    },
}

TARGET_SPECS: dict[str, dict[str, str]] = {
    "next_lap_time_ms": {
        "unit": "ms",
        "origin": "lap.lap_time_ms of L+1",
        "valid": "L green AND L+1 green AND L+1.lap_time_ms not NULL",
    },
    "next_wear_delta": {
        "unit": "percent",
        "origin": "lap_feature.tyre_wear_delta_avg of L+1",
        "valid": "L and L+1 usable_for_degradation, same stint_id, wear_delta not NULL",
    },
    "next_fuel_kg": {
        "unit": "kg",
        "origin": "lap_feature.fuel_consumed_kg of L+1",
        "valid": "L green AND L+1 green AND both fuel_consumed_kg not NULL",
    },
}

# Decision Engine uses this estimator. Chosen a priori (linear, small n).
ENGINE_MODEL = "ridge"

LEARNED_MODEL_NAMES: tuple[str, ...] = (
    "ridge",
    "random_forest",
    "hist_gradient_boosting",
)

NAIVE_MODEL_NAMES: tuple[str, ...] = (
    "naive_previous",
    "naive_rolling",
    "naive_compound",
)


def causal_history(history: Sequence[LapSnapshot], lap_number: int) -> list[LapSnapshot]:
    """Laps with lap_number <= L. Future rows in ``history`` are dropped."""
    return [s for s in history if s.lap_number <= lap_number]


def assert_feature_schema() -> None:
    lowered = [c.lower() for c in FEATURE_COLUMNS]
    for col, low in zip(FEATURE_COLUMNS, lowered):
        for tok in FORBIDDEN_FEATURE_TOKENS:
            if tok in low:
                raise AssertionError(f"forbidden token {tok!r} in feature {col!r}")


assert_feature_schema()


def _opt_float(v: Any) -> Optional[float]:
    if v is None:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(x) or math.isinf(x):
        return None
    return x


def to_jsonable(obj: Any) -> Any:
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, (np.floating, np.integer)):
        return to_jsonable(float(obj))
    if isinstance(obj, np.ndarray):
        return [to_jsonable(x) for x in obj.tolist()]
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(x) for x in obj]
    return str(obj)


def is_usable_for_degradation(current: LapSnapshot, history: Sequence[LapSnapshot]) -> bool:
    seen = causal_history(history, current.lap_number)
    members = [s for s in seen if current.stint_id is not None and s.stint_id == current.stint_id]
    return (
        is_green_lap(current)
        and not is_wear_reset_plausible(current)
        and is_race_stint(members)
        and current.wear_delta_avg is not None
        and current.wear_delta_avg >= WEAR_RESET_THRESHOLD
    )


def extract_features(current: LapSnapshot, history: Sequence[LapSnapshot]) -> dict[str, Optional[float]]:
    """Feature vector at L. ``history`` may contain future laps; they are ignored."""
    seen = causal_history(history, current.lap_number)
    fuel_mean, _n = recent_fuel_mean_kg(seen, current.lap_number)
    feats: dict[str, Optional[float]] = {
        "lap_time_ms": _opt_float(current.lap_time_ms),
        "delta_previous_lap_ms": _opt_float(current.delta_previous_lap_ms),
        "rolling_mean_3_lap_ms": _opt_float(current.rolling_mean_3_lap_ms),
        "rolling_median_3_lap_ms": _opt_float(current.rolling_median_3_lap_ms),
        "rolling_mean_5_lap_ms": _opt_float(current.rolling_mean_5_lap_ms),
        "pace_delta_from_stint_baseline_ms": _opt_float(current.pace_delta_from_stint_baseline_ms),
        "tyre_age_at_start": _opt_float(current.tyre_age_at_start),
        "wear_avg_end": _opt_float(current.wear_avg_end),
        "wear_delta_avg": _opt_float(current.wear_delta_avg),
        "fuel_at_end_kg": _opt_float(current.fuel_at_end_kg),
        "fuel_consumed_kg": _opt_float(current.fuel_consumed_kg),
        "recent_fuel_mean_kg": _opt_float(fuel_mean),
        "end_position": _opt_float(current.end_position),
        "track_temperature": _opt_float(current.track_temperature),
        "air_temperature": _opt_float(current.air_temperature),
        "weather": _opt_float(current.weather),
        "lap_number": _opt_float(current.lap_number),
        "lap_in_stint": _opt_float(current.lap_in_stint),
    }
    code = current.compound_at_start
    for raw, name in COMPOUND_ONEHOT:
        feats[name] = 1.0 if code is not None and int(code) == raw else 0.0
    return feats


def feature_vector(feats: dict[str, Optional[float]]) -> np.ndarray:
    row: list[float] = []
    for col in FEATURE_COLUMNS:
        v = feats.get(col)
        row.append(float("nan") if v is None else float(v))
    return np.asarray(row, dtype=float)


@dataclass
class MLSample:
    session_uid: int
    vehicle_idx: int
    lap_number: int
    track: Optional[str]
    compound_at_start: Optional[int]
    features: dict[str, Optional[float]]
    y_next_lap_time_ms: Optional[float] = None
    y_next_wear_delta: Optional[float] = None
    y_next_fuel_kg: Optional[float] = None
    valid_lap_time: bool = False
    valid_wear: bool = False
    valid_fuel: bool = False
    has_next: bool = False


def _next_lap(by_lap: dict[int, LapSnapshot], lap_number: int) -> Optional[LapSnapshot]:
    return by_lap.get(lap_number + 1)


def build_samples(snapshots: Sequence[LapSnapshot]) -> list[MLSample]:
    """One sample per lap that has a following lap. Targets filled only when valid."""
    out: list[MLSample] = []
    grouped = group_by_car(snapshots)
    for key in sorted(grouped):
        hist = sorted(grouped[key], key=lambda s: s.lap_number)
        by_lap = {s.lap_number: s for s in hist}
        for current in hist:
            nxt = _next_lap(by_lap, current.lap_number)
            feats = extract_features(current, hist)
            sample = MLSample(
                session_uid=current.session_uid,
                vehicle_idx=current.vehicle_idx,
                lap_number=current.lap_number,
                track=current.track,
                compound_at_start=current.compound_at_start,
                features=feats,
            )
            if nxt is None:
                out.append(sample)
                continue
            sample.has_next = True
            if is_green_lap(current) and is_green_lap(nxt) and nxt.lap_time_ms is not None:
                sample.valid_lap_time = True
                sample.y_next_lap_time_ms = float(nxt.lap_time_ms)
            if (
                is_usable_for_degradation(current, hist)
                and is_usable_for_degradation(nxt, hist)
                and current.stint_id is not None
                and current.stint_id == nxt.stint_id
                and nxt.wear_delta_avg is not None
            ):
                sample.valid_wear = True
                sample.y_next_wear_delta = float(nxt.wear_delta_avg)
            if (
                is_green_lap(current)
                and is_green_lap(nxt)
                and current.fuel_consumed_kg is not None
                and nxt.fuel_consumed_kg is not None
            ):
                sample.valid_fuel = True
                sample.y_next_fuel_kg = float(nxt.fuel_consumed_kg)
            out.append(sample)
    return out


def target_field(name: str) -> str:
    return {
        "next_lap_time_ms": "y_next_lap_time_ms",
        "next_wear_delta": "y_next_wear_delta",
        "next_fuel_kg": "y_next_fuel_kg",
    }[name]


def valid_field(name: str) -> str:
    return {
        "next_lap_time_ms": "valid_lap_time",
        "next_wear_delta": "valid_wear",
        "next_fuel_kg": "valid_fuel",
    }[name]


def filter_valid(samples: Sequence[MLSample], target: str) -> list[MLSample]:
    flag = valid_field(target)
    return [s for s in samples if getattr(s, flag)]


def matrix_xy(samples: Sequence[MLSample], target: str) -> tuple[np.ndarray, np.ndarray]:
    y_attr = target_field(target)
    X = np.vstack([feature_vector(s.features) for s in samples]) if samples else np.zeros((0, len(FEATURE_COLUMNS)))
    y = np.asarray([getattr(s, y_attr) for s in samples], dtype=float)
    return X, y


def _ridge() -> Pipeline:
    return Pipeline(
        [
            ("imputer", SimpleImputer(strategy="median", keep_empty_features=True)),
            ("scaler", StandardScaler()),
            ("model", Ridge(alpha=1.0)),
        ]
    )


def _forest() -> Pipeline:
    return Pipeline(
        [
            ("imputer", SimpleImputer(strategy="median", keep_empty_features=True)),
            (
                "model",
                RandomForestRegressor(
                    n_estimators=80,
                    max_depth=5,
                    min_samples_leaf=5,
                    random_state=RANDOM_STATE,
                    n_jobs=1,
                ),
            ),
        ]
    )


def _hgb() -> HistGradientBoostingRegressor:
    return HistGradientBoostingRegressor(
        max_depth=3,
        max_iter=80,
        learning_rate=0.1,
        min_samples_leaf=5,
        random_state=RANDOM_STATE,
    )


def mae_rmse(y_true: np.ndarray, y_hat: np.ndarray) -> dict[str, float]:
    """Error summaries. ``bias`` is mean(pred - true); it does not change MAE/RMSE."""
    err = np.asarray(y_hat, dtype=float) - np.asarray(y_true, dtype=float)
    if err.size == 0:
        return {"mae": float("nan"), "rmse": float("nan"), "bias": float("nan"), "n": 0}
    return {
        "mae": float(np.mean(np.abs(err))),
        "rmse": float(np.sqrt(np.mean(err**2))),
        "bias": float(np.mean(err)),
        "n": int(err.size),
    }


def naive_previous(sample: MLSample, target: str) -> Optional[float]:
    if target == "next_lap_time_ms":
        return sample.features.get("lap_time_ms")
    if target == "next_wear_delta":
        return sample.features.get("wear_delta_avg")
    if target == "next_fuel_kg":
        return sample.features.get("fuel_consumed_kg")
    return None


def naive_rolling(sample: MLSample, target: str) -> Optional[float]:
    if target == "next_lap_time_ms":
        roll = sample.features.get("rolling_mean_3_lap_ms")
        return roll if roll is not None else sample.features.get("lap_time_ms")
    if target == "next_wear_delta":
        return sample.features.get("wear_delta_avg")
    if target == "next_fuel_kg":
        rec = sample.features.get("recent_fuel_mean_kg")
        return rec if rec is not None else sample.features.get("fuel_consumed_kg")
    return None


@dataclass
class CompoundBaseline:
    by_compound: dict[int, float] = field(default_factory=dict)
    global_mean: Optional[float] = None

    def predict(self, compound: Optional[int]) -> Optional[float]:
        if compound is not None and int(compound) in self.by_compound:
            return self.by_compound[int(compound)]
        return self.global_mean


def fit_compound_baseline(samples: Sequence[MLSample], target: str) -> CompoundBaseline:
    y_attr = target_field(target)
    buckets: dict[int, list[float]] = defaultdict(list)
    all_y: list[float] = []
    for s in samples:
        y = getattr(s, y_attr)
        if y is None:
            continue
        all_y.append(float(y))
        if s.compound_at_start is not None:
            buckets[int(s.compound_at_start)].append(float(y))
    return CompoundBaseline(
        by_compound={k: float(np.mean(v)) for k, v in buckets.items() if v},
        global_mean=float(np.mean(all_y)) if all_y else None,
    )


@dataclass
class FittedTarget:
    target: str
    models: dict[str, Any]
    compound_baseline: CompoundBaseline
    train_session_uids: list[int]
    train_metrics: dict[str, dict[str, float]]
    n_train: int
    ridge_coef: Optional[dict[str, float]] = None


class _MeanRegressor:
    """Constant predictor used only when HGB binning cannot run.

    Live Decision Engine uses Ridge (``ENGINE_MODEL``), not this fallback.
    """

    def __init__(self, mean: float) -> None:
        self.mean_ = float(mean)

    def predict(self, X: Any) -> np.ndarray:
        arr = np.asarray(X)
        n = int(arr.shape[0]) if arr.ndim >= 2 else 1
        return np.full(n, self.mean_, dtype=float)


def _fit_hist_gradient_boosting(X: np.ndarray, y: np.ndarray) -> Any:
    """Fit HGB; fall back if sklearn/numpy cannot bin a constant column.

    sklearn 1.7+ with NumPy 2 calls ``sliding_window_view(distinct_values, 2)``
    per feature. A one-hot that is all zeros (or any other constant column)
    raises ``ValueError: window shape cannot be larger than input array shape``.
    That shows up on tiny synthetic fixtures, not on the real telemetry HGB
    path. Ridge and RandomForest are fitted separately and are unchanged.
    """
    hgb = _hgb()
    try:
        hgb.fit(X, y)
        return hgb
    except ValueError as exc:
        if "window shape cannot be larger than input array shape" not in str(exc):
            raise
        logger.warning(
            "HistGradientBoostingRegressor skipped (%s). "
            "Ridge/RandomForest unchanged; live engine model remains %s.",
            exc,
            ENGINE_MODEL,
        )
        return _MeanRegressor(float(np.mean(y)) if y.size else 0.0)


def fit_learned(X: np.ndarray, y: np.ndarray) -> dict[str, Any]:
    fitted: dict[str, Any] = {}
    ridge = _ridge()
    ridge.fit(X, y)
    fitted["ridge"] = ridge
    forest = _forest()
    forest.fit(X, y)
    fitted["random_forest"] = forest
    fitted["hist_gradient_boosting"] = _fit_hist_gradient_boosting(X, y)
    return fitted


def fit_target(train: Sequence[MLSample], target: str) -> FittedTarget:
    valid = filter_valid(train, target)
    if len(valid) < 8:
        raise ValueError(f"not enough training rows for {target}: {len(valid)}")
    X, y = matrix_xy(valid, target)
    models = fit_learned(X, y)
    compound = fit_compound_baseline(valid, target)
    train_metrics: dict[str, dict[str, float]] = {}
    for name in NAIVE_MODEL_NAMES:
        yhat = np.asarray([predict_naive(s, target, name, compound) for s in valid], dtype=float)
        train_metrics[name] = mae_rmse(y, yhat)
    for name, est in models.items():
        yhat = predict_estimator(est, X)
        train_metrics[name] = mae_rmse(y, yhat)
    ridge_coef = None
    ridge = models["ridge"]
    coef = ridge.named_steps["model"].coef_
    ridge_coef = {FEATURE_COLUMNS[i]: float(coef[i]) for i in range(len(FEATURE_COLUMNS))}
    uids = sorted({s.session_uid for s in train})
    return FittedTarget(
        target=target,
        models=models,
        compound_baseline=compound,
        train_session_uids=uids,
        train_metrics=train_metrics,
        n_train=len(valid),
        ridge_coef=ridge_coef,
    )


def predict_estimator(est: Any, X: np.ndarray) -> np.ndarray:
    pred = est.predict(X)
    return np.asarray(pred, dtype=float).reshape(-1)


def predict_naive(
    sample: MLSample,
    target: str,
    name: str,
    compound: CompoundBaseline,
) -> float:
    raw: Optional[float]
    if name == "naive_previous":
        raw = naive_previous(sample, target)
    elif name == "naive_rolling":
        raw = naive_rolling(sample, target)
    elif name == "naive_compound":
        raw = compound.predict(sample.compound_at_start)
    else:
        raw = None
    if raw is None or (isinstance(raw, float) and math.isnan(raw)):
        return float("nan")
    return float(raw)


def predict_learned(fitted: FittedTarget, sample: MLSample, model_name: str) -> Optional[float]:
    X = feature_vector(sample.features).reshape(1, -1)
    yhat = predict_estimator(fitted.models[model_name], X)[0]
    if math.isnan(float(yhat)):
        return None
    return float(yhat)


@dataclass
class FittedBundle:
    """All targets trained on the same session set."""

    train_session_uids: list[int]
    by_target: dict[str, FittedTarget]
    model_version: str = MODEL_VERSION
    feature_columns: tuple[str, ...] = FEATURE_COLUMNS
    engine_model: str = ENGINE_MODEL


def fit_bundle(train: Sequence[MLSample]) -> FittedBundle:
    by_target: dict[str, FittedTarget] = {}
    for target in TARGET_SPECS:
        by_target[target] = fit_target(train, target)
    uids = sorted({s.session_uid for s in train})
    return FittedBundle(train_session_uids=uids, by_target=by_target)


def predict_bundle(
    bundle: FittedBundle,
    sample: MLSample,
    model_name: str = ENGINE_MODEL,
) -> dict[str, Any]:
    """JSON-serialisable predictions. ``model_name`` is a learned estimator."""
    out: dict[str, Any] = {
        "model_version": bundle.model_version,
        "model_name": model_name,
        "train_session_uids": [str(u) for u in bundle.train_session_uids],
        "lap_number": sample.lap_number,
        "session_uid": str(sample.session_uid),
    }
    for target, fitted in bundle.by_target.items():
        learned = predict_learned(fitted, sample, model_name)
        out[target] = learned
        out[f"{target}__naive_previous"] = naive_previous(sample, target)
        out[f"{target}__naive_rolling"] = naive_rolling(sample, target)
        out[f"{target}__naive_compound"] = fitted.compound_baseline.predict(sample.compound_at_start)
        tm = fitted.train_metrics.get(model_name, {})
        out[f"{target}__train_mae"] = tm.get("mae")
        out[f"{target}__train_n"] = fitted.n_train
    return to_jsonable(out)


def _enrich_metrics(target: str, stats: dict[str, float]) -> dict[str, float]:
    out = dict(stats)
    if target == "next_lap_time_ms" and stats.get("n"):
        out["mae_s"] = float(stats["mae"]) / 1000.0
        out["rmse_s"] = float(stats["rmse"]) / 1000.0
        out["mae_ms"] = float(stats["mae"])
        out["rmse_ms"] = float(stats["rmse"])
        if stats.get("bias") is not None and not (isinstance(stats["bias"], float) and math.isnan(stats["bias"])):
            out["bias_s"] = float(stats["bias"]) / 1000.0
            out["bias_ms"] = float(stats["bias"])
    return out


def evaluate_split(
    bundle: FittedBundle,
    test: Sequence[MLSample],
    *,
    split_label: str,
    test_track: Optional[str] = None,
) -> dict[str, Any]:
    test_uids = sorted({s.session_uid for s in test})
    train_set = set(bundle.train_session_uids)
    overlap = sorted(train_set & set(test_uids))
    if overlap:
        raise AssertionError(f"train/test session overlap: {overlap}")
    block: dict[str, Any] = {
        "split": split_label,
        "test_session_uids": [str(u) for u in test_uids],
        "train_session_uids": [str(u) for u in bundle.train_session_uids],
        "test_track": test_track,
        "targets": {},
    }
    for target, fitted in bundle.by_target.items():
        valid = filter_valid(test, target)
        X, y = matrix_xy(valid, target)
        models_out: dict[str, Any] = {}
        for name in NAIVE_MODEL_NAMES:
            yhat = np.asarray(
                [predict_naive(s, target, name, fitted.compound_baseline) for s in valid],
                dtype=float,
            )
            models_out[name] = _enrich_metrics(target, mae_rmse(y, yhat))
        for name in LEARNED_MODEL_NAMES:
            yhat = predict_estimator(fitted.models[name], X) if valid else np.asarray([])
            models_out[name] = _enrich_metrics(target, mae_rmse(y, yhat))
        naive_mae = models_out["naive_previous"]["mae"]
        ridge_mae = models_out["ridge"]["mae"]
        beats = {}
        for name, row in models_out.items():
            mae = row.get("mae")
            beats[name] = (
                bool(mae < naive_mae)
                if valid and mae is not None and naive_mae is not None
                and not math.isnan(float(mae))
                and not math.isnan(float(naive_mae))
                else None
            )
        block["targets"][target] = {
            "unit": TARGET_SPECS[target]["unit"],
            "n": len(valid),
            "models": models_out,
            "ridge_beats_naive_previous": (
                ridge_mae < naive_mae if valid else None
            ),
            "beats_naive_previous": beats,
        }
    return block


def session_track_map(samples: Sequence[MLSample]) -> dict[int, str]:
    out: dict[int, str] = {}
    for s in samples:
        if s.session_uid not in out and s.track:
            out[s.session_uid] = s.track
    return out


def holdout_session_groups(samples: Sequence[MLSample]) -> dict[str, list[int]]:
    """A priori 5/1/1 by calendar track names. Raises if a named race is missing."""
    tracks = session_track_map(samples)
    by_track: dict[str, list[int]] = defaultdict(list)
    for uid, track in tracks.items():
        by_track[track].append(uid)
    missing = [t for t in CALENDAR_TRACK_ORDER if t not in by_track]
    if missing:
        raise ValueError(f"holdout calendar tracks missing from dataset: {missing}")
    train: list[int] = []
    for track in CALENDAR_TRACK_ORDER:
        if track in (HOLDOUT_VAL_TRACK, HOLDOUT_TEST_TRACK):
            continue
        train.extend(by_track[track])
    return {
        "train": sorted(train),
        "val": sorted(by_track[HOLDOUT_VAL_TRACK]),
        "test": sorted(by_track[HOLDOUT_TEST_TRACK]),
    }


def run_holdout(samples: Sequence[MLSample]) -> dict[str, Any]:
    groups = holdout_session_groups(samples)
    train = [s for s in samples if s.session_uid in set(groups["train"])]
    val = [s for s in samples if s.session_uid in set(groups["val"])]
    test = [s for s in samples if s.session_uid in set(groups["test"])]
    bundle = fit_bundle(train)
    return {
        "protocol": "holdout_5_1_1_calendar",
        "note": (
            "Train = 2025 rounds 1–5 (Melbourne, Shanghai, Suzuka, Sakhir, Jeddah); "
            "val = Miami; test = Montreal. Chosen a priori from calendar order, "
            "not from test MAE."
        ),
        "groups": {
            "train": [str(u) for u in groups["train"]],
            "val": [str(u) for u in groups["val"]],
            "test": [str(u) for u in groups["test"]],
        },
        "val": evaluate_split(bundle, val, split_label="holdout_val", test_track=HOLDOUT_VAL_TRACK),
        "test": evaluate_split(bundle, test, split_label="holdout_test", test_track=HOLDOUT_TEST_TRACK),
    }


@dataclass
class LoroFold:
    test_session_uid: int
    test_track: Optional[str]
    bundle: FittedBundle
    test_metrics: dict[str, Any]


def run_loro(samples: Sequence[MLSample]) -> dict[str, Any]:
    tracks = session_track_map(samples)
    sessions = sorted({s.session_uid for s in samples})
    folds: list[LoroFold] = []
    pooled: dict[str, dict[str, list[np.ndarray]]] = {
        t: defaultdict(list) for t in TARGET_SPECS
    }
    per_race: list[dict[str, Any]] = []
    for held in sessions:
        train = [s for s in samples if s.session_uid != held]
        test = [s for s in samples if s.session_uid == held]
        if not filter_valid(train, "next_lap_time_ms") or not filter_valid(test, "next_lap_time_ms"):
            logger.warning("skip LORO fold session=%s (empty train or test)", held)
            continue
        bundle = fit_bundle(train)
        metrics = evaluate_split(
            bundle,
            test,
            split_label="loro",
            test_track=tracks.get(held),
        )
        folds.append(
            LoroFold(
                test_session_uid=held,
                test_track=tracks.get(held),
                bundle=bundle,
                test_metrics=metrics,
            )
        )
        per_race.append(metrics)
        for target, fitted in bundle.by_target.items():
            valid = filter_valid(test, target)
            if not valid:
                continue
            X, y = matrix_xy(valid, target)
            pooled[target]["y"].append(y)
            for name in NAIVE_MODEL_NAMES:
                yhat = np.asarray(
                    [predict_naive(s, target, name, fitted.compound_baseline) for s in valid],
                    dtype=float,
                )
                pooled[target][name].append(yhat)
            for name in LEARNED_MODEL_NAMES:
                pooled[target][name].append(predict_estimator(fitted.models[name], X))
    aggregate: dict[str, Any] = {}
    for target, store in pooled.items():
        if not store.get("y"):
            continue
        y = np.concatenate(store["y"])
        models_out: dict[str, Any] = {}
        for name in list(NAIVE_MODEL_NAMES) + list(LEARNED_MODEL_NAMES):
            if not store.get(name):
                continue
            yhat = np.concatenate(store[name])
            models_out[name] = _enrich_metrics(target, mae_rmse(y, yhat))
        naive_mae = models_out.get("naive_previous", {}).get("mae")
        ridge_mae = models_out.get("ridge", {}).get("mae")
        beats = {}
        for name, row in models_out.items():
            mae = row.get("mae")
            beats[name] = (
                bool(mae < naive_mae)
                if mae is not None and naive_mae is not None
                and not math.isnan(float(mae))
                and not math.isnan(float(naive_mae))
                else None
            )
        aggregate[target] = {
            "unit": TARGET_SPECS[target]["unit"],
            "n": int(y.size),
            "models": models_out,
            "ridge_beats_naive_previous": (
                ridge_mae < naive_mae if naive_mae is not None and ridge_mae is not None else None
            ),
            "beats_naive_previous": beats,
        }
    return {
        "protocol": "leave_one_race_out",
        "n_folds": len(folds),
        "folds": folds,
        "per_race": per_race,
        "aggregate": aggregate,
        "win_counts": count_loro_wins(per_race),
    }


def count_loro_wins(per_race: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Per-target fold wins vs naive_previous and naive_rolling. Derived from per_race MAEs."""
    names = list(NAIVE_MODEL_NAMES) + list(LEARNED_MODEL_NAMES)
    out: dict[str, Any] = {}
    for target in TARGET_SPECS:
        vs_prev = {m: 0 for m in names}
        vs_roll = {m: 0 for m in names}
        n_folds = 0
        for fold in per_race:
            block = (fold.get("targets") or {}).get(target)
            if not block or not block.get("n"):
                continue
            models = block.get("models") or {}
            prev = (models.get("naive_previous") or {}).get("mae")
            roll = (models.get("naive_rolling") or {}).get("mae")
            if prev is None or (isinstance(prev, float) and math.isnan(prev)):
                continue
            n_folds += 1
            for name in names:
                mae = (models.get(name) or {}).get("mae")
                if mae is None or (isinstance(mae, float) and math.isnan(mae)):
                    continue
                if mae < prev:
                    vs_prev[name] += 1
                if roll is not None and not (isinstance(roll, float) and math.isnan(roll)) and mae < roll:
                    vs_roll[name] += 1
        out[target] = {
            "n_folds_with_rows": n_folds,
            "beats_naive_previous": vs_prev,
            "beats_naive_rolling": vs_roll,
        }
    return out


def corpus_inventory(snapshots: Sequence[LapSnapshot], samples: Sequence[MLSample]) -> dict[str, Any]:
    """Descriptive counts. Does not change which rows enter LORO."""
    by_uid: dict[int, list[LapSnapshot]] = defaultdict(list)
    for s in snapshots:
        by_uid[s.session_uid].append(s)
    sessions = []
    track_counts: dict[str, int] = defaultdict(int)
    for uid in sorted(by_uid):
        laps = by_uid[uid]
        track = next((s.track for s in laps if s.track), None)
        cars = sorted({s.vehicle_idx for s in laps})
        n_green = sum(1 for s in laps if is_green_lap(s))
        sessions.append(
            {
                "session_uid": str(uid),
                "track": track,
                "n_laps": len(laps),
                "n_green": n_green,
                "n_not_green": len(laps) - n_green,
                "vehicle_idx": cars,
                "max_lap": max(s.lap_number for s in laps),
                "n_stints": len({s.stint_id for s in laps if s.stint_id is not None}),
            }
        )
        track_counts[track or "unknown"] += 1
    n_green = sum(1 for s in snapshots if is_green_lap(s))
    compounds: dict[str, int] = defaultdict(int)
    for s in samples:
        if s.valid_lap_time:
            compounds[str(s.compound_at_start)] += 1
    stints = {
        (s.session_uid, s.vehicle_idx, s.stint_id)
        for s in snapshots
        if s.stint_id is not None
    }
    return {
        "n_snapshots": len(snapshots),
        "n_sessions": len(by_uid),
        "n_green": n_green,
        "n_not_green": len(snapshots) - n_green,
        "exclusion_flags": {
            "untimed": sum(1 for s in snapshots if s.lap_time_ms is None),
            "outlap": sum(1 for s in snapshots if s.is_outlap),
            "inlap": sum(1 for s in snapshots if s.is_inlap),
            "pit_this_lap": sum(1 for s in snapshots if s.pit_this_lap),
            "had_safety_car": sum(1 for s in snapshots if s.had_safety_car),
            "note": "Flags are not mutually exclusive. A lap may match several.",
        },
        "n_stints": len(stints),
        "n_samples": len(samples),
        "n_without_next": sum(1 for s in samples if not s.has_next),
        "sessions": sessions,
        "races_per_track": dict(sorted(track_counts.items())),
        "valid_lap_time_by_compound": dict(sorted(compounds.items())),
    }


def target_coverage(samples: Sequence[MLSample]) -> dict[str, Any]:
    by_track: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    totals = defaultdict(int)
    for s in samples:
        track = s.track or str(s.session_uid)
        if s.has_next:
            by_track[track]["n_with_next"] += 1
            totals["n_with_next"] += 1
        if s.valid_lap_time:
            by_track[track]["next_lap_time_ms"] += 1
            totals["next_lap_time_ms"] += 1
        if s.valid_wear:
            by_track[track]["next_wear_delta"] += 1
            totals["next_wear_delta"] += 1
        if s.valid_fuel:
            by_track[track]["next_fuel_kg"] += 1
            totals["next_fuel_kg"] += 1
    return {"totals": dict(totals), "by_track": {k: dict(v) for k, v in sorted(by_track.items())}}


def models_dir() -> Path:
    return find_backend_dir() / "models" / "phase4"


def write_static_artifacts() -> Path:
    d = models_dir()
    d.mkdir(parents=True, exist_ok=True)
    config = {
        "model_version": MODEL_VERSION,
        "engine_model": ENGINE_MODEL,
        "random_state": RANDOM_STATE,
        "calendar_track_order": list(CALENDAR_TRACK_ORDER),
        "holdout_val_track": HOLDOUT_VAL_TRACK,
        "holdout_test_track": HOLDOUT_TEST_TRACK,
        "learned_models": list(LEARNED_MODEL_NAMES),
        "naive_models": list(NAIVE_MODEL_NAMES),
        "ridge": {"alpha": 1.0, "imputer": "median", "scaler": "standard"},
        "random_forest": {
            "n_estimators": 80,
            "max_depth": 5,
            "min_samples_leaf": 5,
            "random_state": RANDOM_STATE,
        },
        "hist_gradient_boosting": {
            "max_depth": 3,
            "max_iter": 80,
            "learning_rate": 0.1,
            "min_samples_leaf": 5,
            "random_state": RANDOM_STATE,
        },
        "no_external_checkpoints": True,
        "no_deep_learning": True,
    }
    (d / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    features = {
        "model_version": MODEL_VERSION,
        "columns": list(FEATURE_COLUMNS),
        "docs": FEATURE_DOCS,
        "targets": TARGET_SPECS,
        "forbidden_tokens": list(FORBIDDEN_FEATURE_TOKENS),
        "note": "No track_id one-hot: LORO tests unseen circuits; absolute lap time would not transfer.",
    }
    (d / "feature_list.json").write_text(json.dumps(features, indent=2), encoding="utf-8")
    return d


def write_metrics_artifact(payload: dict[str, Any]) -> Path:
    d = write_static_artifacts()
    path = d / "metrics.json"
    path.write_text(json.dumps(to_jsonable(payload), indent=2), encoding="utf-8")
    return path


def write_eval_dir(directory: Path, payload: dict[str, Any], inventory: dict[str, Any]) -> Path:
    """Isolated evaluation output. Does not overwrite models/phase4/metrics.json."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "metrics.json").write_text(
        json.dumps(to_jsonable(payload), indent=2), encoding="utf-8"
    )
    (directory / "dataset.json").write_text(
        json.dumps(to_jsonable(inventory), indent=2), encoding="utf-8"
    )
    (directory / "run_manifest.json").write_text(
        json.dumps(
            to_jsonable(
                {
                    "generated_utc": payload.get("generated_utc"),
                    "model_version": payload.get("model_version"),
                    "engine_model": payload.get("engine_model"),
                    "output_dir": str(directory),
                    "preserved_original_metrics": str(models_dir() / "metrics.json"),
                    "protocol": {
                        "primary": "leave_one_race_out",
                        "holdout": (
                            "a priori 7-track 2025 calendar split "
                            "(train Melbourne..Jeddah, val Miami, test Montreal). "
                            "Sessions on other circuits are excluded from holdout groups."
                        ),
                        "methodology_additions": [
                            "bias = mean(prediction - truth) on the same rows as MAE/RMSE",
                            "win_counts = number of LORO folds where a model's MAE is strictly below the named baseline",
                        ],
                        "unchanged": [
                            "feature schema",
                            "target construction",
                            "green-lap / wear-reset filters",
                            "Ridge alpha=1, RF, HGB hyperparameters",
                            "naive_previous / naive_rolling / naive_compound",
                            "no row-level random split",
                        ],
                    },
                    "n_snapshots": payload.get("n_snapshots"),
                    "n_samples": payload.get("n_samples"),
                    "loro_n_folds": (payload.get("loro") or {}).get("n_folds"),
                }
            ),
            indent=2,
        ),
        encoding="utf-8",
    )
    return directory


def evaluate_corpus(snapshots: Sequence[LapSnapshot]) -> dict[str, Any]:
    samples = build_samples(snapshots)
    coverage = target_coverage(samples)
    inventory = corpus_inventory(snapshots, samples)
    loro = run_loro(samples)
    holdout = run_holdout(samples)
    payload = {
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "model_version": MODEL_VERSION,
        "engine_model": ENGINE_MODEL,
        "n_snapshots": len(snapshots),
        "n_samples": len(samples),
        "coverage": coverage,
        "dataset": inventory,
        "holdout": holdout,
        "loro": {
            "protocol": loro["protocol"],
            "n_folds": loro["n_folds"],
            "aggregate": loro["aggregate"],
            "per_race": loro["per_race"],
            "win_counts": loro["win_counts"],
        },
        "notes": [
            "Leave-one-race-out is the primary protocol and uses every session that yields a non-empty train and test next_lap_time_ms fold.",
            "Holdout remains the a priori seven-track calendar split; extra races are not in holdout train/val/test.",
            "bias is mean(pred - true) and does not affect model fitting or MAE/RMSE.",
        ],
    }
    return {
        "payload": payload,
        "loro": loro,
        "samples": samples,
        "holdout": holdout,
        "inventory": inventory,
    }


def _print_loro_summary(payload: dict[str, Any]) -> None:
    loro = payload.get("loro") or {}
    print(f"LORO folds: {loro.get('n_folds')}")
    print(
        f"{'target':<18} {'n':>5} {'ridge':>10} {'naive_prev':>12} {'naive_roll':>12} "
        f"{'RF':>10} {'HGB':>10}  ridge_beats"
    )
    for target, block in (loro.get("aggregate") or {}).items():
        models = block.get("models") or {}

        def fmt(name: str) -> str:
            row = models.get(name) or {}
            v = row.get("mae")
            return "—" if v is None else f"{v:.3f}"

        print(
            f"{target:<18} {block.get('n'):>5} {fmt('ridge'):>10} {fmt('naive_previous'):>12} "
            f"{fmt('naive_rolling'):>12} {fmt('random_forest'):>10} {fmt('hist_gradient_boosting'):>10}  "
            f"{block.get('ridge_beats_naive_previous')}"
        )
    wins = loro.get("win_counts") or {}
    print("Fold wins vs naive_previous:")
    for target, row in wins.items():
        print(f"  {target}: n_folds={row.get('n_folds_with_rows')} {row.get('beats_naive_previous')}")


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="PHASE 4 ML layer (read-only).")
    p.add_argument("--all-races", action="store_true", default=True)
    p.add_argument(
        "--write-artifacts",
        action="store_true",
        help="Overwrite models/phase4/{config,feature_list,metrics}.json (legacy).",
    )
    p.add_argument(
        "--output-dir",
        type=Path,
        help="Write isolated metrics/dataset/run_manifest here. Does not touch models/phase4/metrics.json.",
    )
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    snaps = snapshots_from_db()
    if not snaps:
        logger.error("no snapshots")
        return 1
    result = evaluate_corpus(snaps)
    payload = result["payload"]
    if args.output_dir is None and not args.write_artifacts:
        print(json.dumps(to_jsonable(payload), indent=2))
    else:
        _print_loro_summary(payload)
    if args.output_dir is not None:
        path = write_eval_dir(args.output_dir, payload, result["inventory"])
        logger.info("wrote isolated evaluation to %s", path)
    if args.write_artifacts:
        path = write_metrics_artifact(payload)
        logger.info("wrote %s", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
