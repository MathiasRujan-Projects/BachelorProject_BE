"""
PHASE 4 — Historical replay.

Lap-by-lap: Race State → features ≤ L → ML → Decision Engine → log.
Evaluation (L+1 and later) runs only after the decision is stored.

CLI (from the Backend directory)::

    python -m telemetry.decision_replay --all-races
    python -m telemetry.decision_replay --session-uid 6150552979700733157
    python -m telemetry.decision_replay --all-races --write-report
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from telemetry.decision_engine import (
    BOX_FALLBACK_DEGRADED,
    BOX_FALLBACK_RIDGE,
    ENGINE_VERSION,
    MODE_RULES_LEGACY,
    MODE_RULES_V3,
    MODE_SOURCE_NAIVE,
    MODE_SOURCE_RIDGE,
    EngineConfig,
    GapContext,
    Predictions,
    always_stay_out,
    config_public_dict,
    decide,
)
from telemetry.decision_eval import attach_evaluation, ml_error_on_evaluated, summarise_replay
from telemetry.lap_builder import connect, find_backend_dir
from telemetry.ml_models import (
    CALENDAR_TRACK_ORDER,
    ENGINE_MODEL,
    FEATURE_COLUMNS,
    FEATURE_DOCS,
    HOLDOUT_TEST_TRACK,
    HOLDOUT_VAL_TRACK,
    MODEL_VERSION,
    MLSample,
    TARGET_SPECS,
    evaluate_corpus,
    extract_features,
    predict_bundle,
    to_jsonable,
    write_metrics_artifact,
)
from telemetry.race_state import (
    LapSnapshot,
    build_race_state,
    group_by_car,
    snapshots_from_db,
)

logger = logging.getLogger("telemetry.decision_replay")

GAPS_SQL = """
SELECT l.session_uid, l.vehicle_idx, l.lap_number,
       lf.avg_delta_to_front_ms, lf.avg_delta_to_leader_ms
