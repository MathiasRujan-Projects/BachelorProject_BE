"""
PHASE 7.2 — Personalized ML forecasting (offline experiment).

Causal residual corrections on top of unmodified Phase 5 v2. Does not change
live forecasts, BOX/STAY_OUT, Driver DNA v1 JSON, ns1 freeze, or active.json.

Approaches
----------
A  Phase 5 v2 (``strategy_model._phase5_prediction``), chronological priors.
B  A + Ridge correction from current-stint driving inputs.
C  A + Ridge correction from a historical Driver DNA rebuilt from earlier
   races only (never the stored seven-race JSON).
D  A + Ridge correction from B and C features together.

A target session never contributes to its own prior, scaler, or profile.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

import joblib
import numpy as np
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from telemetry.driver_dna import (
    DIMENSIONS,
    MAX_RACES as DNA_MAX_RACES,
    MIN_RACES as DNA_MIN_RACES,
    build_profile,
    extract_session_features,
    intensity,
    list_race_session_uids,
    load_session_laps,
    parse_uid,
    session_inventory_row,
    uid_str,
)
from telemetry.feature_validator import COMPOUND_NAMES
from telemetry.lap_builder import connect, find_backend_dir
from telemetry.ml_models import to_jsonable
from telemetry.parser import session_uid_to_pg
from telemetry.race_state import LapSnapshot, is_green_lap, snapshots_from_db
from telemetry.strategy_benchmark import production_fingerprint, sha256_file
from telemetry.strategy_model import (
    MODEL_VERSION as PHASE5_VERSION,
    _phase5_prediction,
    fit_prior,
    horizon_target,
    naive_last,
)
from telemetry.synthetic_race import is_synthetic_session_uid

logger = logging.getLogger("telemetry.personalized_ml")

SCHEMA_VERSION = "personalized_ml_v1"
PHASE5_BASELINE = PHASE5_VERSION
MIN_PROFILE_RACES = DNA_MIN_RACES  # 5; do not relax
MAX_PROFILE_RACES = DNA_MAX_RACES  # 7
MIN_TRAIN_ROWS = 25
RIDGE_ALPHA = 10.0
PACE_CLIP_MS = 800.0
WEAR_CLIP_PCT = 1.5
BEHAVIOR_WINDOW = 3
HORIZONS: tuple[int, ...] = (1, 3, 5)
APPROACHES: tuple[str, ...] = ("A", "B", "C", "D")
IDENT_STD = 1e-6
PRACTICAL_PACE_MAE_MS = 50.0
BOX_THRESHOLD_MS = 1311.10202390817  # locked phase5_v2 ns1-dev calibration; scale only
ANOMALY_ABS_MS = 2500.0
NS1_VALIDATION_NAME = "ns1_validation_2026-11-10"

BEHAVIOR_FEATURES: tuple[str, ...] = (
    "throttle_full_pct",
    "brake_heavy_pct",
    "coast_pct",
    "steer_rms",
    "intensity",
    "pace_cv",
    "wear_delta_pct",
    "missing_behavior",
)
PROFILE_FEATURES: tuple[str, ...] = tuple(f"dna_{k}" for k in DIMENSIONS)
FEATURES_B = BEHAVIOR_FEATURES
FEATURES_C = PROFILE_FEATURES
FEATURES_D = BEHAVIOR_FEATURES + PROFILE_FEATURES

PROTECTED_PATHS: tuple[str, ...] = (
    "models/phase6/pit_window/active.json",
    "models/phase6/next_stint/active.json",
    "models/phase6/next_stint/ns1/model.json",
    "models/phase6/next_stint/ns1/evaluation.json",
    f"models/phase6/{NS1_VALIDATION_NAME}/candidate_manifest.json",
    f"models/phase6/{NS1_VALIDATION_NAME}/acceptance_criteria.json",
    f"models/phase6/{NS1_VALIDATION_NAME}/evaluation.json",
    "models/phase7/driver_dna_v1/driver_profile.json",
    "models/phase7/driver_dna_v1/selected_races.json",
    "telemetry/strategy_model.py",
    "telemetry/strategy_sim.py",
    "telemetry/decision_engine.py",
    "telemetry/next_stint.py",
    "telemetry/pit_window.py",
)


# --------------------------------------------------------------------------- paths / corpus


def backend_dir() -> Path:
    return find_backend_dir()


def artifact_dir(root: Optional[Path] = None) -> Path:
    return (root or backend_dir()) / "models" / "phase7" / "personalized_ml_v1"


def ns1_manifest_path(root: Optional[Path] = None) -> Path:
    return (root or backend_dir()) / "models" / "phase6" / NS1_VALIDATION_NAME / "candidate_manifest.json"


def locked_development_uids(root: Optional[Path] = None) -> set[int]:
    raw = json.loads(ns1_manifest_path(root).read_text(encoding="utf-8"))
    uids = (raw.get("cutoff") or {}).get("development_session_uids") or []
    return {parse_uid(u) for u in uids}


def protected_fingerprint(root: Optional[Path] = None) -> dict[str, Optional[str]]:
    base = root or backend_dir()
    out: dict[str, Optional[str]] = {}
    for rel in PROTECTED_PATHS:
        out[rel] = sha256_file(base / rel)
    out.update({f"production::{k}": v for k, v in production_fingerprint(base).items()})
    return out


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compound_label(code: Optional[int]) -> str:
    if code is None:
        return "unknown"
    return COMPOUND_NAMES.get(int(code), f"code_{int(code)}")


@dataclass
class RaceBundle:
    session_uid: int
    track: str
    first_seen_at: Optional[str]
    player_vehicle_idx: int
    eligible: bool
    synthetic: bool
    in_development: bool
    eligibility_reasons: list[str]
    snapshots_all: list[LapSnapshot]
    snapshots_player: list[LapSnapshot]
    player_laps: list[dict[str, Any]]
    n_green: int = 0
    compounds: list[str] = field(default_factory=list)

    @property
    def uid_key(self) -> str:
        return uid_str(self.session_uid)


@dataclass
class ExperimentCorpus:
    races: list[RaceBundle]
    development_uids: list[int]
    excluded: list[dict[str, Any]] = field(default_factory=list)
    n_snapshots_loaded: int = 0


@dataclass
class ResidualCorrector:
    approach: str
    target: str
    horizon: int
    feature_names: tuple[str, ...]
    used_features: tuple[str, ...]
    pipeline: Any
    n_train: int
    clip: float
    identifiability: dict[str, Any]
    intercept: float
    coefficients: dict[str, float]
    scaler_mean: list[Optional[float]]
    scaler_scale: list[Optional[float]]
    fallback: bool = False
    fallback_reason: Optional[str] = None

    def predict(self, X: np.ndarray) -> np.ndarray:
        if self.fallback or self.pipeline is None:
            return np.zeros(X.shape[0], dtype=float)
        raw = np.asarray(self.pipeline.predict(X), dtype=float)
        return np.clip(raw, -self.clip, self.clip)


@dataclass
class EvalPoint:
    session_uid: int
    track: str
    lap_number: int
    stint_id: Optional[int]
    compound: Optional[int]
    tyre_age: Optional[int]
    horizon: int
    true_mean_lap_ms: float
    phase5_mean_lap_ms: float
    true_wear: Optional[float]
    phase5_wear: Optional[float]
    naive_wear: Optional[float]
    behavior: dict[str, Optional[float]]
    profile: dict[str, Optional[float]] = field(default_factory=dict)
    n_profile_races: int = 0
    profile_uids: tuple[int, ...] = ()


# --------------------------------------------------------------------------- chronology / leakage


def chronological_races(races: Sequence[RaceBundle]) -> list[RaceBundle]:
    def key(r: RaceBundle) -> tuple[str, int]:
        ts = r.first_seen_at or "9999-12-31T23:59:59+00:00"
        return (ts, int(r.session_uid))

    ordered = sorted(races, key=key)
    for i in range(1, len(ordered)):
        a, b = key(ordered[i - 1]), key(ordered[i])
        if a > b:
            raise AssertionError("chronological_races produced a non-monotonic order")
    return ordered


def assert_earlier_only(target: RaceBundle, sources: Sequence[RaceBundle]) -> None:
    tkey = (target.first_seen_at or "9999-12-31T23:59:59+00:00", int(target.session_uid))
    for src in sources:
        if src.session_uid == target.session_uid:
            raise AssertionError(f"target session {target.session_uid} leaked into history")
        skey = (src.first_seen_at or "9999-12-31T23:59:59+00:00", int(src.session_uid))
        if skey >= tkey:
            raise AssertionError(
                f"future or contemporaneous session {src.session_uid} used as history for {target.session_uid}"
            )


def select_profile_history(earlier: Sequence[RaceBundle]) -> Optional[list[RaceBundle]]:
    """Most recent 5–7 eligible earlier races. None if fewer than five exist."""
    elig = [r for r in earlier if r.eligible and not r.synthetic and r.in_development]
    if len(elig) < MIN_PROFILE_RACES:
        return None
    return list(elig[-MAX_PROFILE_RACES:])


def reconstruct_profile(earlier: Sequence[RaceBundle], target: RaceBundle) -> Optional[dict[str, Any]]:
    selected = select_profile_history(earlier)
    if selected is None:
        return None
    assert_earlier_only(target, selected)
    feats = [extract_session_features(r.session_uid, r.player_laps) for r in selected]
    for feat, race in zip(feats, selected):
        if parse_uid(feat["session_uid"]) == target.session_uid:
            raise AssertionError("profile feature row belongs to the target session")
    profile_id = f"causal_{len(selected)}_{uid_str(selected[-1].session_uid)}"
    return build_profile(feats, driver_display_name="Player", profile_id=profile_id)


def profile_feature_vector(profile: Optional[dict[str, Any]]) -> dict[str, Optional[float]]:
    out: dict[str, Optional[float]] = {k: None for k in PROFILE_FEATURES}
    if not profile:
        return out
    dims = profile.get("dimensions") or {}
    for key in DIMENSIONS:
        score = (dims.get(key) or {}).get("presentation_score")
        out[f"dna_{key}"] = None if score is None else float(score)
    return out


def _finite_mean(vals: Sequence[Any]) -> Optional[float]:
    xs = [float(v) for v in vals if v is not None and math.isfinite(float(v))]
    if not xs:
        return None
    return float(sum(xs) / len(xs))


def _cv(vals: Sequence[Any]) -> Optional[float]:
    xs = [float(v) for v in vals if v is not None and math.isfinite(float(v))]
    if len(xs) < 2:
        return None
    mu = float(sum(xs) / len(xs))
    if abs(mu) < 1e-9:
        return None
    sd = statistics.pstdev(xs)
    return float(sd / mu)


def recent_stint_laps(current: LapSnapshot, seen: Sequence[LapSnapshot], n: int = BEHAVIOR_WINDOW) -> list[LapSnapshot]:
    same = [
        s
        for s in seen
        if s.stint_id == current.stint_id
        and s.lap_number <= current.lap_number
        and is_green_lap(s)
    ]
    same.sort(key=lambda s: s.lap_number)
    return same[-n:]


def behavior_feature_vector(
    current: LapSnapshot,
    seen: Sequence[LapSnapshot],
    behavior_map: dict[int, dict[str, Any]],
) -> dict[str, Optional[float]]:
    """Driving inputs from completed laps through L only."""
    window = recent_stint_laps(current, seen, BEHAVIOR_WINDOW)
    rows = []
    for snap in window:
        if snap.lap_number > current.lap_number:
            raise AssertionError("behavior window included a future lap")
        row = behavior_map.get(int(snap.lap_number))
        if row is not None:
            rows.append(row)
    missing = 1.0 if not rows else 0.0
    pace_times = [s.lap_time_ms for s in window]
    return {
        "throttle_full_pct": _finite_mean([r.get("pct_full_throttle") for r in rows]),
        "brake_heavy_pct": _finite_mean([r.get("pct_heavy_brake") for r in rows]),
        "coast_pct": _finite_mean([r.get("pct_coasting") for r in rows]),
        "steer_rms": _finite_mean([r.get("steering_smoothness_rms") for r in rows]),
        "intensity": _finite_mean([intensity(r) for r in rows]),
        "pace_cv": _cv(pace_times),
        "wear_delta_pct": _finite_mean(
            [r.get("tyre_wear_delta_avg") for r in rows]
            + [s.wear_delta_avg for s in window]
        ),
        "missing_behavior": missing,
    }


def vectorize(rows: Sequence[dict[str, Optional[float]]], names: Sequence[str]) -> np.ndarray:
    X = np.empty((len(rows), len(names)), dtype=float)
    for i, row in enumerate(rows):
        for j, name in enumerate(names):
            v = row.get(name)
            X[i, j] = float("nan") if v is None or (isinstance(v, float) and not math.isfinite(v)) else float(v)
    return X


def feature_identifiability(X: np.ndarray, names: Sequence[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for j, name in enumerate(names):
        col = X[:, j]
        finite = col[np.isfinite(col)]
        if finite.size == 0:
            out[name] = {"std": None, "nunique": 0, "identifiable": False, "reason": "all_missing"}
            continue
        std = float(np.std(finite))
        nunique = int(len(np.unique(np.round(finite, 6))))
        identifiable = std >= IDENT_STD and nunique >= 2
        out[name] = {
            "std": std,
            "nunique": nunique,
            "min": float(np.min(finite)),
            "max": float(np.max(finite)),
            "identifiable": identifiable,
            "reason": None if identifiable else "near_constant",
        }
    return out


def usable_feature_names(ident: dict[str, Any], names: Sequence[str]) -> tuple[str, ...]:
    return tuple(n for n in names if ident.get(n, {}).get("identifiable"))


# --------------------------------------------------------------------------- Phase 5 points


def collect_race_points(
    race: RaceBundle,
    prior: Any,
    horizons: Sequence[int] = HORIZONS,
) -> list[EvalPoint]:
    hist = sorted(race.snapshots_player, key=lambda s: s.lap_number)
    by_lap = {s.lap_number: s for s in hist}
    behavior_map = {int(r["lap_number"]): r for r in race.player_laps if r.get("lap_number") is not None}
    if prior is None or any(u == race.session_uid for u in getattr(prior, "train_session_uids", [])):
        raise AssertionError("Phase 5 prior missing or contains the target session")
    points: list[EvalPoint] = []
    for current in hist:
        seen = [s for s in hist if s.lap_number <= current.lap_number]
        for h in horizons:
            target = horizon_target(current, by_lap, int(h))
            if target is None or target.cum_time_ms is None:
                continue
            p5 = _phase5_prediction(current, seen, prior, int(h))
            if p5.get("cum_time_ms") is None:
                continue
            nv = naive_last(current, seen, int(h))
            behavior = behavior_feature_vector(current, seen, behavior_map)
            points.append(
                EvalPoint(
                    session_uid=int(race.session_uid),
                    track=race.track,
                    lap_number=int(current.lap_number),
                    stint_id=current.stint_id,
                    compound=current.compound_at_start,
                    tyre_age=current.tyre_age_at_start,
                    horizon=int(h),
                    true_mean_lap_ms=float(target.cum_time_ms) / float(h),
                    phase5_mean_lap_ms=float(p5["cum_time_ms"]) / float(h),
                    true_wear=None if target.wear_end_pct is None else float(target.wear_end_pct),
                    phase5_wear=None if p5.get("wear_end_pct") is None else float(p5["wear_end_pct"]),
                    naive_wear=None if nv.get("wear_end_pct") is None else float(nv["wear_end_pct"]),
                    behavior=behavior,
                )
            )
    return points


def attach_profile(points: Sequence[EvalPoint], profile: Optional[dict[str, Any]]) -> list[EvalPoint]:
    vec = profile_feature_vector(profile)
    uids: tuple[int, ...] = ()
    n = 0
    if profile:
        raw = profile.get("session_uids") or []
        uids = tuple(parse_uid(u) for u in raw)
        n = int(profile.get("n_races") or len(uids))
    out = []
    for p in points:
        out.append(
            EvalPoint(
                session_uid=p.session_uid,
                track=p.track,
                lap_number=p.lap_number,
                stint_id=p.stint_id,
                compound=p.compound,
                tyre_age=p.tyre_age,
                horizon=p.horizon,
                true_mean_lap_ms=p.true_mean_lap_ms,
                phase5_mean_lap_ms=p.phase5_mean_lap_ms,
                true_wear=p.true_wear,
                phase5_wear=p.phase5_wear,
                naive_wear=p.naive_wear,
                behavior=p.behavior,
                profile=vec,
                n_profile_races=n,
                profile_uids=uids,
            )
        )
    return out


# --------------------------------------------------------------------------- residual Ridge


def _pipeline() -> Pipeline:
    return Pipeline(
        [
            ("imputer", SimpleImputer(strategy="median", keep_empty_features=True)),
            ("scaler", StandardScaler()),
            ("model", Ridge(alpha=RIDGE_ALPHA)),
        ]
    )


def fit_corrector(
    points: Sequence[EvalPoint],
    *,
    approach: str,
    target: str,
    horizon: int,
    feature_names: Sequence[str],
) -> ResidualCorrector:
    clip = PACE_CLIP_MS if target == "pace" else WEAR_CLIP_PCT
    feat_dicts = []
    y: list[float] = []
    for p in points:
        if p.horizon != horizon:
            continue
        if target == "pace":
            y.append(p.true_mean_lap_ms - p.phase5_mean_lap_ms)
            feat_dicts.append({**p.behavior, **p.profile})
        else:
            if p.true_wear is None or p.phase5_wear is None:
                continue
            y.append(p.true_wear - p.phase5_wear)
            feat_dicts.append({**p.behavior, **p.profile})
    names = tuple(feature_names)
    if len(y) < MIN_TRAIN_ROWS:
        return ResidualCorrector(
            approach=approach,
            target=target,
            horizon=horizon,
            feature_names=names,
            used_features=(),
            pipeline=None,
            n_train=len(y),
            clip=clip,
            identifiability={},
            intercept=0.0,
            coefficients={},
            scaler_mean=[],
            scaler_scale=[],
            fallback=True,
            fallback_reason="insufficient_train_rows",
        )
    X_all = vectorize(feat_dicts, names)
    ident = feature_identifiability(X_all, names)
    used = usable_feature_names(ident, names)
    if not used:
        # Intercept-only residual bias correction. Not a learned DNA effect.
        y_arr = np.asarray(y, dtype=float)
        intercept = float(np.mean(y_arr))
        intercept = float(np.clip(intercept, -clip, clip))

        class _Bias:
            def predict(self, X: np.ndarray) -> np.ndarray:
                return np.full(X.shape[0], intercept, dtype=float)

        return ResidualCorrector(
            approach=approach,
            target=target,
            horizon=horizon,
            feature_names=names,
            used_features=(),
            pipeline=_Bias(),
            n_train=len(y),
            clip=clip,
            identifiability=ident,
            intercept=intercept,
            coefficients={},
            scaler_mean=[],
            scaler_scale=[],
            fallback=False,
            fallback_reason="features_not_identifiable_intercept_only",
        )
    X = vectorize(feat_dicts, used)
    y_arr = np.asarray(y, dtype=float)
    pipe = _pipeline()
    pipe.fit(X, y_arr)
    model: Ridge = pipe.named_steps["model"]
    scaler: StandardScaler = pipe.named_steps["scaler"]
    coefs = {name: float(c) for name, c in zip(used, model.coef_)}
    return ResidualCorrector(
        approach=approach,
        target=target,
        horizon=horizon,
        feature_names=names,
        used_features=used,
        pipeline=pipe,
        n_train=len(y),
        clip=clip,
        identifiability=ident,
        intercept=float(model.intercept_),
        coefficients=coefs,
        scaler_mean=[None if math.isnan(v) else float(v) for v in scaler.mean_],
        scaler_scale=[None if math.isnan(v) else float(v) for v in scaler.scale_],
        fallback=False,
        fallback_reason=None,
    )


def apply_corrector(corrector: Optional[ResidualCorrector], feat: dict[str, Optional[float]]) -> float:
    if corrector is None or corrector.fallback:
        return 0.0
    names = corrector.used_features or corrector.feature_names
    if not names:
        pred = corrector.predict(np.zeros((1, 1)))
        return float(pred[0])
    X = vectorize([feat], names)
    return float(corrector.predict(X)[0])


def dump_corrector(corrector: ResidualCorrector, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "approach": corrector.approach,
        "target": corrector.target,
        "horizon": corrector.horizon,
        "feature_names": list(corrector.feature_names),
        "used_features": list(corrector.used_features),
        "n_train": corrector.n_train,
        "clip": corrector.clip,
        "identifiability": corrector.identifiability,
        "intercept": corrector.intercept,
        "coefficients": corrector.coefficients,
        "scaler_mean": corrector.scaler_mean,
        "scaler_scale": corrector.scaler_scale,
        "fallback": corrector.fallback,
        "fallback_reason": corrector.fallback_reason,
        "pipeline": corrector.pipeline,
    }
    joblib.dump(payload, path)
    return path


def load_corrector(path: Path) -> ResidualCorrector:
    raw = joblib.load(path)
    return ResidualCorrector(
        approach=raw["approach"],
        target=raw["target"],
        horizon=int(raw["horizon"]),
        feature_names=tuple(raw["feature_names"]),
        used_features=tuple(raw["used_features"]),
        pipeline=raw["pipeline"],
        n_train=int(raw["n_train"]),
        clip=float(raw["clip"]),
        identifiability=raw["identifiability"],
        intercept=float(raw["intercept"]),
        coefficients=dict(raw["coefficients"]),
        scaler_mean=list(raw["scaler_mean"]),
        scaler_scale=list(raw["scaler_scale"]),
        fallback=bool(raw["fallback"]),
        fallback_reason=raw.get("fallback_reason"),
    )


# --------------------------------------------------------------------------- metrics


def _err_block(errors: Sequence[float]) -> dict[str, Any]:
    e = np.asarray(list(errors), dtype=float)
    if e.size == 0:
        return {
            "n": 0,
            "mae": None,
            "rmse": None,
            "bias": None,
            "median_abs": None,
            "p90_abs": None,
        }
    abs_e = np.abs(e)
    return {
        "n": int(e.size),
        "mae": float(np.mean(abs_e)),
        "rmse": float(np.sqrt(np.mean(e**2))),
        "bias": float(np.mean(e)),
        "median_abs": float(np.median(abs_e)),
        "p90_abs": float(np.quantile(abs_e, 0.9)),
    }


def lag1_acf(pairs: Sequence[tuple[int, int, float]]) -> Optional[float]:
    """pairs = (session, stint, signed_error) in lap order."""
    by: dict[tuple[int, int], list[float]] = defaultdict(list)
    for sid, stint, err in pairs:
        by[(sid, stint)].append(err)
    xs: list[float] = []
    ys: list[float] = []
    for vals in by.values():
        if len(vals) < 2:
            continue
        xs.extend(vals[:-1])
        ys.extend(vals[1:])
    if len(xs) < 10:
        return None
    a = np.asarray(xs, dtype=float)
    b = np.asarray(ys, dtype=float)
    if float(np.std(a)) < 1e-12 or float(np.std(b)) < 1e-12:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def clustered_mae_diff(
    rows: Sequence[dict[str, Any]],
    pred_key: str,
    base_key: str,
    truth_key: str,
    cluster_key: str = "session_uid",
) -> dict[str, Any]:
    by: dict[Any, list[float]] = defaultdict(list)
    for r in rows:
        if r.get(pred_key) is None or r.get(base_key) is None or r.get(truth_key) is None:
            continue
        d = abs(float(r[pred_key]) - float(r[truth_key])) - abs(float(r[base_key]) - float(r[truth_key]))
        by[r[cluster_key]].append(d)
    means = [float(np.mean(v)) for v in by.values() if v]
    n = len(means)
    if n == 0:
        return {"n_races": 0, "mean_mae_diff": None, "se": None, "ci95": None, "note": "negative = candidate better"}
    mu = float(np.mean(means))
    if n == 1:
        return {
            "n_races": 1,
            "mean_mae_diff": mu,
            "se": None,
            "ci95": None,
            "note": "negative = candidate better than Phase 5; one race only",
        }
    se = float(np.std(means, ddof=1) / math.sqrt(n))
    return {
        "n_races": n,
        "mean_mae_diff": mu,
        "se": se,
        "ci95": [mu - 1.96 * se, mu + 1.96 * se],
        "note": "race-clustered; negative = candidate MAE lower than Phase 5",
    }


def group_metrics(rows: Sequence[dict[str, Any]], pred_key: str, truth_key: str) -> dict[str, Any]:
    errs = []
    for r in rows:
        if r.get(pred_key) is None or r.get(truth_key) is None:
            continue
        errs.append(float(r[pred_key]) - float(r[truth_key]))
    block = _err_block(errs)
    block["n_races"] = len({r["session_uid"] for r in rows})
    block["n_stints"] = len({(r["session_uid"], r.get("stint_id")) for r in rows})
    return block


# --------------------------------------------------------------------------- experiment


def _eligible_dev_races(corpus: ExperimentCorpus) -> list[RaceBundle]:
    ordered = chronological_races(corpus.races)
    keep = []
    for r in ordered:
        if r.synthetic:
            continue
        if not r.in_development:
            continue
        if not r.eligible:
            continue
        if not r.snapshots_player:
            continue
        keep.append(r)
    return keep


def _prior_snaps(races: Sequence[RaceBundle]) -> list[LapSnapshot]:
    out: list[LapSnapshot] = []
    for r in races:
        out.extend(r.snapshots_all or r.snapshots_player)
    return out


def evaluate_corpus(corpus: ExperimentCorpus) -> dict[str, Any]:
    races = _eligible_dev_races(corpus)
    prior_cache: dict[tuple[int, ...], Any] = {}
    points_by_uid: dict[int, list[EvalPoint]] = {}
    profile_by_uid: dict[int, Optional[dict[str, Any]]] = {}
    fold_meta: list[dict[str, Any]] = []

    for i, race in enumerate(races):
        earlier = races[:i]
        train_uids = tuple(r.session_uid for r in earlier)
        if not earlier:
            points_by_uid[race.session_uid] = []
            profile_by_uid[race.session_uid] = None
            fold_meta.append(
                {
                    "session_uid": uid_str(race.session_uid),
                    "track": race.track,
                    "first_seen_at": race.first_seen_at,
                    "n_earlier": 0,
                    "cd_available": False,
                    "reason": "no_earlier_races",
                    "n_points": 0,
                }
            )
            continue
        if train_uids not in prior_cache:
            prior_cache[train_uids] = fit_prior(_prior_snaps(earlier))
        prior = prior_cache[train_uids]
        if race.session_uid in prior.train_session_uids:
            raise AssertionError(f"target {race.session_uid} leaked into Phase 5 prior")
        raw_points = collect_race_points(race, prior, HORIZONS)
        profile = reconstruct_profile(earlier, race)
        if profile:
            profile_uids = {parse_uid(u) for u in profile.get("session_uids") or []}
            if race.session_uid in profile_uids:
                raise AssertionError("target session present in reconstructed profile")
            later = {r.session_uid for r in races[i:]}
            if profile_uids & later:
                raise AssertionError("future session present in reconstructed profile")
        points_by_uid[race.session_uid] = attach_profile(raw_points, profile)
        profile_by_uid[race.session_uid] = profile
        fold_meta.append(
            {
                "session_uid": uid_str(race.session_uid),
                "track": race.track,
                "first_seen_at": race.first_seen_at,
                "n_earlier": len(earlier),
                "n_profile_races": 0 if profile is None else int(profile.get("n_races") or 0),
                "profile_uids": [] if profile is None else list(profile.get("session_uids") or []),
                "cd_available": profile is not None,
                "reason": None if profile is not None else "insufficient_profile_history",
                "n_points": len(points_by_uid[race.session_uid]),
                "profile_scores": None
                if profile is None
                else {k: (profile["dimensions"][k].get("presentation_score")) for k in DIMENSIONS},
            }
        )

    corrector_log: list[dict[str, Any]] = []
    last_correctors: dict[str, ResidualCorrector] = {}
    pred_rows = _score_all_folds(races, points_by_uid, profile_by_uid, last_correctors, corrector_log)
    results = _assemble_results(corpus, races, fold_meta, pred_rows, corrector_log, last_correctors, profile_by_uid)
    results["_last_corrector_objects"] = last_correctors
    return results


def _score_all_folds(
    races: Sequence[RaceBundle],
    points_by_uid: dict[int, list[EvalPoint]],
    profile_by_uid: dict[int, Optional[dict[str, Any]]],
    last_correctors: dict[str, ResidualCorrector],
    corrector_log: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Fit per-fold residual correctors and score the held-out race."""
    corrector_log.clear()
    last_correctors.clear()
    rows: list[dict[str, Any]] = []
    for i, race in enumerate(races):
        eval_pts = points_by_uid.get(race.session_uid) or []
        if not eval_pts:
            continue
        train_pts: list[EvalPoint] = []
        for prev in races[:i]:
            train_pts.extend(points_by_uid.get(prev.session_uid) or [])
        cd_ok = profile_by_uid.get(race.session_uid) is not None
        fold_models: dict[tuple[str, str, int], ResidualCorrector] = {}
        for h in HORIZONS:
            train_h = [p for p in train_pts if p.horizon == h]
            for target, names_by in (
                ("pace", {"B": FEATURES_B, "C": FEATURES_C, "D": FEATURES_D}),
                ("wear", {"B": FEATURES_B, "C": FEATURES_C, "D": FEATURES_D}),
            ):
                for approach, names in names_by.items():
                    subset = train_h
                    clip = PACE_CLIP_MS if target == "pace" else WEAR_CLIP_PCT
                    if approach in ("C", "D") and not cd_ok:
                        corr = ResidualCorrector(
                            approach=approach,
                            target=target,
                            horizon=h,
                            feature_names=tuple(names),
                            used_features=(),
                            pipeline=None,
                            n_train=0,
                            clip=clip,
                            identifiability={},
                            intercept=0.0,
                            coefficients={},
                            scaler_mean=[],
                            scaler_scale=[],
                            fallback=True,
                            fallback_reason="insufficient_profile_history",
                        )
                    else:
                        if approach in ("C", "D"):
                            subset = [p for p in train_h if p.n_profile_races >= MIN_PROFILE_RACES]
                        corr = fit_corrector(
                            subset, approach=approach, target=target, horizon=h, feature_names=names
                        )
                    fold_models[(approach, target, h)] = corr
                    last_correctors[f"{approach}_{target}_h{h}"] = corr
                    corrector_log.append(
                        {
                            "eval_session_uid": uid_str(race.session_uid),
                            "approach": approach,
                            "target": target,
                            "horizon": h,
                            "n_train": corr.n_train,
                            "used_features": list(corr.used_features),
                            "fallback": corr.fallback,
                            "fallback_reason": corr.fallback_reason,
                            "intercept": corr.intercept,
                            "coefficients": corr.coefficients,
                            "identifiable_feature_count": sum(
                                1 for v in corr.identifiability.values() if v.get("identifiable")
                            ),
                        }
                    )
        for p in eval_pts:
            feat = {**p.behavior, **p.profile}
            h = p.horizon
            pace = {"A": p.phase5_mean_lap_ms}
            wear = {"A": p.phase5_wear}
            flags = {"B": False, "C": False, "D": False}
            reasons = {"B": None, "C": None, "D": None}
            for approach in ("B", "C", "D"):
                pc = fold_models[(approach, "pace", h)]
                wc = fold_models[(approach, "wear", h)]
                flags[approach] = bool(pc.fallback)
                reasons[approach] = pc.fallback_reason
                if pc.fallback:
                    if approach == "D" and not fold_models[("B", "pace", h)].fallback:
                        pace[approach] = pace["A"] + apply_corrector(fold_models[("B", "pace", h)], feat)
                        flags[approach] = True
                        reasons[approach] = pc.fallback_reason or "fell_back_to_B"
                    else:
                        pace[approach] = pace["A"]
                else:
                    pace[approach] = pace["A"] + apply_corrector(pc, feat)
                if p.phase5_wear is None:
                    wear[approach] = None
                elif wc.fallback:
                    if approach == "D" and not fold_models[("B", "wear", h)].fallback:
                        wear[approach] = wear["A"] + apply_corrector(fold_models[("B", "wear", h)], feat)
                    else:
                        wear[approach] = wear["A"]
                else:
                    wear[approach] = wear["A"] + apply_corrector(wc, feat)
            rows.append(
                {
                    "session_uid": uid_str(p.session_uid),
                    "session_uid_pg": int(p.session_uid),
                    "track": p.track,
                    "lap_number": p.lap_number,
                    "stint_id": p.stint_id,
                    "compound": compound_label(p.compound),
                    "compound_code": p.compound,
                    "tyre_age": p.tyre_age,
                    "horizon": h,
                    "cd_available": cd_ok,
                    "n_profile_races": p.n_profile_races,
                    "true_mean_lap_ms": p.true_mean_lap_ms,
                    "true_wear": p.true_wear,
                    "naive_wear": p.naive_wear,
                    "pred_pace_A": pace["A"],
                    "pred_pace_B": pace["B"],
                    "pred_pace_C": pace["C"],
                    "pred_pace_D": pace["D"],
                    "pred_wear_A": wear["A"],
                    "pred_wear_B": wear["B"],
                    "pred_wear_C": wear["C"],
                    "pred_wear_D": wear["D"],
                    "fallback_B": flags["B"],
                    "fallback_C": flags["C"],
                    "fallback_D": flags["D"],
                    "fallback_reason_B": reasons["B"],
                    "fallback_reason_C": reasons["C"],
                    "fallback_reason_D": reasons["D"],
                    "correction_pace_B": pace["B"] - pace["A"],
                    "correction_pace_C": pace["C"] - pace["A"],
                    "correction_pace_D": pace["D"] - pace["A"],
                    "behavior": p.behavior,
                    "profile": p.profile,
                    "anomaly_vs_phase5": abs(p.true_mean_lap_ms - p.phase5_mean_lap_ms) >= ANOMALY_ABS_MS,
                }
            )
    return rows


