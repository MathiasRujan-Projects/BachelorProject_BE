"""
PHASE 4 residual lap-time experiment (offline).

Predicts ``delta = next_lap_time_ms - current_lap_time_ms`` and reconstructs
``predicted_next = current_lap_time_ms + predicted_delta``.

Does not emit race actions. Does not import the Decision Engine, live
orchestrator, strategy simulator, or radio. Does not overwrite
``models/phase4/metrics.json``.

CLI (from the Backend directory)::

    python -m telemetry.residual_models --output-dir models/phase4/eval_residual_2026-11-10

The 20-race corpus already informed naive-vs-Ridge selection. Residual
metrics on it are exploratory, not independent confirmation.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np

from telemetry.lap_builder import find_backend_dir
from telemetry.ml_models import (
    FEATURE_COLUMNS,
    FORBIDDEN_FEATURE_TOKENS,
    LEARNED_MODEL_NAMES,
    MLSample,
    build_samples,
    feature_vector,
    fit_learned,
    mae_rmse,
    models_dir,
    predict_estimator,
    session_track_map,
    snapshots_from_db,
    to_jsonable,
)
from telemetry.race_state import LapSnapshot, is_green_lap

logger = logging.getLogger("telemetry.residual_models")

MODEL_VERSION = "phase4_residual_v1"
CANDIDATE_MODEL = "ridge"

# Locked before any residual corpus MAE is computed. Passing makes the
# candidate eligible for independent validation, not live deployment.
PROMOTION_CRITERIA: dict[str, Any] = {
    "candidate_model": CANDIDATE_MODEL,
    "reconstructed_mae_strictly_better_than_zero_residual": True,
    "min_fold_wins_vs_zero_residual": 12,
    "n_folds_expected": 20,
    "severe_degradation_ratio": 1.5,
    "severe_degradation_min_excess_mae_ms": 200.0,
    "no_future_leakage": True,
    "no_live_scoring_change": True,
    "passing_does_not_deploy_live": True,
    "corpus_is_exploratory": True,
}

BASELINE_NAMES: tuple[str, ...] = (
    "zero_residual",
    "previous_change",
    "mean_reversion",
)
RESIDUAL_LEARNED_NAMES: tuple[str, ...] = LEARNED_MODEL_NAMES
ABSOLUTE_LEARNED_NAMES: tuple[str, ...] = tuple(f"absolute_{n}" for n in LEARNED_MODEL_NAMES)
ALL_MODEL_NAMES: tuple[str, ...] = BASELINE_NAMES + RESIDUAL_LEARNED_NAMES + ABSOLUTE_LEARNED_NAMES

PUBLISHED_PHASE4_METRICS = (
    find_backend_dir() / "models" / "phase4" / "eval_full_corpus_2026-11-10" / "metrics.json"
)
DEFAULT_OUTPUT_DIR = find_backend_dir() / "models" / "phase4" / "eval_residual_2026-11-10"


def residual_valid(sample: MLSample) -> bool:
    """Same green→green next-lap filter as Phase 4, plus a current time to residualize."""
    cur = sample.features.get("lap_time_ms")
    return bool(
        sample.valid_lap_time
        and sample.y_next_lap_time_ms is not None
        and cur is not None
        and not math.isnan(float(cur))
        and not math.isinf(float(cur))
    )


def current_lap_ms(sample: MLSample) -> float:
    return float(sample.features["lap_time_ms"])


def true_delta_ms(sample: MLSample) -> float:
    return float(sample.y_next_lap_time_ms) - current_lap_ms(sample)


def reconstruct_next_ms(current_ms: float, delta_ms: float) -> float:
    return float(current_ms) + float(delta_ms)


def filter_residual(samples: Sequence[MLSample]) -> list[MLSample]:
    return [s for s in samples if residual_valid(s)]


def baseline_delta_ms(sample: MLSample, name: str) -> float:
    cur = current_lap_ms(sample)
    if name == "zero_residual":
        return 0.0
    if name == "previous_change":
        prev = sample.features.get("delta_previous_lap_ms")
        if prev is None or (isinstance(prev, float) and (math.isnan(prev) or math.isinf(prev))):
            return 0.0
        return float(prev)
    if name == "mean_reversion":
        roll = sample.features.get("rolling_mean_3_lap_ms")
        if roll is None or (isinstance(roll, float) and (math.isnan(roll) or math.isinf(roll))):
            return 0.0
        return float(roll) - cur
    raise ValueError(f"unknown residual baseline: {name!r}")


def residual_matrix(samples: Sequence[MLSample]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """X, true delta, true next lap, current lap. All aligned."""
    if not samples:
        empty = np.zeros((0, len(FEATURE_COLUMNS)))
        z = np.zeros((0,), dtype=float)
        return empty, z, z, z
    X = np.vstack([feature_vector(s.features) for s in samples])
    current = np.asarray([current_lap_ms(s) for s in samples], dtype=float)
    y_abs = np.asarray([float(s.y_next_lap_time_ms) for s in samples], dtype=float)
    y_delta = y_abs - current
    return X, y_delta, y_abs, current


def _pair_metrics(
    y_delta: np.ndarray,
    y_abs: np.ndarray,
    pred_delta: np.ndarray,
    current: np.ndarray,
) -> dict[str, Any]:
    recon = current + pred_delta
    residual = mae_rmse(y_delta, pred_delta)
    reconstructed = mae_rmse(y_abs, recon)
    reconstructed["mae_s"] = float(reconstructed["mae"]) / 1000.0 if reconstructed["n"] else float("nan")
    reconstructed["mae_ms"] = float(reconstructed["mae"]) if reconstructed["n"] else float("nan")
    reconstructed["rmse_s"] = float(reconstructed["rmse"]) / 1000.0 if reconstructed["n"] else float("nan")
    if reconstructed["n"] and reconstructed.get("bias") is not None:
        reconstructed["bias_ms"] = float(reconstructed["bias"])
        reconstructed["bias_s"] = float(reconstructed["bias"]) / 1000.0
    residual["mae_s"] = float(residual["mae"]) / 1000.0 if residual["n"] else float("nan")
    residual["mae_ms"] = float(residual["mae"]) if residual["n"] else float("nan")
    return {"residual": residual, "reconstructed": reconstructed}


def predict_baseline_delta(samples: Sequence[MLSample], name: str) -> np.ndarray:
    return np.asarray([baseline_delta_ms(s, name) for s in samples], dtype=float)


def is_severe_degradation(candidate_mae: float, zero_mae: float) -> bool:
    ratio = float(PROMOTION_CRITERIA["severe_degradation_ratio"])
    excess_min = float(PROMOTION_CRITERIA["severe_degradation_min_excess_mae_ms"])
    excess = float(candidate_mae) - float(zero_mae)
    if zero_mae <= 0:
        return excess >= excess_min
    return (candidate_mae / zero_mae >= ratio) and (excess >= excess_min)


def load_published_phase4_lap() -> dict[str, Any]:
    path = PUBLISHED_PHASE4_METRICS
    out: dict[str, Any] = {
        "path": str(path),
        "available": False,
        "note": "Quoted from the isolated full-corpus LORO. Not an independent holdout.",
    }
    if not path.exists():
        out["reason"] = "published metrics file missing"
        return out
    payload = json.loads(path.read_text(encoding="utf-8"))
    block = ((payload.get("loro") or {}).get("aggregate") or {}).get("next_lap_time_ms") or {}
    models = block.get("models") or {}
    out.update(
        {
            "available": True,
            "n": block.get("n"),
            "naive_previous_mae_ms": (models.get("naive_previous") or {}).get("mae"),
            "ridge_mae_ms": (models.get("ridge") or {}).get("mae"),
            "loro_n_folds": (payload.get("loro") or {}).get("n_folds"),
        }
    )
    return out


def evaluate_residual_split(
    train: Sequence[MLSample],
    test: Sequence[MLSample],
    *,
    split_label: str,
    test_session_uid: int,
    test_track: Optional[str],
) -> tuple[dict[str, Any], dict[str, np.ndarray], np.ndarray, np.ndarray, np.ndarray]:
    train_r = filter_residual(train)
    test_r = filter_residual(test)
    train_uids = sorted({s.session_uid for s in train})
    test_uids = sorted({s.session_uid for s in test})
    overlap = sorted(set(train_uids) & set(test_uids))
    if overlap:
        raise AssertionError(f"train/test session overlap: {overlap}")
    if test_session_uid in set(train_uids):
        raise AssertionError(f"held-out session {test_session_uid} leaked into training")
    X_train, y_delta_tr, y_abs_tr, _cur_tr = residual_matrix(train_r)
    residual_fit = fit_learned(X_train, y_delta_tr) if len(train_r) >= 8 else None
    absolute_fit = fit_learned(X_train, y_abs_tr) if len(train_r) >= 8 else None
    X_test, y_delta, y_abs, current = residual_matrix(test_r)
    pred_by_name: dict[str, np.ndarray] = {}
    models_out: dict[str, Any] = {}
    for name in BASELINE_NAMES:
        pred_delta = predict_baseline_delta(test_r, name) if test_r else np.asarray([], dtype=float)
        pred_by_name[name] = pred_delta
        models_out[name] = _pair_metrics(y_delta, y_abs, pred_delta, current)
    for name in RESIDUAL_LEARNED_NAMES:
        if residual_fit is None or not test_r:
            pred_delta = np.asarray([], dtype=float)
        else:
            pred_delta = predict_estimator(residual_fit[name], X_test)
        pred_by_name[name] = pred_delta
        models_out[name] = _pair_metrics(y_delta, y_abs, pred_delta, current)
    for abs_name, raw in zip(ABSOLUTE_LEARNED_NAMES, LEARNED_MODEL_NAMES):
        if absolute_fit is None or not test_r:
            pred_delta = np.asarray([], dtype=float)
        else:
            pred_delta = predict_estimator(absolute_fit[raw], X_test) - current
        pred_by_name[abs_name] = pred_delta
        models_out[abs_name] = _pair_metrics(y_delta, y_abs, pred_delta, current)
    zero_mae = (models_out.get("zero_residual") or {}).get("reconstructed", {}).get("mae")
    beats_zero: dict[str, Optional[bool]] = {}
    for name, row in models_out.items():
        mae = (row.get("reconstructed") or {}).get("mae")
        beats_zero[name] = (
            bool(mae < zero_mae)
            if test_r and mae is not None and zero_mae is not None
            and not math.isnan(float(mae))
            and not math.isnan(float(zero_mae))
            else None
        )
    fold = {
        "split": split_label,
        "test_session_uid": str(test_session_uid),
        "test_session_uids": [str(u) for u in test_uids],
        "train_session_uids": [str(u) for u in train_uids],
        "test_track": test_track,
        "n_train_residual": len(train_r),
        "n": len(test_r),
        "models": models_out,
        "beats_zero_residual_reconstructed": beats_zero,
    }
    return fold, pred_by_name, y_delta, y_abs, current


def count_residual_wins(per_race: Sequence[dict[str, Any]]) -> dict[str, Any]:
    vs_zero = {m: 0 for m in ALL_MODEL_NAMES}
    n_folds = 0
    for fold in per_race:
        if not fold.get("n"):
            continue
        zero = ((fold.get("models") or {}).get("zero_residual") or {}).get("reconstructed", {}).get("mae")
        if zero is None or (isinstance(zero, float) and math.isnan(zero)):
            continue
        n_folds += 1
        for name in ALL_MODEL_NAMES:
            mae = ((fold.get("models") or {}).get(name) or {}).get("reconstructed", {}).get("mae")
            if mae is None or (isinstance(mae, float) and math.isnan(mae)):
                continue
            if mae < zero:
                vs_zero[name] += 1
    return {
        "n_folds_with_rows": n_folds,
        "beats_zero_residual_reconstructed": vs_zero,
        "metric": "reconstructed_absolute_mae",
    }


def apply_promotion_criteria(
    aggregate: dict[str, Any],
    per_race: Sequence[dict[str, Any]],
    n_folds: int,
) -> dict[str, Any]:
    """Mechanical gate. Criteria constants are not edited after seeing MAE."""
    cand = str(PROMOTION_CRITERIA["candidate_model"])
    zero_mae = ((aggregate.get("models") or {}).get("zero_residual") or {}).get("reconstructed", {}).get("mae")
    cand_mae = ((aggregate.get("models") or {}).get(cand) or {}).get("reconstructed", {}).get("mae")
    wins = int(
        (aggregate.get("win_counts") or {})
        .get("beats_zero_residual_reconstructed", {})
        .get(cand, 0)
    )
    better = (
        cand_mae is not None
        and zero_mae is not None
        and not math.isnan(float(cand_mae))
        and not math.isnan(float(zero_mae))
        and float(cand_mae) < float(zero_mae)
    )
    fold_ok = n_folds == int(PROMOTION_CRITERIA["n_folds_expected"]) and wins >= int(
        PROMOTION_CRITERIA["min_fold_wins_vs_zero_residual"]
    )
    severe: list[dict[str, Any]] = []
    for fold in per_race:
        z = ((fold.get("models") or {}).get("zero_residual") or {}).get("reconstructed", {}).get("mae")
        r = ((fold.get("models") or {}).get(cand) or {}).get("reconstructed", {}).get("mae")
        if z is None or r is None:
            continue
        if is_severe_degradation(float(r), float(z)):
            severe.append(
                {
                    "test_track": fold.get("test_track"),
                    "test_session_uid": fold.get("test_session_uid"),
                    "zero_residual_mae_ms": z,
                    "candidate_mae_ms": r,
                    "ratio": None if z == 0 else float(r) / float(z),
                    "excess_ms": float(r) - float(z),
                }
            )
    eligible = bool(better and fold_ok and not severe)
    return {
        "criteria": dict(PROMOTION_CRITERIA),
        "candidate_model": cand,
        "zero_residual_reconstructed_mae_ms": zero_mae,
        "candidate_reconstructed_mae_ms": cand_mae,
        "n_folds": n_folds,
        "fold_wins_vs_zero_residual": wins,
        "reconstructed_mae_strictly_better": better,
        "fold_win_rule_passed": fold_ok,
        "severe_degradation_folds": severe,
        "no_severe_degradation": not severe,
        "eligible_for_independent_validation": eligible,
        "eligible_for_live_deployment": False,
        "corpus_note": (
            "This 20-race set already influenced Phase 4 model selection. "
            "A pass here is not independent confirmation."
        ),
    }


def run_residual_loro(samples: Sequence[MLSample]) -> dict[str, Any]:
    tracks = session_track_map(samples)
    sessions = sorted({s.session_uid for s in samples})
    per_race: list[dict[str, Any]] = []
    pooled: dict[str, list[np.ndarray]] = defaultdict(list)
    for held in sessions:
        train = [s for s in samples if s.session_uid != held]
        test = [s for s in samples if s.session_uid == held]
        if not filter_residual(train) or not filter_residual(test):
            logger.warning("skip residual LORO fold session=%s (empty train or test)", held)
            continue
        fold, pred_by_name, y_delta, y_abs, current = evaluate_residual_split(
            train,
            test,
            split_label="loro",
            test_session_uid=held,
            test_track=tracks.get(held),
        )
        per_race.append(fold)
        pooled["y_delta"].append(y_delta)
        pooled["y_abs"].append(y_abs)
        pooled["current"].append(current)
        for name in ALL_MODEL_NAMES:
            pooled[name].append(pred_by_name[name])

    if not pooled.get("y_delta"):
        aggregate: dict[str, Any] = {"n": 0, "models": {}}
        wins = count_residual_wins(per_race)
        return {
            "protocol": "leave_one_race_out",
            "n_folds": 0,
            "per_race": per_race,
            "aggregate": aggregate,
            "win_counts": wins,
            "promotion": apply_promotion_criteria({**aggregate, "win_counts": wins}, per_race, 0),
        }

    y_delta = np.concatenate(pooled["y_delta"])
    y_abs = np.concatenate(pooled["y_abs"])
    current = np.concatenate(pooled["current"])
    models_out: dict[str, Any] = {}
    for name in ALL_MODEL_NAMES:
        pred_delta = np.concatenate(pooled[name])
        models_out[name] = _pair_metrics(y_delta, y_abs, pred_delta, current)
    wins = count_residual_wins(per_race)
    aggregate = {
        "unit_residual": "ms",
        "unit_reconstructed": "ms",
        "n": int(y_delta.size),
        "models": models_out,
        "win_counts": wins,
    }
    n_folds = len(per_race)
    return {
        "protocol": "leave_one_race_out",
        "n_folds": n_folds,
        "per_race": per_race,
        "aggregate": aggregate,
        "win_counts": wins,
        "promotion": apply_promotion_criteria(aggregate, per_race, n_folds),
        "train_test_isolation_checked": True,
    }


def residual_inventory(snapshots: Sequence[LapSnapshot], samples: Sequence[MLSample]) -> dict[str, Any]:
    residual = filter_residual(samples)
    phase4_lap = [s for s in samples if s.valid_lap_time]
    missing_current = [s for s in phase4_lap if s.features.get("lap_time_ms") is None]
    missing_prev = sum(1 for s in residual if s.features.get("delta_previous_lap_ms") is None)
    missing_roll = sum(1 for s in residual if s.features.get("rolling_mean_3_lap_ms") is None)
    by_uid: dict[int, int] = defaultdict(int)
    by_track: dict[str, int] = defaultdict(int)
    for s in residual:
        by_uid[s.session_uid] += 1
        by_track[s.track or "unknown"] += 1
    return {
        "n_snapshots": len(snapshots),
        "n_sessions": len({s.session_uid for s in snapshots}),
        "n_green": sum(1 for s in snapshots if is_green_lap(s)),
        "n_samples": len(samples),
        "n_phase4_next_lap_time": len(phase4_lap),
        "n_residual_rows": len(residual),
        "n_phase4_lap_missing_current_time": len(missing_current),
        "n_residual_missing_delta_previous": missing_prev,
        "n_residual_missing_rolling_mean_3": missing_roll,
        "paired_with_phase4_next_lap_time": len(missing_current) == 0 and len(residual) == len(phase4_lap),
        "rows_per_session": {str(k): v for k, v in sorted(by_uid.items())},
        "rows_per_track": dict(sorted(by_track.items())),
        "feature_columns": list(FEATURE_COLUMNS),
        "forbidden_feature_tokens": list(FORBIDDEN_FEATURE_TOKENS),
        "baseline_imputations": {
            "previous_change_missing_uses_zero": True,
            "mean_reversion_missing_rolling_uses_zero": True,
        },
    }


def evaluate_residual_corpus(snapshots: Sequence[LapSnapshot]) -> dict[str, Any]:
    samples = build_samples(snapshots)
    inventory = residual_inventory(snapshots, samples)
    published = load_published_phase4_lap()
    loro = run_residual_loro(samples)
    agg_n = (loro.get("aggregate") or {}).get("n")
    published_n = published.get("n")
    comparable = bool(published.get("available") and agg_n == published_n)
    payload = {
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "model_version": MODEL_VERSION,
        "candidate_model": CANDIDATE_MODEL,
        "live_scoring_modified": False,
        "promotion_criteria_locked": dict(PROMOTION_CRITERIA),
        "published_phase4_loro_lap": published,
        "paired_comparison_valid": comparable,
        "paired_comparison_note": (
            "Zero-residual reconstructed MAE is naive previous on these residual rows. "
            "absolute_ridge is Phase 4-style absolute Ridge refit on the same residual-valid rows. "
            "Published 789.1 / 851.4 ms may be quoted only when n matches."
            if comparable
            else (
                "Pooled n differs from the published Phase 4 LORO n; quote paired "
                "zero_residual and absolute_ridge on this run, not the stored 789.1 / 851.4 aggregates."
            )
        ),
        "notes": [
            "Leave-one-session-out is the protocol. No row-level random split.",
            "Hyperparameters are the Phase 4 Ridge α=1 / RF / HGB settings. No search on this corpus.",
            "Features are the existing causal FEATURE_COLUMNS at lap L.",
            "This corpus already informed naive-vs-Ridge selection. Results are exploratory.",
            "A promotion pass does not change live scoring.",
        ],
        "dataset": inventory,
        "loro": loro,
        "n_snapshots": len(snapshots),
        "n_samples": len(samples),
    }
    return {"payload": payload, "inventory": inventory, "samples": samples, "loro": loro}


def render_summary_md(payload: dict[str, Any]) -> str:
    loro = payload.get("loro") or {}
    agg = loro.get("aggregate") or {}
    models = agg.get("models") or {}
    promo = loro.get("promotion") or {}
    published = payload.get("published_phase4_loro_lap") or {}
    wins = (loro.get("win_counts") or {}).get("beats_zero_residual_reconstructed") or {}
    inv = payload.get("dataset") or {}

    def mae(name: str, kind: str = "reconstructed") -> str:
        row = ((models.get(name) or {}).get(kind) or {})
        v = row.get("mae")
        return "n/a" if v is None else f"{float(v):.1f}"

    def line(name: str) -> str:
        r = (models.get(name) or {}).get("residual") or {}
        a = (models.get(name) or {}).get("reconstructed") or {}
        w = wins.get(name, 0)
        return (
            f"| `{name}` | {r.get('n', '')} | {_fmt(r.get('mae'))} | {_fmt(r.get('rmse'))} | "
            f"{_fmt(r.get('bias'))} | {_fmt(a.get('mae'))} | {w} |"
        )

    per_race_lines = []
    for fold in loro.get("per_race") or []:
        z = ((fold.get("models") or {}).get("zero_residual") or {}).get("reconstructed", {}).get("mae")
        ridge = ((fold.get("models") or {}).get("ridge") or {}).get("reconstructed", {}).get("mae")
        abs_r = ((fold.get("models") or {}).get("absolute_ridge") or {}).get("reconstructed", {}).get("mae")
        beat = ((fold.get("beats_zero_residual_reconstructed") or {}).get("ridge"))
        per_race_lines.append(
            f"| {fold.get('test_track')} | {fold.get('n')} | {_fmt(z)} | {_fmt(ridge)} | "
            f"{_fmt(abs_r)} | {beat} |"
        )

    eligible = promo.get("eligible_for_independent_validation")
    verdict = (
        "Ridge residual **meets** the locked exploratory promotion criteria. "
        "It is eligible for independent validation on unseen races, **not** live deployment."
        if eligible
        else (
            "Ridge residual **does not meet** the locked exploratory promotion criteria. "
            "Retain naive previous-lap scoring for live PUSH/ATTACK."
        )
    )
    severe = promo.get("severe_degradation_folds") or []
    severe_txt = "None." if not severe else json.dumps(to_jsonable(severe), indent=2)

    return f"""# Residual lap-time experiment — {payload.get("generated_utc")}

