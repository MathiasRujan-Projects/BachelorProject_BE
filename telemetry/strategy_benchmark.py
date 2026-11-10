"""
PHASE 5 strategy benchmark (evaluation only).

Compares four engineer models already stored in the pit-window replay:

  A  base            phase5_v2 future-stint estimates
  B  base_fpr        phase5_v2 + fp1 OLS fresh-pace reference (learned step off)
  C  base_ns1        ns1 next-stint slope
  D  base_ns1_fpr    ns1 + fp1 OLS reference

and two pit-window policies (cheapest-now vs a chronological calibration
matched to that engineer model). Also measures within-stint residual
variation and causal 1/3/5-lap average-pace error.

Does not promote models, does not write ``active.json``, does not change
live strategy code, and does not write the database.

CLI (from the Backend directory)::

    python -m telemetry.strategy_benchmark
    python -m telemetry.strategy_benchmark --skip-db
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

import numpy as np

from telemetry.ml_models import to_jsonable
from telemetry.pit_window import Calibration, decide, load_active
from telemetry.pit_window_study import (
    ENGINEER_MODELS,
    _curves,
    chronological,
    common_earliest,
    evaluate_policy,
    paired,
    prediction_errors,
)
from telemetry.strategy_model import (
    FUEL_EFFECT_MS_PER_KG,
    MODEL_VERSION,
    build_state,
    clean_stint_laps,
    corrected_time_ms,
    evaluate_loro,
    find_backend_dir,
    fit_prior,
    horizon_target,
    ols_slope,
    predicted_lap_ms,
    rollout,
    write_json,
)

logger = logging.getLogger("telemetry.strategy_benchmark")

BENCHMARK_NAME = "strategy_benchmark_2026-11-10"
BOOTSTRAP_SEED = 0
SMOOTH_HORIZONS = (1, 3, 5)
MIN_RESIDUAL_LAPS = 4
ANOMALY_MAD_K = 3.0
TYPICAL_NEXT_STINT_LAPS = 18

# A–D only. fp1_learned is excluded by design.
VARIANTS: dict[str, dict[str, str]] = {
    "A": {"key": "base", "engineer_model": ENGINEER_MODELS["base"], "label": "phase5_v2"},
    "B": {"key": "base_fpr", "engineer_model": ENGINEER_MODELS["base_fpr"], "label": "phase5_v2 + fp1 OLS reference"},
    "C": {"key": "base_ns1", "engineer_model": ENGINEER_MODELS["base_ns1"], "label": "ns1 slope"},
    "D": {"key": "base_ns1_fpr", "engineer_model": ENGINEER_MODELS["base_ns1_fpr"], "label": "ns1 + fp1 OLS reference"},
}
VARIANT_KEYS: tuple[str, ...] = tuple(v["key"] for v in VARIANTS.values())

PRODUCTION_PATHS: tuple[str, ...] = (
    "models/phase6/pit_window/active.json",
    "models/phase6/pit_window/v1/calibration.json",
    "models/phase6/pit_loss/active.json",
    "telemetry/live_race_engineer.py",
    "telemetry/decision_engine.py",
    "telemetry/strategy_sim.py",
    "telemetry/strategy_model.py",
    "telemetry/pit_window.py",
    "telemetry/next_stint.py",
    "telemetry/fresh_pace.py",
)

JUDGE_LIMITS = (
    "The OLS judge prices alternative first-stop laps with the tyre behaviour "
    "the race then showed. It is not a counterfactual race: traffic, opponents, "
    "safety-car timing, driver response on a different stint, and unobserved "
    "spare-set performance are not reproduced. Judge-priced regret is a "
    "simulation metric, not measured real-world race-time improvement. The "
    "driver's actual in-lap is never used as the correct strategy label."
)


def output_dir(root: Optional[Path] = None) -> Path:
    return (root or find_backend_dir()) / "models" / "phase6" / BENCHMARK_NAME


def replay_path(root: Optional[Path] = None) -> Path:
    return (root or find_backend_dir()) / "models" / "phase6" / "pit_window" / "replay.json"


def load_replay(path: Optional[Path] = None) -> dict[str, Any]:
    p = path or replay_path()
    raw = json.loads(p.read_text(encoding="utf-8"))
    if "races" not in raw:
        raise ValueError(f"{p} has no races")
    return raw


def sha256_file(path: Path) -> Optional[str]:
    if not path.exists():
        return None
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def production_fingerprint(root: Optional[Path] = None) -> dict[str, Optional[str]]:
    base = root or find_backend_dir()
    return {rel: sha256_file(base / rel) for rel in PRODUCTION_PATHS}


def _stats(xs: Sequence[float]) -> dict[str, Any]:
    a = np.asarray(list(xs), dtype=float)
    if a.size == 0:
        return {"n": 0, "mean": None, "median": None, "sd": None, "mad": None, "p90_abs": None}
    med = float(np.median(a))
    mad = float(np.median(np.abs(a - med)))
    return {
        "n": int(a.size),
        "mean": float(np.mean(a)),
        "median": med,
        "sd": float(np.std(a, ddof=1)) if a.size > 1 else 0.0,
        "mad": mad,
        "mae": float(np.mean(np.abs(a))),
        "p90_abs": float(np.quantile(np.abs(a), 0.9)),
        "robust_sd": 1.4826 * mad,
    }


def _r(v: Optional[float], nd: int = 2) -> Optional[float]:
    return None if v is None else round(float(v), nd)


def dataset_counts(races: Sequence[dict[str, Any]], root: Optional[Path] = None) -> dict[str, Any]:
    n_stints = sum(len(r["stints"]) for r in races)
    n_laps = sum(len(st["laps"]) for r in races for st in r["stints"])
    tracks = sorted({r["track"] for r in races})
    compounds: dict[str, int] = defaultdict(int)
    for r in races:
        for st in r["stints"]:
            compounds[str(st.get("compound_from"))] += 1
            compounds[str(st.get("compound_to"))] += 1
    ns_path = (root or find_backend_dir()) / "models" / "phase6" / "next_stint" / "dataset.json"
    ns_rows = json.loads(ns_path.read_text(encoding="utf-8"))["rows"] if ns_path.exists() else []
    ns_tracks = sorted({row["track"] for row in ns_rows})
    ns_sessions = sorted({str(row["session_uid"]) for row in ns_rows})
    return {
        "replay_races": len(races),
        "replay_stints": n_stints,
        "replay_decision_laps": n_laps,
        "replay_tracks": tracks,
        "replay_session_uids": [str(r["session_uid"]) for r in sorted(races, key=lambda x: x["race_index"])],
        "compound_codes_in_replay_stops": dict(compounds),
        "next_stint_transitions": len(ns_rows),
        "next_stint_sessions": len(ns_sessions),
        "next_stint_tracks": ns_tracks,
        "note": (
            "Replay stints are measured dry stops with pit_loss status ok and a "
            "fitted next stint (early_stop / pit_window_study). That is a subset "
            "of next_stint dataset transitions."
        ),
    }


# --------------------------------------------------------------------------- strategy policies


def chrono_for(races: Sequence[dict[str, Any]], key: str, judge: str = "judge"):
    """Calibration from strictly earlier races; None if that set has no threshold."""
    return chronological(races, key, judge)


def calibration_coverage(
    races: Sequence[dict[str, Any]],
    keys: Sequence[str],
    judge: str = "judge",
) -> dict[str, Any]:
    """Races where every key has a valid chronological calibration (no fallback)."""
    chronos = {k: chrono_for(races, k, judge) for k in keys}
    eligible: list[dict[str, Any]] = []
    unavailable: list[dict[str, Any]] = []
    per_key: dict[str, list[str]] = {k: [] for k in keys}
    for race in sorted(races, key=lambda r: r["race_index"]):
        missing = [k for k in keys if chronos[k](race) is None]
        row = {
            "session_uid": str(race["session_uid"]),
            "race_index": race["race_index"],
            "track": race["track"],
            "missing_keys": missing,
        }
        if missing:
            unavailable.append(row)
        else:
            eligible.append(race)
        for k in keys:
            if k not in missing:
                per_key[k].append(str(race["session_uid"]))
    return {
        "chronos": chronos,
        "eligible_races": eligible,
        "unavailable": unavailable,
        "n_eligible": len(eligible),
        "n_unavailable": len(unavailable),
        "eligible_uids": [str(r["session_uid"]) for r in eligible],
        "per_key_calibrated_uids": per_key,
    }


def paired_extended(a: dict[str, Any], b: dict[str, Any], seed: int = BOOTSTRAP_SEED) -> dict[str, Any]:
    """Regret of b minus a (negative = b better). Race-clustered bootstrap."""
    core = paired(a, b, n_boot=4000, seed=seed)
    diffs = [
        y["regret_s"] - x["regret_s"]
        for x, y in zip(a["per_stint"], b["per_stint"])
        if x["regret_s"] is not None and y["regret_s"] is not None
    ]
    st = _stats(diffs)
    return {
        **core,
        "mean_diff_s": _r(st["mean"]),
        "median_diff_s": _r(st["median"]),
        "sd_diff_s": _r(st["sd"]),
        "direction": (
            "b_better"
            if (st["mean"] or 0) < -0.005
            else "a_better"
            if (st["mean"] or 0) > 0.005
            else "tie"
        ),
        "note": "Differences are per stint; bootstrap resamples races because laps in a race are not independent.",
    }


def call_trace(
    races: Sequence[dict[str, Any]],
    cal_for: Callable[[dict[str, Any]], Optional[Calibration]],
    key: str,
    judge: str = "judge",
    *,
    hysteresis: bool = True,
) -> list[dict[str, Any]]:
    """Per-stint BOX/STAY sequence, window width, flicker. Optional live-like hysteresis."""
    out: list[dict[str, Any]] = []
    for race in races:
        total = race["total_laps"]
        cal = cal_for(race)
        for st in race["stints"]:
            prev: Optional[str] = None
            calls: list[str] = []
            widths: list[int] = []
            n_invalid = 0
            n_box = 0
            pred_remaining: list[float] = []
            for lap in st["laps"]:
                base, _jc = _curves(lap, key, judge)
                if not base:
                    n_invalid += 1
                decision = decide(base, lap["lap"], total, cal, previous_call=prev if hysteresis else None)
                prev = decision["call"]
                calls.append(decision["call"])
                if decision["call"] == "BOX":
                    n_box += 1
                window = decision.get("window")
                if window:
                    widths.append(int(window["last_lap"]) - int(window["first_lap"]) + 1)
                if base:
                    pred_remaining.append(float(min(base.values())))
            flips = sum(1 for a, b in zip(calls, calls[1:]) if a != b)
            out.append(
                {
                    "session_uid": str(race["session_uid"]),
                    "track": race["track"],
                    "in_lap": st["in_lap"],
                    "compound_from": st.get("compound_from"),
                    "compound_to": st.get("compound_to"),
                    "n_decision_laps": len(calls),
                    "box_calls": n_box,
                    "stay_out_calls": len(calls) - n_box,
                    "flicker_flips": flips,
                    "oscillated": flips >= 2,
                    "median_window_width_laps": None if not widths else _r(float(np.median(widths)), 1),
                    "mean_window_width_laps": None if not widths else _r(float(np.mean(widths)), 1),
                    "window_width_sd_laps": None if len(widths) < 2 else _r(float(np.std(widths, ddof=1)), 2),
                    "invalid_plans": n_invalid,
                    "predicted_remaining_best_ms_median": None
                    if not pred_remaining
                    else _r(float(np.median(pred_remaining)), 0),
                    "engineer_selected_compound": None,
                    "hysteresis": hysteresis,
                }
            )
    return out


def merge_traces(result: dict[str, Any], traces: Sequence[dict[str, Any]]) -> dict[str, Any]:
    by = {(t["session_uid"], t["in_lap"]): t for t in traces}
    merged = []
    for row in result["per_stint"]:
        extra = by.get((row["session_uid"], row["in_lap"]), {})
        merged.append({**row, **{k: v for k, v in extra.items() if k not in row}})
    out = dict(result)
    out["per_stint"] = merged
    flips = [t["flicker_flips"] for t in traces]
    osc = sum(1 for t in traces if t["oscillated"])
    invalid = sum(t["invalid_plans"] for t in traces)
    widths = [t["median_window_width_laps"] for t in traces if t.get("median_window_width_laps") is not None]
    out["flicker_flips_total"] = int(sum(flips))
    out["stints_with_oscillation"] = osc
    out["invalid_plans"] = invalid
    out["median_window_width_laps"] = None if not widths else _r(float(np.median(widths)), 1)
    remaining = [t.get("predicted_remaining_best_ms_median") for t in traces if t.get("predicted_remaining_best_ms_median") is not None]
    out["predicted_remaining_best_ms_median"] = None if not remaining else _r(float(np.median(remaining)), 0)
    out["stay_out_calls"] = int(out["n_decision_laps"] - out["box_calls"])
    return out


def evaluate_uncalibrated(
    races: Sequence[dict[str, Any]], judge: str = "judge"
) -> dict[str, dict[str, Any]]:
    raw = {vid: evaluate_policy(races, lambda r: None, key=VARIANTS[vid]["key"], judge=judge) for vid in VARIANTS}
    earliest = common_earliest(list(raw.values()))
    out: dict[str, dict[str, Any]] = {}
    for vid, spec in VARIANTS.items():
        res = evaluate_policy(races, lambda r: None, earliest, spec["key"], judge)
        traces = call_trace(races, lambda r: None, spec["key"], judge, hysteresis=True)
        traces_raw = call_trace(races, lambda r: None, spec["key"], judge, hysteresis=False)
        packed = merge_traces(res, traces)
        packed["flicker_flips_total_no_hysteresis"] = int(sum(t["flicker_flips"] for t in traces_raw))
        packed["policy"] = "uncalibrated_cheapest_now"
        packed["engineer_model"] = spec["engineer_model"]
        packed["calibration"] = None
        out[vid] = packed
    return out


def evaluate_calibrated_matched(
    races: Sequence[dict[str, Any]], judge: str = "judge"
) -> dict[str, Any]:
    cov = calibration_coverage(races, VARIANT_KEYS, judge)
    eligible = cov["eligible_races"]
    chronos = cov["chronos"]
    if not eligible:
        return {
            "available": False,
            "reason": "no race had a valid chronological calibration for every A–D model",
            "coverage": {k: v for k, v in cov.items() if k != "chronos" and k != "eligible_races"},
            "policies": {},
        }
    raw = {
        vid: evaluate_policy(eligible, chronos[spec["key"]], key=spec["key"], judge=judge)
        for vid, spec in VARIANTS.items()
    }
    earliest = common_earliest(list(raw.values()))
    policies: dict[str, dict[str, Any]] = {}
    thresholds: dict[str, list[Optional[float]]] = {}
    for vid, spec in VARIANTS.items():
        key = spec["key"]
        res = evaluate_policy(eligible, chronos[key], earliest, key, judge)
        traces = call_trace(eligible, chronos[key], key, judge, hysteresis=True)
        packed = merge_traces(res, traces)
        packed["policy"] = "calibrated_chrono_matched"
        packed["engineer_model"] = spec["engineer_model"]
        packed["calibration"] = "chronological_earlier_races_only"
        packed["n_races_in_matched_set"] = len(eligible)
        policies[vid] = packed
        thresholds[vid] = [
            None if chronos[key](r) is None else _r(chronos[key](r).box_threshold_ms / 1000.0, 2)  # type: ignore[union-attr]
            for r in sorted(eligible, key=lambda x: x["race_index"])
        ]
    return {
        "available": True,
        "coverage": {k: v for k, v in cov.items() if k != "chronos" and k != "eligible_races"},
        "thresholds_s": thresholds,
        "policies": policies,
        "note": (
            "Each calibration is fitted on strictly earlier replay races for that "
            "engineer key. Races whose earlier set cannot produce a box threshold "
            "are excluded rather than falling back to cheapest-now or the live v1 file."
        ),
    }


def evaluate_production_v1_leaky(races: Sequence[dict[str, Any]], judge: str = "judge") -> dict[str, Any]:
    """Live artifact on variant A only. Trained on the whole corpus, including the evaluated race."""
    cal = load_active()
    if cal is None:
        return {"available": False, "reason": "no active pit-window calibration"}
    identity = cal.engineer_model
    if identity not in (None, "phase5_v2"):
        return {
            "available": False,
            "reason": f"active calibration engineer_model={identity!r} is not phase5_v2; not applied",
        }

    def cal_for(_race: dict[str, Any]) -> Calibration:
        return cal

    res = evaluate_policy(races, cal_for, key="base", judge=judge)
    traces = call_trace(races, cal_for, "base", judge, hysteresis=True)
    packed = merge_traces(res, traces)
    packed["policy"] = "production_v1_leaky"
    packed["engineer_model"] = "phase5_v2"
    packed["calibration_version"] = cal.version
    packed["box_threshold_s"] = _r((cal.box_threshold_ms or 0) / 1000.0, 2)
    packed["train_session_uids"] = list(cal.train_session_uids)
    packed["leakage"] = True
    packed["note"] = (
        "Diagnostic of the promoted v1 file. The threshold was fitted on all "
        "replayed races, so the evaluated race is in the training set. Not a "
        "held-out comparison and never applied to ns1/fp1."
    )
    return packed


def per_stint_table(
    uncal: dict[str, dict[str, Any]],
    matched: dict[str, Any],
    production: dict[str, Any],
) -> list[dict[str, Any]]:
    index: dict[tuple[str, int], dict[str, Any]] = {}

    def slot(row: dict[str, Any], name: str) -> None:
        k = (str(row["session_uid"]), int(row["in_lap"]))
        slot_row = index.setdefault(
            k,
            {
                "session_uid": str(row["session_uid"]),
                "track": row.get("track"),
                "in_lap": row["in_lap"],
                "compound_from": row.get("compound_from"),
                "compound_to": row.get("compound_to"),
                "judge_best_lap": row.get("judge_best_lap"),
                "policies": {},
            },
        )
        slot_row["policies"][name] = {
            "first_box_call": row.get("first_box_call"),
            "policy_stop": row.get("policy_stop"),
            "regret_s": row.get("regret_s"),
            "censored": row.get("censored"),
            "calibrated": row.get("calibrated"),
            "flicker_flips": row.get("flicker_flips"),
            "oscillated": row.get("oscillated"),
            "median_window_width_laps": row.get("median_window_width_laps"),
            "invalid_plans": row.get("invalid_plans"),
            "stop_minus_actual": row.get("stop_minus_actual"),
            "predicted_remaining_best_ms_median": row.get("predicted_remaining_best_ms_median"),
        }

    for vid, res in uncal.items():
        for row in res["per_stint"]:
            slot(row, f"{vid}_uncalibrated")
    if matched.get("available"):
        for vid, res in matched["policies"].items():
            for row in res["per_stint"]:
                slot(row, f"{vid}_calibrated_matched")
    if production.get("available") is not False and production.get("per_stint"):
        for row in production["per_stint"]:
            slot(row, "A_production_v1_leaky")
    return [index[k] for k in sorted(index, key=lambda x: (x[0], x[1]))]


# --------------------------------------------------------------------------- driver variability and causal pace


def player_histories(snapshots: Sequence[Any]) -> list[tuple[Any, Any, list[Any]]]:
    """One car per session, same rule as early_stop_study / pit_window_study jobs."""
    from telemetry.race_state import group_by_car

    cars = group_by_car(snapshots)
    by_session: dict[Any, list[tuple[Any, list[Any]]]] = defaultdict(list)
    for (uid, vid), laps in cars.items():
        by_session[uid].append((vid, list(laps)))
    out = []
    for uid, items in sorted(by_session.items(), key=lambda kv: str(kv[0])):
        vid, laps = sorted(items, key=lambda it: it[0])[0]
        out.append((uid, vid, sorted(laps, key=lambda s: s.lap_number)))
    return out


def stint_ols_residuals(hist: Sequence[Any]) -> list[dict[str, Any]]:
    """In-sample residuals around fuel-corrected OLS pace vs tyre age.

    Fitted on the same clean laps that are scored, so the dispersion is
    optimistic (the trend absorbs part of the noise). Causal one-step errors
    are the honest prediction residuals.
    """
    from telemetry.feature_validator import compound_name
    from telemetry.race_state import is_green_lap

    rows: list[dict[str, Any]] = []
    stint_ids = sorted({s.stint_id for s in hist if s.stint_id is not None})
    for sid in stint_ids:
        members = [s for s in hist if s.stint_id == sid]
        last = max(members, key=lambda s: s.lap_number)
        clean = clean_stint_laps(hist, last)
        if len(clean) < MIN_RESIDUAL_LAPS:
            continue
        ages = [float(s.tyre_age_at_start) for s in clean]
        y = [float(corrected_time_ms(s)) for s in clean]  # type: ignore[arg-type]
        slope = ols_slope(ages, y)
        if slope is None:
            continue
        intercept = float(np.mean(y) - slope * float(np.mean(ages)))
        resid = [yi - (intercept + slope * ai) for yi, ai in zip(y, ages)]
        st = _stats(resid)
        code = last.compound_at_start
        rows.append(
            {
                "session_uid": str(last.session_uid),
                "track": last.track,
                "stint_id": int(sid),
                "compound": None if code is None else int(code),
                "compound_name": compound_name(code),
                "n_clean": len(clean),
                "n_green": sum(1 for s in members if is_green_lap(s)),
                "n_stint_laps": len(members),
                "slope_ms": round(float(slope), 2),
                "intercept_ms": round(intercept, 1),
                "residual_sd_ms": _r(st["sd"], 1),
                "residual_mad_ms": _r(st["mad"], 1),
                "residual_mae_ms": _r(st["mae"], 1),
                "residual_p90_abs_ms": _r(st["p90_abs"], 1),
                "in_sample": True,
                "large_residual_laps": [
                    int(s.lap_number)
                    for s, r in zip(clean, resid)
                    if abs(r) > ANOMALY_MAD_K * max(st["mad"] or 0.0, 1.0)
                ],
            }
        )
    return rows


def leave_one_lap_slope_shift(hist: Sequence[Any]) -> list[dict[str, Any]]:
    """How much one clean lap moves the in-sample OLS slope (not a race outcome)."""
    out: list[dict[str, Any]] = []
    stint_ids = sorted({s.stint_id for s in hist if s.stint_id is not None})
    for sid in stint_ids:
        members = [s for s in hist if s.stint_id == sid]
        last = max(members, key=lambda s: s.lap_number)
        clean = clean_stint_laps(hist, last)
        if len(clean) < MIN_RESIDUAL_LAPS + 1:
            continue
        ages = np.asarray([float(s.tyre_age_at_start) for s in clean], dtype=float)
        y = np.asarray([float(corrected_time_ms(s)) for s in clean], dtype=float)
        full = ols_slope(ages, y)
        if full is None:
            continue
        shifts = []
        for i in range(len(clean)):
            mask = np.ones(len(clean), dtype=bool)
            mask[i] = False
            dropped = ols_slope(ages[mask], y[mask])
            if dropped is None:
                continue
            shifts.append(abs(dropped - full))
        if not shifts:
            continue
        n_left = max(1, len(clean) // 2)
        impact = float(np.median(shifts)) * n_left * (n_left + 1) / 2.0
        out.append(
            {
                "session_uid": str(last.session_uid),
                "track": last.track,
                "stint_id": int(sid),
                "median_abs_slope_shift_ms": _r(float(np.median(shifts)), 2),
                "max_abs_slope_shift_ms": _r(float(max(shifts)), 2),
                "approx_remaining_time_impact_ms": _r(impact, 0),
            }
        )
    return out


def window_prediction(current: Any, history: Sequence[Any], prior: Any, horizon: int) -> Optional[dict[str, float]]:
    """Mean predicted pace of L+1..L+h using only observations <= L."""
    seen = [s for s in history if s.lap_number <= current.lap_number]
    state = build_state(current, seen, prior)
    if state is None:
        return None
    rolled = rollout(state, int(horizon))
    return {
        "mean_ms": float(rolled["mean_lap_ms"]),
        "cum_ms": float(rolled["cum_time_ms"]),
        "last_ms": float(rolled["last_lap_ms"]),
        "one_lap_ms": float(predicted_lap_ms(state, 1)),
    }


def collect_causal_pace(
    snapshots: Sequence[Any], horizons: Sequence[int] = SMOOTH_HORIZONS
) -> list[dict[str, Any]]:
    """LORO rows: prediction at L vs observed future window. Future laps never enter the fit."""
    from telemetry.race_state import group_by_car

    sessions = sorted({s.session_uid for s in snapshots})
    tracks = {s.session_uid: s.track for s in snapshots}
    rows: list[dict[str, Any]] = []
    grouped = group_by_car(snapshots)
    for held in sessions:
        train = [s for s in snapshots if s.session_uid != held]
        if not train:
            continue
        prior = fit_prior(train)
        if held in prior.train_session_uids:
            raise AssertionError(f"held-out session {held} leaked into the Phase 5 prior")
        test_keys = [k for k in grouped if k[0] == held]
        for key in test_keys:
            hist = sorted(grouped[key], key=lambda s: s.lap_number)
            by_lap = {s.lap_number: s for s in hist}
            for current in hist:
                seen = [s for s in hist if s.lap_number <= current.lap_number]
                for h in horizons:
                    target = horizon_target(current, by_lap, h)
                    if target is None:
                        continue
                    pred = window_prediction(current, seen, prior, h)
                    if pred is None:
                        continue
                    obs_mean = float(target.cum_time_ms) / h
                    rows.append(
                        {
                            "session_uid": str(held),
                            "track": tracks.get(held),
                            "vehicle_idx": current.vehicle_idx,
                            "stint_id": current.stint_id,
                            "lap": current.lap_number,
                            "horizon": int(h),
                            "pred_mean_ms": pred["mean_ms"],
                            "obs_mean_ms": obs_mean,
                            "error_ms": pred["mean_ms"] - obs_mean,
                            "one_lap_error_ms": pred["one_lap_ms"] - obs_mean if h == 1 else None,
                        }
                    )
    return rows


def summarise_causal_pace(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    by_h: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_h[int(row["horizon"])].append(row)
    out: dict[str, Any] = {}
    for h, group in sorted(by_h.items()):
        err = [r["error_ms"] for r in group]
        st = _stats(err)
        mad = st["mad"] or 0.0
        cut = ANOMALY_MAD_K * max(mad, 1.0)
        keep = [e for e in err if abs(e) <= cut]
        dropped = [e for e in err if abs(e) > cut]
        out[str(h)] = {
            "n_windows": len(group),
            "mae_ms": _r(st["mae"], 1),
            "bias_ms": _r(st["mean"], 1),
            "sd_ms": _r(st["sd"], 1),
            "mad_ms": _r(st["mad"], 1),
            "p90_abs_ms": _r(st["p90_abs"], 1),
            "mae_excluding_large_residuals_ms": None if not keep else _r(float(np.mean(np.abs(keep))), 1),
            "n_large_residuals": len(dropped),
            "share_large_residuals": _r(len(dropped) / len(group), 3) if group else None,
            "note": "mae_ms is average-pace MAE over the h-lap window (pred mean − observed mean).",
        }
    h1 = by_h.get(1, [])
    lag = []
    grouped: dict[tuple[str, Any], list[dict[str, Any]]] = defaultdict(list)
    for r in h1:
        grouped[(r["session_uid"], r["stint_id"])].append(r)
    for seq in grouped.values():
        seq = sorted(seq, key=lambda r: r["lap"])
        for a, b in zip(seq, seq[1:]):
            if b["lap"] == a["lap"] + 1:
                lag.append((a["error_ms"], b["error_ms"]))
    rho = None
    if len(lag) >= 5:
        xs = np.asarray([p[0] for p in lag], dtype=float)
        ys = np.asarray([p[1] for p in lag], dtype=float)
        if float(np.std(xs)) > 1e-9 and float(np.std(ys)) > 1e-9:
            rho = float(np.corrcoef(xs, ys)[0, 1])
    out["lag1_error_correlation"] = None if rho is None else _r(rho, 3)
    out["lag1_n_pairs"] = len(lag)
    return out


def variability_report(snapshots: Sequence[Any]) -> dict[str, Any]:
    histories = player_histories(snapshots)
    player = []
    for _uid, _vid, hist in histories:
        player.extend(hist)
    stints = []
    shifts = []
    for _uid, _vid, hist in histories:
        stints.extend(stint_ols_residuals(hist))
        shifts.extend(leave_one_lap_slope_shift(hist))
    by_track: dict[str, list[float]] = defaultdict(list)
    by_compound: dict[str, list[float]] = defaultdict(list)
    for row in stints:
        if row["residual_sd_ms"] is not None:
            by_track[str(row["track"])].append(row["residual_sd_ms"])
            by_compound[str(row["compound_name"])].append(row["residual_sd_ms"])
    sd_all = [r["residual_sd_ms"] for r in stints if r["residual_sd_ms"] is not None]
    mad_all = [r["residual_mad_ms"] for r in stints if r["residual_mad_ms"] is not None]
    n_large = sum(len(r["large_residual_laps"]) for r in stints)
    causal_rows = collect_causal_pace(player, SMOOTH_HORIZONS)
    causal = summarise_causal_pace(causal_rows)
    loro = evaluate_loro(player, horizons=SMOOTH_HORIZONS)
    median_sd = float(np.median(sd_all)) if sd_all else None
    rho = causal.get("lag1_error_correlation") or 0.0
    n = TYPICAL_NEXT_STINT_LAPS
    uncorr = None if median_sd is None else median_sd * (n**0.5)
    ar1 = None
    if median_sd is not None and abs(rho) < 0.999:
        ar1 = median_sd * (n * (1 + rho) / max(1e-6, (1 - rho))) ** 0.5
    return {
        "protocol": {
            "clean_laps": "strategy_model.clean_stint_laps (green, not in/out, not SC, not start-affected, not slower than median+2.5s)",
            "fuel_correction_ms_per_kg": FUEL_EFFECT_MS_PER_KG,
            "in_sample_ols": "pace trend fitted and scored on the same stint — optimistic residual scale",
            "causal_windows": "LORO prior; predictions from laps <= L; future laps are targets only",
            "player_car": "first vehicle_idx per session, matching pit_window_study jobs",
            "vsc_red_flag": "is_green_lap drops had_safety_car; VSC is expected in that flag; red-flag laps usually have no usable time",
        },
        "n_sessions": len(histories),
        "n_player_laps": len(player),
        "n_stints_with_ols": len(stints),
        "residual_sd_ms": _stats(sd_all),
        "residual_mad_ms": _stats(mad_all),
        "per_circuit_median_sd_ms": {k: _r(float(np.median(v)), 1) for k, v in sorted(by_track.items())},
        "per_compound_median_sd_ms": {k: _r(float(np.median(v)), 1) for k, v in sorted(by_compound.items())},
        "n_large_in_sample_residuals": n_large,
        "slope_sensitivity": {
            "n_stints": len(shifts),
            "median_abs_slope_shift_ms": None
            if not shifts
            else _r(float(np.median([s["median_abs_slope_shift_ms"] for s in shifts])), 2),
            "median_approx_remaining_time_impact_ms": None
            if not shifts
            else _r(float(np.median([s["approx_remaining_time_impact_ms"] for s in shifts])), 0),
            "note": "Synthetic leave-one-lap slope shifts; not claimed as alternative race outcomes.",
        },
        "causal_smoothed_pace": causal,
        "loro_horizons_1_3_5": {
            "n_folds": loro["n_folds"],
            "aggregate": {
                h: {
                    "n": block["cum_time_ms"]["n"],
                    "phase5_mae_per_lap_ms": _r(block["cum_time_ms"]["models"]["phase5"]["mae_per_lap_ms"], 1),
                    "phase5_bias_ms": _r(block["cum_time_ms"]["models"]["phase5"]["bias"], 1),
                    "naive_last_mae_per_lap_ms": _r(block["cum_time_ms"]["models"]["naive_last"]["mae_per_lap_ms"], 1),
                    "phase5_beats_naive_last": block["cum_time_ms"]["phase5_beats_naive_last"],
                }
                for h, block in loro["aggregate"].items()
            },
        },
        "noise_vs_systematic_18_lap_stint_ms": {
            "typical_next_stint_laps": n,
            "uncorrelated_sum_sd": _r(uncorr, 0),
            "ar1_sum_sd": _r(ar1, 0),
            "lag1_rho": causal.get("lag1_error_correlation"),
            "interpretation": (
                "Compare these remaining-stint noise scales to next-stint fresh MAE (~0.5 s/lap × 18 laps) "
                "and slope MAE (~0.05 s/lap × 18×19/2 laps). Systematic future-stint errors dominate "
                "if they exceed the AR(1) sum."
            ),
        },
        "stints": stints,
        "slope_shifts": shifts,
    }


def flicker_vs_anomalies(
    uncal_a: dict[str, Any],
    stints: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Whether BOX/STAY flips occur on stints that also have large in-sample residuals."""
    large = {(s["session_uid"], s["stint_id"]) for s in stints if s.get("large_residual_laps")}
    # Replay rows are keyed by in_lap, not stint_id. Use session + oscillation only.
    osc = [p for p in uncal_a.get("per_stint", []) if p.get("oscillated")]
    return {
        "uncalibrated_A_stints_with_oscillation": len(osc),
        "stints_with_large_in_sample_residuals": len(large),
        "note": (
            "Oscillation is counted on replay decision laps (hysteresis on). "
            "Large residuals are in-sample OLS outliers and are not labelled driver mistakes. "
            "The two series do not share a stint_id key in the stored replay, so they are not joined lap-by-lap."
        ),
        "oscillated_stints": [
            {"track": p.get("track"), "in_lap": p.get("in_lap"), "flicker_flips": p.get("flicker_flips")}
            for p in osc
        ],
    }