FROM lap l
JOIN lap_feature lf ON lf.lap_id = l.lap_id
"""


def load_gap_map(conn) -> dict[tuple[int, int, int], GapContext]:
    out: dict[tuple[int, int, int], GapContext] = {}
    with conn.cursor() as cur:
        cur.execute(GAPS_SQL)
        for uid, vid, lap, front, lead in cur.fetchall():
            out[(int(uid), int(vid), int(lap))] = GapContext(
                avg_delta_to_front_ms=None if front is None else float(front),
                avg_delta_to_leader_ms=None if lead is None else float(lead),
            )
    return out


def _sample_from_current(current: LapSnapshot, features: dict[str, Optional[float]]) -> MLSample:
    return MLSample(
        session_uid=current.session_uid,
        vehicle_idx=current.vehicle_idx,
        lap_number=current.lap_number,
        track=current.track,
        compound_at_start=current.compound_at_start,
        features=features,
    )


def load_total_laps_map(conn) -> dict[int, int]:
    out: dict[int, int] = {}
    with conn.cursor() as cur:
        cur.execute("SELECT session_uid, total_laps_configured FROM session")
        for uid, total in cur.fetchall():
            if uid is None or total is None:
                continue
            out[int(uid)] = int(total)
    return out


def replay_car(
    history: Sequence[LapSnapshot],
    bundle,
    gap_map: dict[tuple[int, int, int], GapContext],
    config: Optional[EngineConfig] = None,
    total_laps: Optional[int] = None,
) -> list[dict[str, Any]]:
    """Walk laps in order. Future laps are not passed into state/features/engine."""
    ordered = sorted(history, key=lambda s: s.lap_number)
    rows: list[dict[str, Any]] = []
    last_n = -1
    for i, current in enumerate(ordered):
        if current.lap_number <= last_n:
            raise AssertionError("replay is not temporally ordered")
        last_n = current.lap_number
        prefix = ordered[: i + 1]
        state = build_race_state(current, prefix)
        features = extract_features(current, prefix)
        sample = _sample_from_current(current, features)
        pred_payload = predict_bundle(bundle, sample, ENGINE_MODEL)
        predictions = Predictions.from_bundle_output(pred_payload)
        gaps = gap_map.get(
            (current.session_uid, current.vehicle_idx, current.lap_number),
            GapContext(),
        )
        decision = decide(
            state=state,
            current=current,
            features=features,
            predictions=predictions,
            gaps=gaps,
            config=config,
            total_laps=total_laps,
            history=prefix,
        )
        if "evaluation" in decision:
            raise AssertionError("decision payload must not contain evaluation")
        row = attach_evaluation(decision, current, ordered)
        row["track"] = current.track
        row["vehicle_idx"] = current.vehicle_idx
        row["baseline_always_stay_out"] = always_stay_out(current)
        rows.append(row)
    return rows


def replay_all(
    snapshots: Sequence[LapSnapshot],
    folds_by_session: dict[int, Any],
    gap_map: dict[tuple[int, int, int], GapContext],
    config: Optional[EngineConfig] = None,
    only_session: Optional[int] = None,
    total_laps_map: Optional[dict[int, int]] = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    grouped = group_by_car(snapshots)
    totals = total_laps_map or {}
    for (uid, vid) in sorted(grouped):
        if only_session is not None and uid != only_session:
            continue
        fold = folds_by_session.get(uid)
        if fold is None:
            logger.warning("no LORO bundle for session %s; skip", uid)
            continue
        rows.extend(
            replay_car(
                grouped[(uid, vid)],
                fold.bundle,
                gap_map,
                config,
                total_laps=totals.get(uid),
            )
        )
    return rows


def _action_counts(rows: Sequence[dict[str, Any]]) -> dict[str, int]:
    return dict(Counter(str(r.get("action")) for r in rows))


def _row_key(row: dict[str, Any]) -> tuple[str, Any, Any]:
    return (str(row.get("session_uid")), row.get("lap_number"), row.get("vehicle_idx"))


def compare_mode_scoring(
    snapshots: Sequence[LapSnapshot],
    folds_by_session: dict[int, Any],
    gap_map: dict[tuple[int, int, int], GapContext],
    only_session: Optional[int] = None,
) -> dict[str, Any]:
    """Replay twice: Ridge-scored modes (previous live path) vs naive-scored modes.

    Does not write Phase 4 metrics or PHASE_4_VALIDATION.md. BOX remains the
    Phase 4 heuristic because this replay does not pass a Phase 5 strategy.
    """
    ridge_cfg = EngineConfig(
        mode_prediction_source=MODE_SOURCE_RIDGE,
        mode_rules=MODE_RULES_LEGACY,
        version="phase4_de_v1",
    )
    naive_cfg = EngineConfig(
        mode_prediction_source=MODE_SOURCE_NAIVE,
        mode_rules=MODE_RULES_LEGACY,
        version="phase4_de_v2",
    )
    ridge_rows = replay_all(snapshots, folds_by_session, gap_map, ridge_cfg, only_session)
    naive_rows = replay_all(snapshots, folds_by_session, gap_map, naive_cfg, only_session)
    ridge_by = {_row_key(r): r for r in ridge_rows}
    naive_by = {_row_key(r): r for r in naive_rows}
    keys = sorted(set(ridge_by) & set(naive_by))
    changed: list[dict[str, Any]] = []
    transition: Counter[tuple[str, str]] = Counter()
    for k in keys:
        a = ridge_by[k]
        b = naive_by[k]
        ra = str(a.get("action"))
        na = str(b.get("action"))
        if ra != na:
            transition[(ra, na)] += 1
            changed.append(
                {
                    "session_uid": k[0],
                    "vehicle_idx": k[2],
                    "lap_number": k[1],
                    "track": b.get("track"),
                    "ridge_action": ra,
                    "naive_action": na,
                }
            )
    ridge_counts = _action_counts(ridge_rows)
    naive_counts = _action_counts(naive_rows)
    return {
        "n_evaluated_laps": len(keys),
        "n_ridge_rows": len(ridge_rows),
        "n_naive_rows": len(naive_rows),
        "ridge_engine_version": ridge_cfg.version,
        "naive_engine_version": naive_cfg.version,
        "ridge_action_counts": ridge_counts,
        "naive_action_counts": naive_counts,
        "n_changed_decisions": len(changed),
        "action_transitions": {f"{a}->{b}": n for (a, b), n in sorted(transition.items())},
        "changed_sample": changed[:50],
        "box_count_delta": int(naive_counts.get("BOX", 0)) - int(ridge_counts.get("BOX", 0)),
        "notes": [
            "Replay uses only information available at each lap L (LORO bundle excluding that session).",
            "Phase 5 strategy is not passed here, so BOX/STAY_OUT is the Phase 4 fallback (Ridge heuristic in this comparison).",
            "No remaining-race-time counterfactual is computed; action-frequency change is not a strategy improvement.",
            "Naive previous lap time equals current lap_time_ms, so ATTACK pace vs current is typically 0.",
            "Naive rolling fuel typically equals recent_fuel_mean_kg, so MANAGE_FUEL ratio is typically ~1.",
        ],
    }


def compare_driving_modes(
    snapshots: Sequence[LapSnapshot],
    folds_by_session: dict[int, Any],
    gap_map: dict[tuple[int, int, int], GapContext],
    total_laps_map: Optional[dict[int, int]] = None,
    only_session: Optional[int] = None,
) -> dict[str, Any]:
    """Replay naive-scored v2 mode rules vs v3 fuel-to-finish / observed ATTACK / tyre-obs guard."""
    before_cfg = EngineConfig(
        mode_prediction_source=MODE_SOURCE_NAIVE,
        mode_rules=MODE_RULES_LEGACY,
        version="phase4_de_v2",
    )
    after_cfg = EngineConfig(
        mode_prediction_source=MODE_SOURCE_NAIVE,
        mode_rules=MODE_RULES_V3,
        version=ENGINE_VERSION,
    )
    before_rows = replay_all(
        snapshots, folds_by_session, gap_map, before_cfg, only_session, total_laps_map
    )
    after_rows = replay_all(
        snapshots, folds_by_session, gap_map, after_cfg, only_session, total_laps_map
    )
    before_by = {_row_key(r): r for r in before_rows}
    after_by = {_row_key(r): r for r in after_rows}
    keys = sorted(set(before_by) & set(after_by))
    changed: list[dict[str, Any]] = []
    transition: Counter[tuple[str, str]] = Counter()
    fuel_on: list[dict[str, Any]] = []
    attack_on: list[dict[str, Any]] = []
    tyres_off: list[dict[str, Any]] = []
    box_changed = 0
    for k in keys:
        a = before_by[k]
        b = after_by[k]
        ra = str(a.get("action"))
        na = str(b.get("action"))
        rec = {
            "session_uid": k[0],
            "vehicle_idx": k[2],
            "lap_number": k[1],
            "track": b.get("track"),
            "before_action": ra,
            "after_action": na,
        }
        if ra != na:
            transition[(ra, na)] += 1
            changed.append(rec)
        if na == "MANAGE_FUEL":
            fuel_on.append(rec)
        if na == "ATTACK" and ra != "ATTACK":
            attack_on.append(rec)
        if ra == "MANAGE_TYRES" and na != "MANAGE_TYRES":
            tyres_off.append(rec)
        if (ra == "BOX") != (na == "BOX"):
            box_changed += 1
    before_counts = _action_counts(before_rows)
    after_counts = _action_counts(after_rows)
    return {
        "n_evaluated_laps": len(keys),
        "before_engine_version": before_cfg.version,
        "after_engine_version": after_cfg.version,
        "before_action_counts": before_counts,
        "after_action_counts": after_counts,
        "n_changed_decisions": len(changed),
        "action_transitions": {f"{a}->{b}": n for (a, b), n in sorted(transition.items())},
        "n_manage_fuel_after": int(after_counts.get("MANAGE_FUEL", 0)),
        "n_attack_after": int(after_counts.get("ATTACK", 0)),
        "n_manage_tyres_before": int(before_counts.get("MANAGE_TYRES", 0)),
        "n_manage_tyres_after": int(after_counts.get("MANAGE_TYRES", 0)),
        "n_manage_tyres_suppressed": len(tyres_off),
        "n_attack_newly_activated": len(attack_on),
        "n_box_action_changed": box_changed,
        "box_count_delta": int(after_counts.get("BOX", 0)) - int(before_counts.get("BOX", 0)),
        "manage_fuel_sample": fuel_on[:30],
        "attack_new_sample": attack_on[:30],
        "manage_tyres_suppressed_sample": tyres_off[:30],
        "changed_sample": changed[:50],
        "notes": [
            "Causal replay: features and history use only laps <= L. LORO bundle excludes the test session.",
            "Phase 5 strategy is not passed, so live BOX follows the degraded no-optional policy.",
            "MANAGE_FUEL uses configured session total_laps and median green-lap fuel; Phase 5 forecast is not fitted here.",
            "Action-frequency change is not a remaining-race-time improvement.",
        ],
    }


def compare_fallback_box(
    snapshots: Sequence[LapSnapshot],
    folds_by_session: dict[int, Any],
    gap_map: dict[tuple[int, int, int], GapContext],
    total_laps_map: Optional[dict[int, int]] = None,
    only_session: Optional[int] = None,
) -> dict[str, Any]:
    """Replay Ridge-heuristic optional BOX vs degraded no-optional fallback.

    Phase 5 strategy is not passed. This isolates the no-simulator path.
    Action-frequency change is not a remaining-race-time improvement.
    """
    before_cfg = EngineConfig(
        mode_prediction_source=MODE_SOURCE_NAIVE,
        mode_rules=MODE_RULES_V3,
        box_fallback=BOX_FALLBACK_RIDGE,
        version="phase4_de_v3_ridge_box",
    )
    after_cfg = EngineConfig(
        mode_prediction_source=MODE_SOURCE_NAIVE,
        mode_rules=MODE_RULES_V3,
        box_fallback=BOX_FALLBACK_DEGRADED,
        version=ENGINE_VERSION,
    )
    before_rows = replay_all(
        snapshots, folds_by_session, gap_map, before_cfg, only_session, total_laps_map
    )
    after_rows = replay_all(
        snapshots, folds_by_session, gap_map, after_cfg, only_session, total_laps_map
    )
    before_by = {_row_key(r): r for r in before_rows}
    after_by = {_row_key(r): r for r in after_rows}
    keys = sorted(set(before_by) & set(after_by))
    changed: list[dict[str, Any]] = []
    box_changed: list[dict[str, Any]] = []
    transition: Counter[tuple[str, str]] = Counter()
    n_critical = 0
    for k in keys:
        a = before_by[k]
        b = after_by[k]
        ra = str(a.get("action"))
        na = str(b.get("action"))
        rec = {
            "session_uid": k[0],
            "vehicle_idx": k[2],
            "lap_number": k[1],
            "track": b.get("track"),
            "before_action": ra,
            "after_action": na,
            "before_box_source": a.get("box_source"),
            "after_box_source": b.get("box_source"),
        }
        if ra != na:
            transition[(ra, na)] += 1
            changed.append(rec)
        if (ra == "BOX") != (na == "BOX"):
            box_changed.append(rec)
        if na == "BOX" and b.get("box_source") == "phase4_critical_tyre":
            n_critical += 1
    before_counts = _action_counts(before_rows)
    after_counts = _action_counts(after_rows)
    return {
        "n_evaluated_laps": len(keys),
        "before_engine_version": before_cfg.version,
        "after_engine_version": after_cfg.version,
        "before_box_fallback": BOX_FALLBACK_RIDGE,
        "after_box_fallback": BOX_FALLBACK_DEGRADED,
        "before_action_counts": before_counts,
        "after_action_counts": after_counts,
        "n_changed_decisions": len(changed),
        "action_transitions": {f"{a}->{b}": n for (a, b), n in sorted(transition.items())},
        "n_box_before": int(before_counts.get("BOX", 0)),
        "n_box_after": int(after_counts.get("BOX", 0)),
        "n_box_action_changed": len(box_changed),
        "n_critical_tyre_box_after": n_critical,
        "box_count_delta": int(after_counts.get("BOX", 0)) - int(before_counts.get("BOX", 0)),
        "box_changed_sample": box_changed[:50],
        "changed_sample": changed[:50],
        "notes": [
            "Causal replay: features and history use only laps <= L. LORO bundle excludes the test session.",
            "Phase 5 strategy is not passed, so this compares the no-simulator BOX policy only.",
            "Ridge-heuristic BOX uses Ridge wear and a fixed 18 s pit-loss score, not measured pit loss.",
            "Degraded mode suppresses optional BOX; critical observed tyre cliff remains.",
            "No remaining-race-time counterfactual is computed; BOX count change is not a strategy improvement.",
        ],
    }


def _fmt(x: Any, nd: int = 3) -> str:
    if x is None:
        return "n/a"
    try:
        return f"{float(x):.{nd}f}"
    except (TypeError, ValueError):
        return str(x)


def _md_table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    out = ["| " + " | ".join(headers) + " |"]
    out.append("| " + " | ".join("---" for _ in headers) + " |")
    for r in rows:
        out.append("| " + " | ".join("" if c is None else str(c) for c in r) + " |")
    return "\n".join(out)


def _model_row(target: str, name: str, stats: dict[str, Any]) -> list[Any]:
    row: list[Any] = [target, name, stats.get("n"), _fmt(stats.get("mae")), _fmt(stats.get("rmse"))]
    if target == "next_lap_time_ms":
        row.extend([_fmt(stats.get("mae_s"), 4), _fmt(stats.get("mae_ms"), 1)])
    else:
        row.extend(["—", "—"])
    return row


def _target_model_table(block: dict[str, Any]) -> str:
    headers = ["target", "model", "n", "MAE", "RMSE", "MAE_s", "MAE_ms"]
    rows: list[list[Any]] = []
    for target, tblock in block.items():
        models = tblock.get("models") or {}
        for name, stats in models.items():
            rows.append(_model_row(target, name, stats))
    return _md_table(headers, rows)


def _beats_line(agg: dict[str, Any], target: str) -> str:
    t = agg.get(target) or {}
    flag = t.get("ridge_beats_naive_previous")
    models = t.get("models") or {}
    ridge = (models.get("ridge") or {}).get("mae")
    naive = (models.get("naive_previous") or {}).get("mae")
    unit = t.get("unit", "")
    if flag is True:
        return (
            f"Ridge **improves** on naive previous-lap for `{target}` "
            f"(MAE { _fmt(ridge) } vs { _fmt(naive) } {unit})."
        )
    if flag is False:
        return (
            f"Ridge **does not improve** on naive previous-lap for `{target}` "
            f"(MAE { _fmt(ridge) } vs { _fmt(naive) } {unit})."
        )
    return f"No comparison available for `{target}`."


def _best_learned(tblock: dict[str, Any]) -> str:
    models = tblock.get("models") or {}
    learned = {k: v for k, v in models.items() if k in ("ridge", "random_forest", "hist_gradient_boosting")}
    if not learned:
        return "n/a"
    best = min(learned.items(), key=lambda kv: kv[1].get("mae", 1e18))
    naive = (models.get("naive_previous") or {}).get("mae")
    extra = ""
    if naive is not None and best[1].get("mae") is not None:
        extra = (
            " — still worse than naive"
            if best[1]["mae"] >= naive
            else " — better than naive previous"
        )
    return f"{best[0]} MAE={_fmt(best[1].get('mae'))}{extra}"


def render_phase4_report(
    *,
    payload: dict[str, Any],
    summary: dict[str, Any],
    replay_ml: dict[str, Any],
    n_rows: int,
    example: dict[str, Any],
) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    agg = (payload.get("loro") or {}).get("aggregate") or {}
    per_race = (payload.get("loro") or {}).get("per_race") or []
    holdout = payload.get("holdout") or {}
    coverage = payload.get("coverage") or {}
    cfg = config_public_dict()

    per_race_rows = []
    for fold in per_race:
        track = fold.get("test_track")
        uid = ",".join(fold.get("test_session_uids") or [])
        targets = fold.get("targets") or {}
        lt = (targets.get("next_lap_time_ms") or {}).get("models") or {}
        wear = (targets.get("next_wear_delta") or {}).get("models") or {}
        fuel = (targets.get("next_fuel_kg") or {}).get("models") or {}
        per_race_rows.append(
            [
                track,
                uid,
                (targets.get("next_lap_time_ms") or {}).get("n"),
                _fmt((lt.get("naive_previous") or {}).get("mae_s"), 4),
                _fmt((lt.get("ridge") or {}).get("mae_s"), 4),
                _fmt((lt.get("random_forest") or {}).get("mae_s"), 4),
                _fmt((lt.get("hist_gradient_boosting") or {}).get("mae_s"), 4),
                _fmt((wear.get("naive_previous") or {}).get("mae")),
                _fmt((wear.get("ridge") or {}).get("mae")),
                _fmt((fuel.get("naive_previous") or {}).get("mae")),
                _fmt((fuel.get("ridge") or {}).get("mae")),
            ]
        )

    feat_rows = [
        [name, FEATURE_DOCS.get(name, {}).get("unit", "flag"), FEATURE_DOCS.get(name, {}).get("origin", "one-hot"), FEATURE_DOCS.get(name, {}).get("time", "L")]
        for name in FEATURE_COLUMNS
    ]

    target_rows = [
        [k, v["unit"], v["origin"], v["valid"]] for k, v in TARGET_SPECS.items()
    ]

    holdout_test = holdout.get("test") or {}
    holdout_val = holdout.get("val") or {}

    failures = []
    for target, tblock in agg.items():
        models = tblock.get("models") or {}
        naive = (models.get("naive_previous") or {}).get("mae")
        for name in ("ridge", "random_forest", "hist_gradient_boosting"):
            mae = (models.get(name) or {}).get("mae")
            if naive is not None and mae is not None and mae > naive:
                failures.append(
                    f"`{name}` on `{target}` is worse than naive previous "
                    f"(MAE {_fmt(mae)} vs {_fmt(naive)} {tblock.get('unit')})."
                )

    action_rows = [[k, v] for k, v in sorted((summary.get("action_counts") or {}).items())]
    track_action_lines = []
    for track, counts in (summary.get("per_track_actions") or {}).items():
        bits = ", ".join(f"{a}={n}" for a, n in sorted(counts.items()))
        track_action_lines.append(f"- **{track}**: {bits}")

    interesting_lines = []
    for item in summary.get("interesting") or []:
        interesting_lines.append(f"- `{item.get('kind')}` {item.get('track')} lap {item.get('lap')}: {json.dumps(to_jsonable(item), ensure_ascii=True)}")

    example_clean = dict(example)
    # Keep the example readable: drop huge score dumps if needed — keep them, they are the point.
    example_json = json.dumps(to_jsonable(example_clean), indent=2, ensure_ascii=True, default=str)

    ml_beats = []
    ml_fails = []
    for target in TARGET_SPECS:
        line = _beats_line(agg, target)
        if "does not improve" in line:
            ml_fails.append(line)
        else:
            ml_beats.append(line)

    de_produces = (summary.get("n_decisions") or 0) > 0
    not_stay = summary.get("green_action_share_not_stay_out") or 0.0
    box_n = summary.get("box_on_green") or 0
    if de_produces and not_stay > 0.02:
        utility = (
            "The Decision Engine **produces decisions other than STAY_OUT** on some green laps "
            f"(share={not_stay:.3f}, BOX={box_n}). That is not statistical evidence of race-time utility "
            "with seven races; it is a proof-of-concept that the policy is not a constant."
        )
    elif de_produces:
        utility = (
            "The Decision Engine **produces decisions** but they are almost always STAY_OUT on green laps "
            f"(share not STAY_OUT/NO_ACTION={not_stay:.3f}, BOX={box_n}). "
            "**No evidence of utility** versus the always-STAY_OUT baseline on this corpus."
        )
    else:
        utility = "The Decision Engine did not produce decisions."
    ridge_lost_all = all(
        not (agg.get(t) or {}).get("ridge_beats_naive_previous") for t in TARGET_SPECS
    )
    if ridge_lost_all:
        utility += (
            " Ridge lost to naive previous on all three LORO targets, so PUSH/ATTACK/MANAGE "
            "scores that consume those predictions **do not constitute evidence of utility**."
        )

    return f"""# PHASE 4 — Predictive ML + Decision Engine + Historical Replay

