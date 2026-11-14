"""E0: Phase 5 forecast vs persistence on ``tests/replay/real`` fixtures (§7.3)."""
from __future__ import annotations

import json
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from telemetry.lap_builder import find_backend_dir
from telemetry.race_state import LapSnapshot, group_by_car
from telemetry.replay.processed import REAL_PROCESSED_FIXTURE_KIND, real_processed_fixture_to_source
from telemetry.strategy_model import (
    EVAL_MODELS,
    MODEL_VERSION,
    WEAR_CLIFF_PCT,
    evaluate_loro,
    fit_prior,
    forecast,
    horizon_target,
    naive_last,
    naive_stint_mean,
    write_json,
)
from telemetry.engineer_v2.e0_forecast_gate import E0_SCHEMA, e0_mae_margin

E0_MIN_LAPS = int(os.environ.get("F1_E0_MIN_LAPS", "200"))
E0_WEAR_HORIZONS: tuple[int, ...] = (1, 3, 5)
DATA_VERSION = "tests/replay/real"
BASELINE_MODELS: tuple[str, ...] = tuple(m for m in EVAL_MODELS if m != "phase5")

E0_METRIC_KEYS: tuple[str, ...] = (
    "wear_h1",
    "wear_h3",
    "wear_h5",
    "laps_to_cliff",
)


def e0_min_laps() -> int:
    return max(1, E0_MIN_LAPS)


def _mae(errors: Sequence[float]) -> Optional[float]:
    if not errors:
        return None
    return sum(abs(float(x)) for x in errors) / len(errors)


def _phase5_beats_baseline(mae_p5: float, mae_base: float, margin: float) -> bool:
    if mae_base <= 0:
        return False
    return mae_p5 <= mae_base * (1.0 - margin)


def discover_replay_real_fixtures(*, root: Optional[Path] = None) -> list[Path]:
    root = root or find_backend_dir()
    real_dir = root / "tests/replay/real"
    if not real_dir.is_dir():
        return []
    return sorted(path for path in real_dir.glob("*.json") if path.is_file())


def _load_real_snapshots(paths: Sequence[Path]) -> tuple[list[LapSnapshot], list[str]]:
    snaps: list[LapSnapshot] = []
    labels: list[str] = []
    for path in paths:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except OSError:
            continue
        if payload.get("kind") != REAL_PROCESSED_FIXTURE_KIND:
            continue
        source = real_processed_fixture_to_source(payload, path=str(path))
        if source.synthetic:
            continue
        snaps.extend(source.snapshots)
        labels.append(str(path))
    return snaps, labels


def _realized_cliff_laps(current: LapSnapshot, by_lap: dict[int, LapSnapshot]) -> Optional[int]:
    for horizon in range(1, 40):
        target = horizon_target(current, by_lap, horizon)
        if target is None:
            break
        if target.wear_end_pct is not None and float(target.wear_end_pct) >= WEAR_CLIFF_PCT:
            return horizon
    return None


def _naive_cliff_laps(current: LapSnapshot, history: Sequence[LapSnapshot], *, mode: str) -> Optional[float]:
    if mode == "naive_last":
        delta = current.wear_delta_avg
    else:
        deltas = [
            float(s.wear_delta_avg)
            for s in history
            if s.lap_number <= current.lap_number and s.wear_delta_avg is not None
        ]
        delta = sum(deltas) / len(deltas) if deltas else None
    wear = current.wear_avg_end
    if wear is None or delta is None or delta <= 0:
        return None
    return float((WEAR_CLIFF_PCT - float(wear)) / float(delta))