# --------------------------------------------------------------------------- recommendation and artifacts


def recommend(
    uncal: dict[str, dict[str, Any]],
    matched: dict[str, Any],
    pred: dict[str, Any],
) -> dict[str, Any]:
    """Conservative choice. Does not promote anything."""
    pairs_uncal = {vid: paired_extended(uncal["A"], uncal[vid]) for vid in ("B", "C", "D")}
    pairs_cal = {}
    if matched.get("available"):
        pols = matched["policies"]
        pairs_cal = {vid: paired_extended(pols["A"], pols[vid]) for vid in ("B", "C", "D")}
    primary = pairs_cal if pairs_cal else pairs_uncal
    source = "calibrated_matched" if pairs_cal else "uncalibrated"

    def better(vid: str) -> bool:
        p = primary[vid]
        ci = p.get("total_diff_90pct_race_bootstrap_s") or [0.0, 1.0]
        return (
            (p.get("mean_diff_s") or 0) < 0
            and p.get("stints_better", 0) >= p.get("stints_worse", 0)
            and ci[1] <= 0.5
        )

    choice = "A"
    why = "No experimental variant improves judge-priced regret enough, with race-level uncertainty, to leave phase5_v2."
    if better("D") and (primary["D"].get("mean_diff_s") or 0) <= min(
        primary["B"].get("mean_diff_s") or 0, primary["C"].get("mean_diff_s") or 0
    ):
        choice = "D"
        why = "Combined ns1 + OLS fresh reference has the best matched judge-priced regret vs A, without a large positive bootstrap tail."
    elif better("C") and (not better("B") or (primary["C"].get("mean_diff_s") or 9e9) <= (primary["B"].get("mean_diff_s") or 9e9)):
        choice = "C"
        why = "ns1 slope improves judge-priced regret vs A more cleanly than fresh-pace alone."
    elif better("B"):
        choice = "B"
        why = "OLS fresh-pace reference improves judge-priced regret vs A; ns1 does not add a clear further gain."
    return {
        "choice": choice,
        "label": {
            "A": "Keep Phase 5 v2 unchanged",
            "B": "Proceed toward fp1 OLS validation",
            "C": "Proceed toward ns1 validation",
            "D": "Proceed toward combined ns1 + fp1 OLS validation",
        }[choice],
        "evidence_source": source,
        "why": why,
        "paired_uncalibrated_vs_A": pairs_uncal,
        "paired_calibrated_matched_vs_A": pairs_cal,
        "prediction_errors": pred,
        "promote": False,
        "next_implementation": {
            "A": "Do not change live future-stint models. Next: collect more races before Personalized Driver Modeling; keep the judge-based replay as the strategy test.",
            "B": "Do not promote. Next: chronological fp1 OLS (use_learned=false) with a matching pit-window calibration on a frozen split; never reuse v1.",
            "C": "Do not promote. Next: chronological ns1 with a matching pit-window calibration on a frozen split; never reuse v1.",
            "D": "Do not promote. Next: joint ns1+fp1 OLS with a matching pit-window calibration; evaluate against A and the single-component winners.",
        }[choice],
    }