Generated `{now}`. Read-only over `lap` ⋈ `lap_feature`. No new tables. No GPT. No PHASE 5.

Proof-of-concept on **seven** races (one per track). Not a definitive statistical validation.

```
Race State (≤ L)
    → ML Prediction Layer (Ridge / RF / HGB vs naive)
        → Decision Engine (actions + scores + confidence)
            → Historical Replay (then, only then, post-hoc evaluation)
```

## 1. Models

Version `{MODEL_VERSION}`. Decision Engine consumes **Ridge** (`{ENGINE_MODEL}`), chosen **a priori** (small n, residual-friendly). RF and HistGradientBoosting are comparison only. No deep learning. No external checkpoints. No hyperparameter search on the test races.

| model | role |
|---|---|
| naive_previous | L value as forecast of L+1 |
| naive_rolling | rolling mean 3 (lap time) / recent fuel mean / last wear delta |
| naive_compound | train mean of the target by compound (wear-relevant; reported for all targets) |
| ridge | median impute + StandardScaler + Ridge(α=1) |
| random_forest | median impute + RF(80 trees, depth 5, min_leaf 5, seed 0) |
| hist_gradient_boosting | HGB(depth 3, 80 iter, min_leaf 5, seed 0); native NaN |

Weights and model hyperparameters were **not** retuned after seeing test MAE.