Offline only. Live Decision Engine scoring was not modified.

This 20-race corpus already informed Phase 4 naive-vs-Ridge selection.
**These numbers are exploratory, not independent confirmation.**

## Locked promotion criteria

- Candidate: residual `{promo.get("candidate_model")}`
- Reconstructed pooled MAE strictly better than zero residual
- At least {PROMOTION_CRITERIA["min_fold_wins_vs_zero_residual"]} / {PROMOTION_CRITERIA["n_folds_expected"]} folds beat zero residual
- No severe unexplained circuit degradation (MAE ≥ {PROMOTION_CRITERIA["severe_degradation_ratio"]}× zero residual **and** excess ≥ {PROMOTION_CRITERIA["severe_degradation_min_excess_mae_ms"]} ms)
- No future-information leakage
- No live scoring change
- A pass does **not** deploy live

## Dataset

- Sessions: {inv.get("n_sessions")}
- Residual-evaluated samples: {inv.get("n_residual_rows")}
- Phase 4 `next_lap_time_ms` rows: {inv.get("n_phase4_next_lap_time")}
- Paired with Phase 4 lap-time filter: {inv.get("paired_with_phase4_next_lap_time")}
- LORO folds: {loro.get("n_folds")}

## Pooled LORO

Zero residual reconstructed MAE **is** naive previous on these rows.