def _filter_rows(
    rows: Sequence[dict[str, Any]],
    *,
    horizon: int,
    matched_cd: Optional[bool] = None,
    drop_anomalies: bool = False,
    wear: bool = False,
) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        if r["horizon"] != horizon:
            continue
        if matched_cd is True and not r["cd_available"]:
            continue
        if drop_anomalies and r["anomaly_vs_phase5"]:
            continue
        if wear and (r.get("true_wear") is None or r.get("pred_wear_A") is None):
            continue
        out.append(r)
    return out


def _approach_table(
    rows: Sequence[dict[str, Any]],
    *,
    wear: bool = False,
) -> dict[str, Any]:
    truth = "true_wear" if wear else "true_mean_lap_ms"
    prefix = "pred_wear_" if wear else "pred_pace_"
    table: dict[str, Any] = {}
    for app in APPROACHES:
        key = prefix + app
        table[app] = group_metrics(rows, key, truth)
        table[app]["fallback_rate"] = (
            None
            if app == "A" or not rows
            else float(sum(1 for r in rows if r.get(f"fallback_{app}"))) / float(len(rows))
        )
        table[app]["coverage"] = 1.0 if app == "A" else (1.0 - (table[app]["fallback_rate"] or 0.0))
        if app != "A":
            table[app]["vs_A"] = clustered_mae_diff(rows, key, prefix + "A", truth)
            a_mae = table["A"]["mae"]
            c_mae = table[app]["mae"]
            table[app]["mae_delta_vs_A"] = None if a_mae is None or c_mae is None else float(c_mae - a_mae)
            table[app]["mae_rel_vs_A"] = (
                None if a_mae is None or c_mae is None or abs(a_mae) < 1e-12 else float((c_mae - a_mae) / a_mae)
            )
            table[app]["mean_abs_correction"] = (
                None
                if not rows
                else float(
                    np.mean(
                        [
                            abs(float(r.get(f"correction_pace_{app}") or 0.0))
                            for r in rows
                        ]
                    )
                )
                if not wear
                else float(
                    np.mean(
                        [
                            abs(float((r.get(prefix + app) or 0.0) - (r.get(prefix + "A") or 0.0)))
                            for r in rows
                            if r.get(prefix + app) is not None and r.get(prefix + "A") is not None
                        ]
                    )
                )
                if any(r.get(prefix + app) is not None for r in rows)
                else None
            )
    if wear:
        table["persist"] = group_metrics(rows, "naive_wear", "true_wear")
        table["persist"]["label"] = "causal_recent_wear_persistence"
    table["n_predictions"] = len(rows)
    table["n_races"] = len({r["session_uid"] for r in rows})
    table["n_stints"] = len({(r["session_uid"], r.get("stint_id")) for r in rows})
    return table