## 2. Features

Only information available at lap **L**. No `track_id` one-hot (LORO would test an unseen circuit; absolute lap time does not transfer). Pit flags of L are unused in ML because the training subset is green-only (zero variance). Gap-to-front is **not** an ML feature; the Decision Engine may use it as OBSERVED context.

{_md_table(["feature", "unit", "origin", "time"], feat_rows)}

Compound flags: `compound_c5`…`compound_wet` are 0/1 from `compound_at_start`. All zeros if compound is NULL.

## 3. Targets

A training/eval target is filled only when L+1 is a **comparable racing lap**. Otherwise it stays unused (not imputed).

{_md_table(["target", "unit", "origin", "validity"], target_rows)}

Coverage (samples with a following lap):

```
{json.dumps(coverage, indent=2)}
```

Pit-lap wear resets are never wear targets. If a target had been mostly NULL it would have been dropped; all three were constructible.

## 4. Holdout split (a priori)

Calendar of the stored corpus = 2025 rounds 1–7:

{', '.join(CALENDAR_TRACK_ORDER)}

- **train** = Melbourne, Shanghai, Suzuka, Sakhir (Bahrain), Jeddah
- **validation** = {HOLDOUT_VAL_TRACK}
- **test** = {HOLDOUT_TEST_TRACK}