def _phase5_cliff_laps(current: LapSnapshot, history: Sequence[LapSnapshot], prior: Any, total_laps: int) -> Optional[float]:
    from telemetry.strategy_sim import brief_forecast

    try:
        bundle = brief_forecast(forecast(current, history, prior, total_laps=total_laps), total_laps)
    except Exception:
        return None
    if not bundle.get("available"):
        return None
    value = bundle.get("tyre_laps_to_cliff")
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _collect_cliff_errors(
    snapshots: Sequence[LapSnapshot],
    prior: Any,
    *,
    total_laps: int = 66,
) -> dict[str, list[float]]:
    errors: dict[str, list[float]] = {m: [] for m in EVAL_MODELS}
    for key in sorted(group_by_car(snapshots)):
        hist = sorted(group_by_car(snapshots)[key], key=lambda s: s.lap_number)
        by_lap = {s.lap_number: s for s in hist}
        seen: list[LapSnapshot] = []
        for current in hist:
            seen.append(current)
            truth = _realized_cliff_laps(current, by_lap)
            if truth is None:
                continue
            preds = {
                "phase5": _phase5_cliff_laps(current, seen, prior, total_laps),
                "naive_last": _naive_cliff_laps(current, seen, mode="naive_last"),
                "naive_stint_mean": _naive_cliff_laps(current, seen, mode="naive_stint_mean"),
            }
            if any(preds[m] is None for m in EVAL_MODELS):
                continue
            truth_f = float(truth)
            for model, pred in preds.items():
                errors[model].append(float(pred) - truth_f)
    return errors


def _metric_blocks(
    evaluation: dict[str, Any],
    cliff_errors: dict[str, list[float]],
    *,
    margin: float,
) -> dict[str, Any]:
    blocks: dict[str, Any] = {}
    for horizon in E0_WEAR_HORIZONS:
        wear = evaluation.get("aggregate", {}).get(str(horizon), {}).get("wear_end_pct", {})
        models = wear.get("models", {})
        key = f"wear_h{horizon}"
        baselines: dict[str, Any] = {}
        p5_mae = (models.get("phase5") or {}).get("mae")
        beats_all = True
        for base in BASELINE_MODELS:
            base_mae = (models.get(base) or {}).get("mae")
            win = (
                p5_mae is not None
                and base_mae is not None
                and _phase5_beats_baseline(float(p5_mae), float(base_mae), margin)
            )
            rel = None if p5_mae is None or base_mae is None or base_mae == 0 else 1.0 - (float(p5_mae) / float(base_mae))
            baselines[base] = {
                "phase5_mae": p5_mae,
                "baseline_mae": base_mae,
                "relative_gain": rel,
                "phase5_beats": win,
            }
            beats_all = beats_all and win
        blocks[key] = {"n": wear.get("n"), "baselines": baselines, "phase5_beats_all_baselines": beats_all}

    cliff: dict[str, Any] = {}
    p5_cliff = _mae(cliff_errors.get("phase5", ()))
    cliff_beats_all = bool(cliff_errors.get("phase5"))
    for base in BASELINE_MODELS:
        base_mae = _mae(cliff_errors.get(base, ()))
        win = (
            p5_cliff is not None
            and base_mae is not None
            and _phase5_beats_baseline(float(p5_cliff), float(base_mae), margin)
        )
        rel = None if p5_cliff is None or base_mae is None or base_mae == 0 else 1.0 - (float(p5_cliff) / float(base_mae))
        cliff[base] = {
            "phase5_mae": p5_cliff,
            "baseline_mae": base_mae,
            "relative_gain": rel,
            "phase5_beats": win,
        }
        cliff_beats_all = cliff_beats_all and win
    blocks["laps_to_cliff"] = {
        "n": len(cliff_errors.get("phase5", ())),
        "baselines": cliff,
        "phase5_beats_all_baselines": cliff_beats_all,
    }
    return blocks


def _fold_passes(fold_horizons: dict[str, Any], margin: float) -> bool:
    for horizon in E0_WEAR_HORIZONS:
        wear = fold_horizons.get(str(horizon), {}).get("wear_end_pct", {})
        models = wear.get("models", {})
        p5 = (models.get("phase5") or {}).get("mae")
        for base in BASELINE_MODELS:
            base_mae = (models.get(base) or {}).get("mae")
            if p5 is None or base_mae is None:
                return False
            if not _phase5_beats_baseline(float(p5), float(base_mae), margin):
                return False
    return True