def _slice_tables(rows: Sequence[dict[str, Any]], key: str, pred_prefix: str, truth: str) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        groups[str(r.get(key) or "unknown")].append(r)
    out: dict[str, Any] = {}
    for name, grp in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        block = {"n": len(grp), "n_races": len({r["session_uid"] for r in grp})}
        for app in APPROACHES:
            block[app] = group_metrics(grp, pred_prefix + app, truth)
        out[name] = block
    return out


def _per_race(rows: Sequence[dict[str, Any]], pred_prefix: str, truth: str) -> list[dict[str, Any]]:
    by: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by[r["session_uid"]].append(r)
    out = []
    for uid, grp in by.items():
        rec = {
            "session_uid": uid,
            "track": grp[0]["track"],
            "n": len(grp),
            "cd_available": bool(grp[0]["cd_available"]),
        }
        for app in APPROACHES:
            rec[app] = group_metrics(grp, pred_prefix + app, truth)
        if rec["A"]["mae"] is not None:
            for app in ("B", "C", "D"):
                rec[f"{app}_minus_A"] = None if rec[app]["mae"] is None else rec[app]["mae"] - rec["A"]["mae"]
        out.append(rec)
    out.sort(key=lambda r: r["track"])
    return out


def _acf_for(rows: Sequence[dict[str, Any]], pred_key: str, truth: str) -> Optional[float]:
    pairs = []
    ordered = sorted(rows, key=lambda r: (r["session_uid"], r.get("stint_id") or 0, r["lap_number"]))
    for r in ordered:
        if r.get(pred_key) is None or r.get(truth) is None:
            continue
        pairs.append((r["session_uid"], r.get("stint_id") or 0, float(r[pred_key]) - float(r[truth])))
    return lag1_acf(pairs)