This split was locked from calendar order, not from test error. Primary protocol remains LORO.

{holdout.get("note", "")}

Validation (Miami):

{_target_model_table((holdout_val.get("targets") or {{}}))}

Test (Montreal):

{_target_model_table((holdout_test.get("targets") or {{}}))}

## 5. Leave-one-race-out

Seven folds. Train = the other six races. **No test-session row in training.** Pooled metrics concatenate the seven test sets (each lap predicted exactly once).

Pooled LORO:

{_target_model_table(agg)}

Best learned model vs naive (pooled):

{chr(10).join(f"- `{t}`: {_best_learned(b)}" for t, b in agg.items())}

## 6. ML metrics (pooled LORO)

See the table in §5. Lap-time MAE is also in seconds (`MAE_s`) and milliseconds (`MAE_ms`). Fuel is kg. Wear is percentage points of average tyre wear per lap.

## 7. Comparison with baseline

{chr(10).join('- ' + _beats_line(agg, t) for t in TARGET_SPECS)}

On pooled LORO, **naive rolling mean** is the best fuel predictor (see §5), ahead of naive previous and of Ridge. For lap time and wear, **naive previous** is best. Learned models are **not** called “good” unless they beat naive previous on the same rows.

## 8. Results per race (LORO test fold)

{_md_table(
    ["track", "session_uid", "n", "lt naive s", "lt ridge s", "lt RF s", "lt HGB s", "wear naive", "wear ridge", "fuel naive", "fuel ridge"],
    per_race_rows,
)}