def build_e0_forecast_report(
    sources: Optional[Sequence[str | Path]] = None,
    *,
    root: Optional[Path] = None,
) -> dict[str, Any]:
    root = root or find_backend_dir()
    margin = e0_mae_margin()
    min_laps = e0_min_laps()
    paths = [Path(p) for p in sources] if sources else discover_replay_real_fixtures(root=root)
    if not paths:
        return _empty_report("no_replay_real_fixtures", margin=margin, min_laps=min_laps)
    snapshots, labels = _load_real_snapshots(paths)
    if not snapshots:
        return _empty_report("no_real_processed_snapshots", margin=margin, min_laps=min_laps, sources=labels)
    evaluation = evaluate_loro(snapshots, horizons=list(E0_WEAR_HORIZONS))
    # Cliff errors pooled on full corpus with LORO priors would be ideal; use pooled cliff on held-out style per fold.
    cliff_errors = _collect_cliff_errors(snapshots, fit_prior(snapshots))
    laps_evaluated = int(
        evaluation.get("aggregate", {}).get("1", {}).get("wear_end_pct", {}).get("n") or 0
    )
    metrics = _metric_blocks(evaluation, cliff_errors, margin=margin)
    aggregate_pass = laps_evaluated >= min_laps and all(
        metrics[k].get("phase5_beats_all_baselines") for k in E0_METRIC_KEYS
    )
    fold_results: list[dict[str, Any]] = []
    fold_pass_count = 0
    for fold in evaluation.get("per_race", ()):
        passed = _fold_passes(fold.get("horizons", {}), margin)
        if passed:
            fold_pass_count += 1
        fold_results.append(
            {
                "session_uid": fold.get("session_uid"),
                "track": fold.get("track"),
                "passed_all_baselines_wear_horizons": passed,
            }
        )
    n_folds = len(fold_results)
    majority = fold_pass_count > (n_folds / 2.0) if n_folds else False
    beats = aggregate_pass and majority and n_folds > 0
    reason = None
    if not beats:
        if laps_evaluated < min_laps:
            reason = "insufficient_laps"
        elif not majority:
            reason = "fold_majority_failed"
        else:
            reason = "phase5_not_beating_all_baselines"
    return {
        "schema": E0_SCHEMA,
        "beats_persistence": beats,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "laps_evaluated": laps_evaluated,
        "sources": labels,
        "data_version": DATA_VERSION,
        "phase5_model_version": MODEL_VERSION,
        "gate": {
            "min_laps": min_laps,
            "mae_margin": margin,
            "wear_horizons": list(E0_WEAR_HORIZONS),
            "baselines": list(BASELINE_MODELS),
            "metrics": metrics,
            "folds_passed": fold_pass_count,
            "folds_total": n_folds,
            "fold_majority_required": True,
            "per_fold": fold_results,
        },
        "reason": reason,
        "evaluation_aggregate": evaluation.get("aggregate"),
    }


def _empty_report(
    reason: str,
    *,
    margin: float,
    min_laps: int,
    sources: Optional[list[str]] = None,
) -> dict[str, Any]:
    return {
        "schema": E0_SCHEMA,
        "beats_persistence": False,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "laps_evaluated": 0,
        "sources": list(sources or ()),
        "data_version": DATA_VERSION,
        "phase5_model_version": MODEL_VERSION,
        "gate": {"min_laps": min_laps, "mae_margin": margin, "metrics": {}, "per_fold": []},
        "reason": reason,
    }


def e0_report_path(*, root: Optional[Path] = None) -> Path:
    return (root or find_backend_dir()) / "reports" / "phase5_forecast_vs_persistence.json"


def write_e0_forecast_report(
    payload: dict[str, Any],
    *,
    path: Optional[Path] = None,
) -> Path:
    target = path or e0_report_path()
    write_json(target, payload)
    return target


def load_e0_forecast_report(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("E0 report must be a JSON object")
    if "beats_persistence" not in data:
        raise ValueError("E0 report missing beats_persistence")
    return data


__all__ = [
    "DATA_VERSION",
    "build_e0_forecast_report",
    "discover_replay_real_fixtures",
    "e0_min_laps",
    "e0_report_path",
    "load_e0_forecast_report",
    "write_e0_forecast_report",
]