def _strategy_sensitivity(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    h1 = [r for r in rows if r["horizon"] == 1 and r.get("cd_available")]
    if not h1:
        h1 = [r for r in rows if r["horizon"] == 1]
    out: dict[str, Any] = {
        "box_threshold_ms_reference": BOX_THRESHOLD_MS,
        "note": (
            "Offline scale check only. 10-lap remaining cost uses 10 × h=1 correction. "
            "This is not a production pit-window replay and is not a BOX label."
        ),
        "n": len(h1),
        "approaches": {},
    }
    for app in ("B", "C", "D"):
        corr = [float(r[f"correction_pace_{app}"]) for r in h1]
        if not corr:
            out["approaches"][app] = {"n": 0}
            continue
        ten = [10.0 * c for c in corr]
        out["approaches"][app] = {
            "mean_h1_correction_ms": float(np.mean(corr)),
            "mean_abs_h1_correction_ms": float(np.mean(np.abs(corr))),
            "mean_10lap_cost_delta_ms": float(np.mean(ten)),
            "frac_10lap_abs_gt_box": float(np.mean([abs(x) > BOX_THRESHOLD_MS for x in ten])),
            "n_10lap_abs_gt_box": int(sum(abs(x) > BOX_THRESHOLD_MS for x in ten)),
        }
    return out


def _profile_stability(fold_meta: Sequence[dict[str, Any]]) -> dict[str, Any]:
    scores: dict[str, list[float]] = defaultdict(list)
    for fold in fold_meta:
        raw = fold.get("profile_scores") or {}
        for k in DIMENSIONS:
            v = raw.get(k)
            if v is not None:
                scores[k].append(float(v))
    out: dict[str, Any] = {"n_profile_folds": sum(1 for f in fold_meta if f.get("cd_available"))}
    for k in DIMENSIONS:
        vals = scores.get(k) or []
        if not vals:
            out[k] = {"n": 0, "identifiable": False}
            continue
        out[k] = {
            "n": len(vals),
            "mean": float(np.mean(vals)),
            "std": float(np.std(vals, ddof=1)) if len(vals) > 1 else 0.0,
            "min": float(min(vals)),
            "max": float(max(vals)),
            "range": float(max(vals) - min(vals)),
            "identifiable": len(vals) >= 2 and float(np.std(vals)) >= 1.0,
            "note": "Variation is sliding-window composition for one driver, not multi-driver contrast.",
        }
    return out


def _assemble_results(
    corpus: ExperimentCorpus,
    races: Sequence[RaceBundle],
    fold_meta: Sequence[dict[str, Any]],
    pred_rows: Sequence[dict[str, Any]],
    corrector_log: Sequence[dict[str, Any]],
    last_correctors: dict[str, ResidualCorrector],
    profile_by_uid: dict[int, Optional[dict[str, Any]]],  # noqa: ARG001 — kept for call-site clarity
) -> dict[str, Any]:
    pace_tables = {}
    wear_tables = {}
    for h in HORIZONS:
        all_rows = _filter_rows(pred_rows, horizon=h)
        matched = _filter_rows(pred_rows, horizon=h, matched_cd=True)
        clean = _filter_rows(pred_rows, horizon=h, matched_cd=True, drop_anomalies=True)
        pace_tables[str(h)] = {
            "ab_all": _approach_table(all_rows),
            "abcd_matched": _approach_table(matched),
            "abcd_matched_no_anomaly": _approach_table(clean),
            "acf_A": _acf_for(matched, "pred_pace_A", "true_mean_lap_ms"),
            "acf_B": _acf_for(matched, "pred_pace_B", "true_mean_lap_ms"),
            "acf_C": _acf_for(matched, "pred_pace_C", "true_mean_lap_ms"),
            "acf_D": _acf_for(matched, "pred_pace_D", "true_mean_lap_ms"),
            "per_race_matched": _per_race(matched, "pred_pace_", "true_mean_lap_ms"),
            "per_compound_matched": _slice_tables(matched, "compound", "pred_pace_", "true_mean_lap_ms"),
            "per_circuit_matched": _slice_tables(matched, "track", "pred_pace_", "true_mean_lap_ms"),
            "per_age_bin_matched": _slice_tables(
                [
                    {**r, "age_bin": "0-7" if (r.get("tyre_age") or 0) <= 7 else ("8-14" if (r.get("tyre_age") or 0) <= 14 else "15+")}
                    for r in matched
                ],
                "age_bin",
                "pred_pace_",
                "true_mean_lap_ms",
            ),
        }
        wall = _filter_rows(pred_rows, horizon=h, wear=True)
        wmatched = _filter_rows(pred_rows, horizon=h, matched_cd=True, wear=True)
        wear_tables[str(h)] = {
            "ab_all": _approach_table(wall, wear=True),
            "abcd_matched": _approach_table(wmatched, wear=True),
            "per_race_matched": _per_race(wmatched, "pred_wear_", "true_wear"),
            "per_compound_matched": _slice_tables(wmatched, "compound", "pred_wear_", "true_wear"),
            "per_circuit_matched": _slice_tables(wmatched, "track", "pred_wear_", "true_wear"),
        }

    circuits = sorted({r.track for r in races})
    compounds = sorted({c for r in races for c in (r.compounds or [])})
    n_cd = sum(1 for f in fold_meta if f.get("cd_available"))
    return {
        "schema_version": SCHEMA_VERSION,
        "phase5_baseline": PHASE5_BASELINE,
        "protocol": "forward_chronological_race_held_out",
        "ridge_alpha": RIDGE_ALPHA,
        "min_profile_races": MIN_PROFILE_RACES,
        "max_profile_races": MAX_PROFILE_RACES,
        "min_train_rows": MIN_TRAIN_ROWS,
        "horizons": list(HORIZONS),
        "practical_pace_mae_ms": PRACTICAL_PACE_MAE_MS,
        "selection": "predefined Ridge alpha=10; exploratory, not nested confirmation",
        "independent_confirmation": False,
        "n_eligible_races": len(races),
        "n_eval_folds": sum(1 for f in fold_meta if (f.get("n_points") or 0) > 0),
        "n_cd_folds": n_cd,
        "n_predictions": len(pred_rows),
        "circuits": circuits,
        "compounds": compounds,
        "fold_meta": list(fold_meta),
        "pace": pace_tables,
        "wear": wear_tables,
        "profile_stability": _profile_stability(fold_meta),
        "strategy_sensitivity": _strategy_sensitivity(pred_rows),
        "correctors": list(corrector_log),
        "last_correctors": {k: _corrector_public(v) for k, v in last_correctors.items()},
        "dataset": dataset_summary(corpus, races),
        "one_driver_limitation": (
            "A single human driver cannot identify between-driver style effects. "
            "Historical DNA features vary only as the sliding earlier-race window changes, "
            "and are confounded with circuit, compound and calendar time."
        ),
    }


def _corrector_public(c: ResidualCorrector) -> dict[str, Any]:
    return {
        "approach": c.approach,
        "target": c.target,
        "horizon": c.horizon,
        "n_train": c.n_train,
        "used_features": list(c.used_features),
        "fallback": c.fallback,
        "fallback_reason": c.fallback_reason,
        "intercept": c.intercept,
        "coefficients": c.coefficients,
        "identifiability": c.identifiability,
    }


def dataset_summary(corpus: ExperimentCorpus, used: Sequence[RaceBundle]) -> dict[str, Any]:
    n_player_laps = sum(len(r.player_laps) for r in used)
    n_green = sum(r.n_green for r in used)
    n_snaps = sum(len(r.snapshots_player) for r in used)
    return {
        "n_races_loaded": len(corpus.races),
        "n_races_excluded": len(corpus.excluded),
        "excluded": corpus.excluded,
        "n_development_uids_locked": len(corpus.development_uids),
        "n_training_eval_races": len(used),
        "n_player_laps": n_player_laps,
        "n_green_laps": n_green,
        "n_player_snapshots": n_snaps,
        "n_snapshots_loaded_all_cars": corpus.n_snapshots_loaded,
        "races": [
            {
                "session_uid": r.uid_key,
                "track": r.track,
                "first_seen_at": r.first_seen_at,
                "n_green": r.n_green,
                "n_player_laps": len(r.player_laps),
                "n_player_snapshots": len(r.snapshots_player),
                "compounds": r.compounds,
                "eligible": r.eligible,
            }
            for r in used
        ],
    }


def recommend(results: dict[str, Any]) -> dict[str, Any]:
    """Choose keep / continue-B / continue-C / continue-D from matched h=1 pace."""
    matched = (((results.get("pace") or {}).get("1") or {}).get("abcd_matched")) or {}
    a = (matched.get("A") or {}).get("mae")
    choices = {}
    for app in ("B", "C", "D"):
        block = matched.get(app) or {}
        mae = block.get("mae")
        vs = block.get("vs_A") or {}
        ci = vs.get("ci95")
        delta = None if a is None or mae is None else mae - a
        ci_excl_zero = bool(ci and (ci[1] < 0 or ci[0] > 0))
        practical = bool(delta is not None and delta <= -PRACTICAL_PACE_MAE_MS)
        detectable = bool(delta is not None and delta < 0 and ci_excl_zero)
        choices[app] = {
            "mae": mae,
            "delta_vs_A": delta,
            "ci95_mae_diff": ci,
            "detectable": detectable,
            "practical": practical,
            "fallback_rate": block.get("fallback_rate"),
        }
    winner = None
    for app in ("B", "C", "D"):
        if choices[app]["practical"] and choices[app]["detectable"]:
            winner = app
            break
    if winner == "B":
        rec = 2
        label = "Continue researching behavioral personalization"
    elif winner == "C":
        rec = 3
        label = "Continue researching historical-profile personalization"
    elif winner == "D":
        rec = 4
        label = "Continue researching combined personalization"
    else:
        rec = 1
        label = "Keep Phase 5 v2 unchanged"
    return {
        "choice": rec,
        "label": label,
        "evidence": choices,
        "independent_confirmation": False,
        "rule": (
            f"Promote research only if matched h=1 MAE drops by at least {PRACTICAL_PACE_MAE_MS:.0f} ms "
            "and the race-clustered 95% CI on the MAE difference excludes zero. "
            "Otherwise keep Phase 5 v2."
        ),
    }


# --------------------------------------------------------------------------- corpus I/O (read-only)


def load_corpus_from_db(root: Optional[Path] = None) -> ExperimentCorpus:
    """Read telemetry. Never writes lap/session tables."""
    dev = locked_development_uids(root)
    snaps = snapshots_from_db()
    by_uid: dict[int, list[LapSnapshot]] = defaultdict(list)
    for s in snaps:
        by_uid[int(s.session_uid)].append(s)
    excluded: list[dict[str, Any]] = []
    races: list[RaceBundle] = []
    conn = connect()
    try:
        uids = list_race_session_uids(conn=conn)
        for uid in uids:
            uid = int(uid)
            synthetic = is_synthetic_session_uid(uid)
            laps = [] if synthetic else load_session_laps(uid, conn=conn)
            if synthetic:
                excluded.append(
                    {
                        "session_uid": uid_str(uid),
                        "reason": "synthetic_session",
                    }
                )
                continue
            inv = session_inventory_row(uid, laps)
            in_dev = uid in dev or session_uid_to_pg(uid) in dev
            reasons = list(inv.get("eligibility_reasons") or [])
            if not in_dev:
                reasons.append("not_in_locked_ns1_development_set")
                excluded.append(
                    {
                        "session_uid": uid_str(uid),
                        "track": inv.get("track"),
                        "first_seen_at": inv.get("first_seen_at"),
                        "reason": "not_in_locked_ns1_development_set",
                        "eligibility_reasons": reasons,
                    }
                )
                continue
            if not inv.get("eligible"):
                excluded.append(
                    {
                        "session_uid": uid_str(uid),
                        "track": inv.get("track"),
                        "first_seen_at": inv.get("first_seen_at"),
                        "reason": "not_dna_eligible",
                        "eligibility_reasons": reasons,
                    }
                )
            player_idx = int(inv["vehicle_idx"]) if inv.get("vehicle_idx") is not None else 21
            all_snaps = by_uid.get(uid) or []
            player_snaps = [s for s in all_snaps if int(s.vehicle_idx) == player_idx]
            bundle = RaceBundle(
                session_uid=uid,
                track=str(inv.get("track") or "Unknown"),
                first_seen_at=inv.get("first_seen_at"),
                player_vehicle_idx=player_idx,
                eligible=bool(inv.get("eligible")),
                synthetic=False,
                in_development=True,
                eligibility_reasons=reasons,
                snapshots_all=all_snaps,
                snapshots_player=player_snaps,
                player_laps=laps,
                n_green=int(inv.get("n_green_laps") or 0),
                compounds=list(inv.get("compounds") or []),
            )
            races.append(bundle)
    finally:
        conn.close()
    return ExperimentCorpus(
        races=chronological_races(races),
        development_uids=sorted(dev),
        excluded=excluded,
        n_snapshots_loaded=len(snaps),
    )


def code_hash() -> str:
    path = Path(__file__).resolve()
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv: Optional[Sequence[str]] = None) -> int:
    from telemetry.personalized_ml_eval import main as eval_main

    return eval_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