Unseen-track LORO is a harsh test for **absolute** lap time. Models are allowed to use `lap_time_ms` at L so they can learn a residual; if they still lose to naive, that is reported.

## 9. Decision Engine

Separate module. ML never emits an action.

Version `{cfg.get("version")}`. Pit loss **{cfg.get("pit_loss_ms")} ms** (PHASE 2.1 typical clean stop, not fitted per race).

Weights (not optimised on these seven races):

```
{json.dumps(cfg.get("weights"), indent=2)}
```

BOX vs STAY_OUT: STAY_OUT is the reference (score 0). BOX must beat 0 after `tyre_benefit_age + tyre_benefit_wear − pit_loss − position_risk`. PUSH / MANAGE / ATTACK / DEFEND are modes on top of staying out. If BOX is not selected and no mode clears `min_mode_score` ({cfg.get("min_mode_score")}), the action is STAY_OUT. Ties inside `tie_margin` prefer STAY_OUT.

NOT_AVAILABLE: non-green laps (outlap / inlap / pit / SC / untimed).

ATTACK/DEFEND use `end_position` and, when loaded, OBSERVED `avg_delta_to_front_ms` at L. Historical pit strategy is **not** an input.

## 10. Decisions produced

Replay rows: **{n_rows}**. Green laps: **{summary.get("n_green")}**.