| model | n | residual MAE | residual RMSE | residual bias | reconstructed MAE | folds beating zero residual |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
{chr(10).join(line(n) for n in ALL_MODEL_NAMES)}

Published full-corpus Phase 4 LORO (n={published.get("n")}): naive previous MAE { _fmt(published.get("naive_previous_mae_ms")) } ms; absolute Ridge MAE { _fmt(published.get("ridge_mae_ms")) } ms.

Paired comparison with those published aggregates is valid: **{payload.get("paired_comparison_valid")}**.

This-run zero residual reconstructed MAE: **{mae("zero_residual")} ms**.  
This-run residual Ridge reconstructed MAE: **{mae("ridge")} ms**.  
This-run paired absolute Ridge MAE: **{mae("absolute_ridge")} ms**.

## Per race (reconstructed MAE, ms)

| track | n | zero residual | residual ridge | absolute ridge | ridge beats zero |
| --- | ---: | ---: | ---: | ---: | --- |
{chr(10).join(per_race_lines) if per_race_lines else "(none)"}

## Promotion verdict

{verdict}

- Reconstructed MAE strictly better: {promo.get("reconstructed_mae_strictly_better")}
- Fold-win rule passed: {promo.get("fold_win_rule_passed")} ({promo.get("fold_wins_vs_zero_residual")} wins, n_folds={promo.get("n_folds")})
- No severe degradation: {promo.get("no_severe_degradation")}
- Eligible for independent validation: {promo.get("eligible_for_independent_validation")}
- Eligible for live deployment: {promo.get("eligible_for_live_deployment")}