def _policy_block(res: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "n_stints",
        "n_decision_laps",
        "box_calls",
        "stay_out_calls",
        "never_called_before_actual",
        "first_call_minus_actual_median",
        "first_call_early_by_3plus",
        "regret_median_s",
        "regret_mean_s",
        "regret_p90_s",
        "regret_total_s",
        "unnecessary_box_calls",
        "unnecessary_box_cost_s",
        "missed_necessary_laps",
        "missed_necessary_cost_s",
        "flicker_flips_total",
        "stints_with_oscillation",
        "invalid_plans",
        "median_window_width_laps",
        "predicted_remaining_best_ms_median",
        "engineer_model",
        "policy",
        "n_races_in_matched_set",
    )
    return {k: res.get(k) for k in keys}


def write_summary_md(payload: dict[str, Any], path: Path) -> Path:
    rec = payload["recommendation"]
    counts = payload["dataset"]
    uncal = payload["uncalibrated"]
    matched = payload["calibrated_matched"]
    var = payload.get("driver_variability") or {}
    lines = [
        "# Phase 5 strategy benchmark — 2026-11-10",
        "",
        "Evaluation only. No model was promoted. Live strategy code was not modified.",
        "",
        "## Dataset",
        "",
        f"- Replay races: {counts['replay_races']}",
        f"- Replay stints (measured dry stops): {counts['replay_stints']}",
        f"- Replay decision laps: {counts['replay_decision_laps']}",
        f"- Next-stint transitions (dataset.json): {counts['next_stint_transitions']} across {counts['next_stint_sessions']} sessions",
        f"- Tracks in replay: {', '.join(counts['replay_tracks'])}",
        f"- {counts['note']}",
        "",
        "## Judge",
        "",
        JUDGE_LIMITS,
        "",
        "## Uncalibrated cheapest-now (all replay stints)",
        "",
        "| ID | Model | BOX | STAY_OUT | regret mean/median/p90 (s) | unnecessary BOX | flicker flips | invalid |",
        "|---|---|---:|---:|---|---:|---:|---:|",
    ]
    for vid in VARIANTS:
        s = _policy_block(uncal[vid])
        lines.append(
            f"| {vid} | {s['engineer_model']} | {s['box_calls']} | {s['stay_out_calls']} | "
            f"{s['regret_mean_s']}/{s['regret_median_s']}/{s['regret_p90_s']} | "
            f"{s['unnecessary_box_calls']} | {s['flicker_flips_total']} | {s['invalid_plans']} |"
        )
    lines += ["", "## Calibrated chronological (matched races only)", ""]
    if not matched.get("available"):
        lines.append(f"Unavailable: {matched.get('reason')}")
        lines.append(json.dumps(matched.get("coverage"), indent=2, default=str)[:4000])
    else:
        cov = matched["coverage"]
        lines.append(
            f"Matched races: {cov['n_eligible']} (excluded {cov['n_unavailable']} because at least one "
            "A–D model had no valid earlier-race threshold)."
        )
        lines.append("")
        lines.append("| ID | Model | n stints | BOX | regret mean/median/p90 (s) | unnecessary BOX | flicker |")
        lines.append("|---|---|---:|---:|---|---:|---:|")
        for vid in VARIANTS:
            s = _policy_block(matched["policies"][vid])
            lines.append(
                f"| {vid} | {s['engineer_model']} | {s['n_stints']} | {s['box_calls']} | "
                f"{s['regret_mean_s']}/{s['regret_median_s']}/{s['regret_p90_s']} | "
                f"{s['unnecessary_box_calls']} | {s['flicker_flips_total']} |"
            )
    lines += ["", "## Paired regret vs A (negative = better than phase5_v2)", ""]
    for name, block in (
        ("Uncalibrated", rec["paired_uncalibrated_vs_A"]),
        ("Calibrated matched", rec["paired_calibrated_matched_vs_A"]),
    ):
        lines.append(f"### {name}")
        if not block:
            lines.append("Not available.")
            lines.append("")
            continue
        for vid, p in block.items():
            ci = p.get("total_diff_90pct_race_bootstrap_s")
            lines.append(
                f"- {vid}: mean {p.get('mean_diff_s')} s, total {p.get('total_diff_s')} s, "
                f"races +{p.get('races_better')}/-{p.get('races_worse')}, "
                f"stints +{p.get('stints_better')}/-{p.get('stints_worse')}, "
                f"90% race bootstrap {ci}, n_stints={p.get('n_stints')} n_races={p.get('n_races')}"
            )
        lines.append("")
    pred = payload["prediction_errors"]
    lines += ["## Next-stint prediction (replay stints, age ≥ 5)", ""]
    for what in ("slope", "fresh"):
        lines.append(f"### {what}")
        for name, e in pred.get(what, {}).items():
            lines.append(
                f"- {name}: n={e['n_stints']} MAE {e['stint_mae_ms']} ms, bias {e['stint_bias_ms']} ms "
                f"(lap MAE {e['lap_mae_ms']})"
            )
        lines.append("")
    if var:
        pace = (var.get("loro_horizons_1_3_5") or {}).get("aggregate") or {}
        lines += [
            "## Within-stint residual variation (in-sample OLS, optimistic)",
            "",
            f"- Stints: {var.get('n_stints_with_ols')} across {var.get('n_sessions')} player-car sessions",
            f"- Median residual SD: {(var.get('residual_sd_ms') or {}).get('median')} ms",
            f"- Median residual MAD: {(var.get('residual_mad_ms') or {}).get('median')} ms",
            "",
            "## Causal average-pace MAE (LORO, observations ≤ L)",
            "",
        ]
        for h, block in pace.items():
            lines.append(
                f"- h={h}: n={block['n']} phase5 {block['phase5_mae_per_lap_ms']} ms/lap "
                f"(bias {block['phase5_bias_ms']}) vs naive last {block['naive_last_mae_per_lap_ms']}; "
                f"beats naive={block['phase5_beats_naive_last']}"
            )
        causal = var.get("causal_smoothed_pace") or {}
        lines.append(f"- Lag-1 error correlation: {causal.get('lag1_error_correlation')} (n={causal.get('lag1_n_pairs')})")
        lines.append("")
        nsys = var.get("noise_vs_systematic_18_lap_stint_ms") or {}
        lines += [
            "## Noise vs systematic remaining-stint scale",
            "",
            f"- Uncorrelated sum SD (~18 laps): {nsys.get('uncorrelated_sum_sd')} ms",
            f"- AR(1) sum SD: {nsys.get('ar1_sum_sd')} ms",
            f"- {nsys.get('interpretation')}",
            "",
        ]
    lines += [
        "## Recommendation",
        "",
        f"**{rec['choice']} — {rec['label']}**",
        "",
        rec["why"],
        "",
        f"Next implementation task: {rec['next_implementation']}",
        "",
        "Do not promote on this corpus alone. Development choices already used these races.",
        "",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def build_payload(
    replay: dict[str, Any],
    *,
    snapshots: Optional[Sequence[Any]] = None,
    root: Optional[Path] = None,
    fingerprint_before: Optional[dict[str, Optional[str]]] = None,
) -> dict[str, Any]:
    races = replay["races"]
    counts = dataset_counts(races, root)
    uncal = evaluate_uncalibrated(races)
    matched = evaluate_calibrated_matched(races)
    production = evaluate_production_v1_leaky(races)
    pred = prediction_errors(races)
    rec = recommend(uncal, matched, pred)
    variability: Optional[dict[str, Any]] = None
    anomaly = None
    if snapshots:
        variability = variability_report(snapshots)
        anomaly = flicker_vs_anomalies(uncal["A"], variability.get("stints") or [])
    pairs_uncal = rec["paired_uncalibrated_vs_A"]
    comparison = {
        "variants": VARIANTS,
        "dataset": counts,
        "judge": {
            "name": "judge",
            "equals": "early_stop_study oracle_all (observed tyre OLS, other compounds via phase5_v2 step)",
            "limitations": JUDGE_LIMITS,
        },
        "uncalibrated": {vid: {**_policy_block(uncal[vid]), "paired_vs_A": None if vid == "A" else pairs_uncal[vid]} for vid in VARIANTS},
        "calibrated_matched": {
            "available": matched.get("available"),
            "reason": matched.get("reason"),
            "coverage": matched.get("coverage"),
            "thresholds_s": matched.get("thresholds_s"),
            "note": matched.get("note"),
            "policies": {
                vid: {
                    **_policy_block(matched["policies"][vid]),
                    "paired_vs_A": rec["paired_calibrated_matched_vs_A"].get(vid),
                }
                for vid in VARIANTS
            }
            if matched.get("available")
            else {},
        },
        "production_v1_leaky_A": _policy_block(production) if production.get("per_stint") else production,
        "prediction_errors": pred,
        "recommendation": {
            "choice": rec["choice"],
            "label": rec["label"],
            "why": rec["why"],
            "evidence_source": rec["evidence_source"],
            "promote": False,
            "next_implementation": rec["next_implementation"],
        },
        "paired_uncalibrated_vs_A": rec["paired_uncalibrated_vs_A"],
        "paired_calibrated_matched_vs_A": rec["paired_calibrated_matched_vs_A"],
        "anomaly_and_flicker": anomaly,
        "model_versions": {
            "phase5": MODEL_VERSION,
            "pit_loss_replay": replay.get("pit_loss_version"),
            "fp1_learned_step": False,
        },
    }
    return {
        "comparison": comparison,
        "uncalibrated": uncal,
        "calibrated_matched": matched,
        "production_v1_leaky": production,
        "prediction_errors": pred,
        "recommendation": rec,
        "dataset": counts,
        "driver_variability": variability,
        "per_stint": per_stint_table(uncal, matched, production),
        "fingerprint_before": fingerprint_before,
        "replay_meta": {
            "pit_loss_version": replay.get("pit_loss_version"),
            "start_rule": replay.get("start_rule"),
            "judge_rule": replay.get("judge_rule"),
        },
    }


def write_artifacts(payload: dict[str, Any], directory: Optional[Path] = None, root: Optional[Path] = None) -> Path:
    d = directory or output_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    write_json(d / "comparison.json", payload["comparison"])
    write_json(d / "per_stint.json", payload["per_stint"])
    write_json(
        d / "driver_variability.json",
        payload["driver_variability"]
        if payload["driver_variability"] is not None
        else {"available": False, "reason": "snapshots not loaded (--skip-db or database unavailable)"},
    )
    after = production_fingerprint(root)
    before = payload.get("fingerprint_before") or after
    changed = [k for k in PRODUCTION_PATHS if before.get(k) != after.get(k)]
    if changed:
        raise RuntimeError(f"production files changed during the benchmark: {changed}")
    ns_active = (root or find_backend_dir()) / "models" / "phase6" / "next_stint" / "active.json"
    fp_active = (root or find_backend_dir()) / "models" / "phase6" / "fresh_pace" / "active.json"
    pw_active = json.loads(((root or find_backend_dir()) / "models" / "phase6" / "pit_window" / "active.json").read_text(encoding="utf-8"))
    manifest = {
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "benchmark": BENCHMARK_NAME,
        "head_commit_expected": "e3c89276ac12f6419ba1008ba344ce8a22ac955f",
        "replay": str(replay_path(root)),
        "replay_sha256": sha256_file(replay_path(root)),
        "random_seed": BOOTSTRAP_SEED,
        "variants": VARIANTS,
        "fp1_learned_step_used": False,
        "calibration": {
            "uncalibrated": "cheapest_now",
            "experimental": "chronological earlier races, matched identity, no v1 reuse, no fallback mix-in",
            "production_v1": "leaky diagnostic on A only",
        },
        "judge": JUDGE_LIMITS,
        "assumptions": {
            "fuel_effect_ms_per_kg": FUEL_EFFECT_MS_PER_KG,
            "smooth_horizons": list(SMOOTH_HORIZONS),
            "min_residual_laps": MIN_RESIDUAL_LAPS,
            "anomaly_mad_k": ANOMALY_MAD_K,
            "player_car": "first vehicle_idx per session",
        },
        "promotion": {
            "attempted": False,
            "next_stint_active_exists": ns_active.exists(),
            "fresh_pace_active_exists": fp_active.exists(),
            "pit_window_active": pw_active,
        },
        "production_sha256": after,
        "production_unchanged": changed == [],
        "dataset": payload["dataset"],
        "recommendation": payload["comparison"]["recommendation"],
    }
    write_json(d / "run_manifest.json", manifest)
    write_summary_md(
        {
            "recommendation": payload["recommendation"],
            "dataset": payload["dataset"],
            "uncalibrated": payload["uncalibrated"],
            "calibrated_matched": payload["calibrated_matched"],
            "prediction_errors": payload["prediction_errors"],
            "driver_variability": payload["driver_variability"],
        },
        d / "SUMMARY.md",
    )
    return d


def run(
    *,
    skip_db: bool = False,
    replay_file: Optional[Path] = None,
    out_dir: Optional[Path] = None,
    root: Optional[Path] = None,
) -> Path:
    root = root or find_backend_dir()
    before = production_fingerprint(root)
    replay = load_replay(replay_file or replay_path(root))
    snapshots = None
    if not skip_db:
        from telemetry.race_state import snapshots_from_db

        snapshots = snapshots_from_db()
        logger.info("loaded %s snapshots from the database (read-only)", len(snapshots))
    payload = build_payload(replay, snapshots=snapshots, root=root, fingerprint_before=before)
    directory = write_artifacts(payload, out_dir, root)
    rec = payload["recommendation"]
    print(f"wrote {directory}")
    print(f"recommendation {rec['choice']}: {rec['label']}")
    print(rec["why"])
    return directory


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Phase 5 strategy benchmark (evaluation only, no promotion).")
    p.add_argument("--skip-db", action="store_true", help="strategy comparison from stored replay only")
    p.add_argument("--replay", type=Path, help="replay.json path (default: models/phase6/pit_window/replay.json)")
    p.add_argument("--output-dir", type=Path, help="artifact directory")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    run(skip_db=args.skip_db, replay_file=args.replay, out_dir=args.output_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