{_md_table(["action", "count"], action_rows)}

Per race:

{chr(10).join(track_action_lines) if track_action_lines else "(none)"}

Always-STAY_OUT baseline counts: `{summary.get("always_stay_out_counts")}`.

Historical strategy (eval-only): `{summary.get("historical_strategy_counts")}`.

BOX on green: {summary.get("box_on_green")}. Historical BOX on green: {summary.get("historical_box_on_green")}. BOX and pit within next 3 laps: {summary.get("box_and_pit_within_3")} (reference tally, **not** a correctness label). Engine did not BOX but history boxed: {summary.get("non_box_but_historical_box")}.

## 11. Confidence

Not a probability. Mean of:

1. Race State completeness ratio
2. Fraction of ML features that are non-NULL at L
3. `1 / (1 + train_MAE / scale)` with scale 1000 ms / 0.5 wear % / 0.15 kg
4. Margin between the top two action scores, clipped to [0, 1]

Mean confidence on replay: **{_fmt(summary.get("mean_confidence"))}**. High train MAE lowers term 3.

## 12. Replay

```
python -m telemetry.decision_replay --all-races
python -m telemetry.decision_replay --session-uid <uid>
```

At lap L: `build_race_state` and `extract_features` receive only laps `1..L`. `decide()` is called. Evaluation is attached afterwards from the full session. Models for session S are the LORO bundle trained on the other six races.

## 13. Post-hoc evaluation

The evaluator may read L+1. The engine may not.

Observed fields: next lap time, green flag, wear delta, fuel, position, pit on L+1 / L+2 / window of 3, pace delta, position delta. Position delta is **descriptive** — a gain does not mark the decision correct.

Replay-time MAE (LORO Ridge vs naive, **only comparable green L+1**; pit resets excluded from wear):

```
{json.dumps(to_jsonable(replay_ml), indent=2)}
```

{summary.get("utility_caveat")}

## 14. Interesting cases

{chr(10).join(interesting_lines) if interesting_lines else "(none auto-selected)"}

## 15. Model failures

{chr(10).join('- ' + f for f in failures) if failures else "No learned model was worse than naive previous on pooled LORO (unusual; still treat as PoC)."}

Random Forest / HGB on seven unseen-track folds often overfit absolute scale. Negative results are expected and are not hidden.

## 16. Dataset limits

- Seven races, one per track, player car only (`vehicle_idx` 21).
- LORO **is** a new circuit each fold. Residual models can still work; track-identity models would not.
- No remaining-lap / total-distance fuel window in Race State, so MANAGE_FUEL cannot use “fuel to the flag”.
- Safety Car and pit laps are excluded from targets; they are NOT_AVAILABLE at decision time.
- `is_valid` is not FIA validity.
- Dual in+out flags stay as stored.
- Gaps exist in `lap_feature` but were **not** used as ML features.
- n ≈ 326 labelled green→green pairs. That is enough for Ridge vs naive, not for a general Race Engineer.

## 17. Conclusion

These four claims are separate:

1. **ML vs baseline (lap time):** {_beats_line(agg, "next_lap_time_ms")}
2. **ML vs baseline (tyre):** {_beats_line(agg, "next_wear_delta")}
3. **ML vs baseline (fuel):** {_beats_line(agg, "next_fuel_kg")}
4. **Decision Engine produces decisions:** {"yes" if de_produces else "no"} ({n_rows} replay rows). **Utility vs always-STAY_OUT:** {utility}

{chr(10).join(ml_beats + ml_fails)}

This is a **proof of concept**, not a claim that the stack is ready to call a race.