Severe folds:

{severe_txt}

## Recommendation

{"Proceed to independent residual validation on unseen races. Do not change live scoring yet." if eligible else "Retain naive live scoring. Do not start residual live wiring."}
"""


def _fmt(v: Any, nd: int = 1) -> str:
    if v is None:
        return "n/a"
    try:
        return f"{float(v):.{nd}f}"
    except (TypeError, ValueError):
        return str(v)


def write_residual_eval_dir(directory: Path, payload: dict[str, Any], inventory: dict[str, Any]) -> Path:
    """Isolated writer. Never touches models/phase4/metrics.json or the Phase 4 pickle."""
    if directory.resolve() == (models_dir()).resolve():
        raise AssertionError("refusing to write residual eval into models/phase4 root")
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
                    "model_version": MODEL_VERSION,
                    "candidate_model": CANDIDATE_MODEL,
                    "output_dir": str(directory),
                    "preserved_original_metrics": str(models_dir() / "metrics.json"),
                    "preserved_full_corpus_eval": str(PUBLISHED_PHASE4_METRICS),
                    "live_scoring_modified": False,
                    "promotion_criteria_locked_before_results": dict(PROMOTION_CRITERIA),
                    "protocol": "leave_one_race_out",
                    "hyperparameters": "Phase 4 Ridge α=1, RF, HGB — no search",
                    "corpus_is_exploratory": True,
                    "n_snapshots": payload.get("n_snapshots"),
                    "n_residual_rows": inventory.get("n_residual_rows"),
                    "loro_n_folds": (payload.get("loro") or {}).get("n_folds"),
                }
            ),
            indent=2,
        ),
        encoding="utf-8",
    )
    (directory / "SUMMARY.md").write_text(render_summary_md(payload), encoding="utf-8")
    return directory


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="PHASE 4 residual lap-time experiment (offline, read-only DB).")
    p.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Isolated metrics/dataset/manifest/SUMMARY. Does not touch models/phase4/metrics.json.",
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
    logger.info("loaded %s snapshots; residual LORO", len(snaps))
    result = evaluate_residual_corpus(snaps)
    payload = result["payload"]
    promo = (payload.get("loro") or {}).get("promotion") or {}
    agg = (payload.get("loro") or {}).get("aggregate") or {}
    models = agg.get("models") or {}
    print(
        json.dumps(
            to_jsonable(
                {
                    "n_folds": (payload.get("loro") or {}).get("n_folds"),
                    "n": agg.get("n"),
                    "zero_residual_reconstructed_mae": (models.get("zero_residual") or {}).get("reconstructed", {}).get("mae"),
                    "ridge_reconstructed_mae": (models.get("ridge") or {}).get("reconstructed", {}).get("mae"),
                    "absolute_ridge_mae": (models.get("absolute_ridge") or {}).get("reconstructed", {}).get("mae"),
                    "promotion": {
                        "eligible_for_independent_validation": promo.get("eligible_for_independent_validation"),
                        "reconstructed_mae_strictly_better": promo.get("reconstructed_mae_strictly_better"),
                        "fold_wins_vs_zero_residual": promo.get("fold_wins_vs_zero_residual"),
                        "no_severe_degradation": promo.get("no_severe_degradation"),
                    },
                }
            ),
            indent=2,
        )
    )
    path = write_residual_eval_dir(Path(args.output_dir), payload, result["inventory"])
    logger.info("wrote isolated residual evaluation to %s", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