## Example decision (first green lap with a non-STAY_OUT action, else last row)

```json
{example_json}
```
"""


def _pick_example(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    for r in rows:
        if r.get("action") not in ("STAY_OUT", "NOT_AVAILABLE", "NO_ACTION") and (
            (r.get("evaluation") or {}).get("always_stay_out_baseline") == "STAY_OUT"
        ):
            return r
    return rows[-1] if rows else {}


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="PHASE 4 historical replay (read-only).")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--session-uid", type=int)
    g.add_argument("--all-races", action="store_true")
    p.add_argument("--write-report", action="store_true", help="Write Backend/PHASE_4_VALIDATION.md")
    p.add_argument("--write-artifacts", action="store_true", help="Write models/phase4/*.json")
    p.add_argument(
        "--compare-scoring",
        action="store_true",
        help="Replay Ridge-scored vs naive-scored modes; does not overwrite Phase 4 artifacts.",
    )
    p.add_argument(
        "--compare-driving-modes",
        action="store_true",
        help="Replay legacy v2 mode rules vs v3 fuel-to-finish / ATTACK trend / tyre-obs guard.",
    )
    p.add_argument(
        "--compare-fallback-box",
        action="store_true",
        help="Replay Ridge-heuristic optional BOX vs degraded no-optional fallback.",
    )
    p.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Write isolated replay comparison JSON here. Does not touch models/phase4/metrics.json.",
    )
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def load_recovery_fixture(path: Path) -> dict[str, Any]:
    """Load a small session-recovery script. Does not open the database.

    The fixture is an object with a ``steps`` list. It is a derived slice of a
    recorded session, not a raw UDP dump, and it does not call Phase 5.
    """
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("steps"), list):
        raise ValueError(f"recovery fixture {path} needs an object with steps")
    return payload


def assert_unique_lap_decisions(keys: Sequence[tuple[Any, Any]]) -> None:
    """``(session_uid, lap)`` may be decided once. A repeat is a recovery failure."""
    seen: set[tuple[Any, Any]] = set()
    for key in keys:
        if key in seen:
            raise AssertionError(f"duplicate lap decision {key}")
        seen.add(key)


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
    logger.info("loaded %s snapshots; fitting LORO + holdout", len(snaps))
    result = evaluate_corpus(snaps)
    payload = result["payload"]
    folds_by_session = {f.test_session_uid: f for f in result["loro"]["folds"]}
    conn = connect()
    try:
        gap_map = load_gap_map(conn)
        total_laps_map = load_total_laps_map(conn)
    finally:
        conn.close()
    only = None if args.all_races else args.session_uid
    if args.compare_scoring or args.compare_driving_modes or args.compare_fallback_box:
        if args.write_report or args.write_artifacts:
            logger.error("comparison flags refuse --write-report/--write-artifacts")
            return 2
        if args.compare_fallback_box:
            comparison = compare_fallback_box(
                snaps, folds_by_session, gap_map, total_laps_map, only_session=only
            )
            out_name = "replay_fallback_box.json"
        elif args.compare_driving_modes:
            comparison = compare_driving_modes(
                snaps, folds_by_session, gap_map, total_laps_map, only_session=only
            )
            out_name = "replay_driving_modes_v2_vs_v3.json"
        else:
            comparison = compare_mode_scoring(snaps, folds_by_session, gap_map, only_session=only)
            out_name = "replay_naive_vs_ridge.json"
        print(json.dumps(to_jsonable(comparison), indent=2))
        if args.output_dir is not None:
            out_dir = Path(args.output_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            path = out_dir / out_name
            path.write_text(json.dumps(to_jsonable(comparison), indent=2), encoding="utf-8")
            logger.info("wrote %s", path)
        return 0
    rows = replay_all(snaps, folds_by_session, gap_map, only_session=only)
    summary = summarise_replay(rows)
    replay_ml = ml_error_on_evaluated(rows)
    logger.info(
        "replay n=%s green=%s actions=%s mean_conf=%s",
        summary.get("n_decisions"),
        summary.get("n_green"),
        summary.get("action_counts"),
        summary.get("mean_confidence"),
    )
    print(json.dumps(to_jsonable({"summary": summary, "replay_ml": replay_ml}), indent=2))
    if args.session_uid is not None and rows:
        print(json.dumps(to_jsonable(rows[-1]), indent=2, default=str))
    if args.write_artifacts:
        path = write_metrics_artifact(payload)
        logger.info("wrote %s", path)
    if args.write_report:
        example = _pick_example(rows)
        text = render_phase4_report(
            payload=payload,
            summary=summary,
            replay_ml=replay_ml,
            n_rows=len(rows),
            example=example,
        )
        path = find_backend_dir() / "PHASE_4_VALIDATION.md"
        path.write_text(text, encoding="utf-8")
        logger.info("wrote %s", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
