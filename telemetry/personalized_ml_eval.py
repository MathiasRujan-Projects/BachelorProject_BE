"""
PHASE 7.2 experiment runner.

Loads the locked ns1 development corpus (read-only), runs the causal A/B/C/D
comparison, and writes artifacts under models/phase7/personalized_ml_v1/.

Does not write operational telemetry tables, active.json, Driver DNA v1, or
ns1 validation files.

CLI (from the Backend directory)::

    python -m telemetry.personalized_ml_eval
    python -m telemetry.personalized_ml_eval --output-dir models/phase7/personalized_ml_v1
"""
from __future__ import annotations

import argparse
import logging
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from telemetry.driver_dna import DIMENSIONS
from telemetry.lap_builder import find_backend_dir
from telemetry.ml_models import to_jsonable
from telemetry.personalized_ml import (
    BOX_THRESHOLD_MS,
    HORIZONS,
    PHASE5_BASELINE,
    PRACTICAL_PACE_MAE_MS,
    SCHEMA_VERSION,
    artifact_dir,
    code_hash,
    dump_corrector,
    evaluate_corpus,
    load_corpus_from_db,
    protected_fingerprint,
    recommend,
)
from telemetry.strategy_model import write_json

logger = logging.getLogger("telemetry.personalized_ml_eval")


def _git(args: Sequence[str], cwd: Path) -> str:
    try:
        out = subprocess.check_output(["git", *args], cwd=cwd, stderr=subprocess.DEVNULL)
        return out.decode("utf-8", errors="replace").strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _fmt(v: Any, nd: int = 1) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    return str(v)


def _pct(v: Any) -> str:
    if v is None:
        return "—"
    return f"{100.0 * float(v):.1f}%"


def feature_definitions() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "phase5_baseline": PHASE5_BASELINE,
        "note": "Features at lap L use telemetry through completed lap L only.",
        "behavior": {
            "window": "last 3 green laps of the current stint through L",
            "throttle_full_pct": "mean pct_full_throttle",
            "brake_heavy_pct": "mean pct_heavy_brake",
            "coast_pct": "mean pct_coasting",
            "steer_rms": "mean steering_smoothness_rms (rad/s)",
            "intensity": "DNA intensity mix of throttle and heavy brake",
            "pace_cv": "coefficient of variation of recent green lap times",
            "wear_delta_pct": "mean observed per-lap wear in the window",
            "missing_behavior": "1 if the window has no driver-input rows",
        },
        "historical_profile": {
            "source": "reconstructed with driver_dna.build_profile from earlier eligible races",
            "min_races": 5,
            "max_races": 7,
            "selection": "most recent 5–7 eligible earlier races; never the stored seven-race JSON",
            "features": list(DIMENSIONS),
            "archetype_label_used": False,
        },
        "targets": {
            "pace": "mean lap time over horizon h (ms / lap); residual = true - phase5",
            "wear": "wear_end_pct at L+h; residual = true - phase5",
        },
        "model": {
            "type": "Ridge residual correction",
            "alpha": 10.0,
            "preprocessing": "median impute + StandardScaler fit on earlier races only",
            "pace_clip_ms": 800.0,
            "wear_clip_pct": 1.5,
            "fallback": "correction = 0 (or B for D when profile history is missing)",
        },
    }


def experiment_manifest(root: Path, fingerprint_before: dict[str, Any], fingerprint_after: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "git": {
            "branch": _git(["rev-parse", "--abbrev-ref", "HEAD"], root),
            "commit": _git(["rev-parse", "HEAD"], root),
            "main": _git(["rev-parse", "main"], root),
            "dirty": bool(_git(["status", "--porcelain"], root)),
        },
        "code_sha256": code_hash(),
        "phase5_baseline": PHASE5_BASELINE,
        "protocol": "forward_chronological_race_held_out",
        "ns1_cutoff": "locked development_session_uids; post-cutoff races excluded from this experiment",
        "production_unchanged": fingerprint_before == fingerprint_after,
        "fingerprint_before": fingerprint_before,
        "fingerprint_after": fingerprint_after,
        "writes": {
            "operational_tables": False,
            "active_json": False,
            "driver_dna_v1": False,
            "ns1_validation": False,
        },
        "independent_confirmation": False,
    }


def _md_approach_table(title: str, table: dict[str, Any], unit: str) -> list[str]:
    lines = [
        f"### {title}",
        "",
        f"Predictions: {table.get('n_predictions')} · races: {table.get('n_races')} · stints: {table.get('n_stints')}",
        "",
        f"| Approach | MAE ({unit}) | Bias | Median abs | P90 abs | RMSE | Coverage | ΔMAE vs A | Rel |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    labels = {"A": "A Phase 5 v2", "B": "B + current inputs", "C": "C + historical DNA", "D": "D combined", "persist": "Wear persistence"}
    for app in ("A", "B", "C", "D"):
        b = table.get(app) or {}
        lines.append(
            f"| {labels[app]} | {_fmt(b.get('mae'))} | {_fmt(b.get('bias'))} | {_fmt(b.get('median_abs'))} | "
            f"{_fmt(b.get('p90_abs'))} | {_fmt(b.get('rmse'))} | {_fmt(b.get('coverage'), 2)} | "
            f"{_fmt(b.get('mae_delta_vs_A'))} | {_fmt(b.get('mae_rel_vs_A'), 3)} |"
        )
    if "persist" in table:
        b = table["persist"]
        lines.append(
            f"| {labels['persist']} | {_fmt(b.get('mae'))} | {_fmt(b.get('bias'))} | {_fmt(b.get('median_abs'))} | "
            f"{_fmt(b.get('p90_abs'))} | {_fmt(b.get('rmse'))} | — | — | — |"
        )
    lines.append("")
    for app in ("B", "C", "D"):
        vs = (table.get(app) or {}).get("vs_A") or {}
        lines.append(
            f"- {app} vs A race-clustered MAE difference: {_fmt(vs.get('mean_mae_diff'))} "
            f"(SE {_fmt(vs.get('se'))}, CI {vs.get('ci95')}, n_races={vs.get('n_races')})."
        )
    lines.append("")
    return lines


def render_summary(results: dict[str, Any], rec: dict[str, Any]) -> str:
    ds = results.get("dataset") or {}
    pace1 = ((results.get("pace") or {}).get("1") or {})
    wear1 = ((results.get("wear") or {}).get("1") or {})
    matched = pace1.get("abcd_matched") or {}
    ab = pace1.get("ab_all") or {}
    lines = [
        "# Phase 7.2 — Personalized ML Forecasting",
        "",
        f"Generated `{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}`. "
        "Offline experiment. Phase 5 v2, live decisions, Driver DNA v1 JSON, and ns1 freeze are unchanged.",
        "",
        "## Protocol",
        "",
        "- Forward-chronological, race-held-out.",
        "- Phase 5 prior, scalers and residual models fitted on earlier races only.",
        "- Historical Driver DNA rebuilt from the most recent 5–7 earlier eligible races. "
        "The stored seven-race profile is not an input.",
        "- Locked ns1 development sessions only. Synthetic Barcelona sessions excluded.",
        "- Residual Ridge (α = 10), predefined. Exploratory; not independent confirmation.",
        f"- Practical bar: {PRACTICAL_PACE_MAE_MS:.0f} ms MAE vs Phase 5 on matched h=1 pace, "
        "with race-clustered CI excluding zero.",
        "",
        "## Dataset",
        "",
        f"- Locked development UIDs: {ds.get('n_development_uids_locked')}",
        f"- Eligible races used: {ds.get('n_training_eval_races')}",
        f"- Player laps: {ds.get('n_player_laps')} (green {ds.get('n_green_laps')})",
        f"- Player snapshots: {ds.get('n_player_snapshots')}",
        f"- Excluded sessions: {ds.get('n_races_excluded')}",
        f"- Circuits: {', '.join(results.get('circuits') or []) or '—'}",
        f"- Compounds: {', '.join(results.get('compounds') or []) or '—'}",
        f"- Causal predictions (all horizons): {results.get('n_predictions')}",
        f"- Folds with historical profile (C/D): {results.get('n_cd_folds')} / {results.get('n_eval_folds')}",
        "",
        results.get("one_driver_limitation") or "",
        "",
        "## Pace — horizon 1 (matched C/D folds)",
        "",
    ]
    lines.extend(_md_approach_table("Matched A/B/C/D", matched, "ms/lap"))
    lines.extend(_md_approach_table("Broader A/B coverage (all chronological folds)", ab, "ms/lap"))
    lines += [
        "Anomaly-filtered matched table drops rows where |true − Phase 5| ≥ 2500 ms. "
        "That filter is documented sensitivity, not the primary result.",
        "",
    ]
    lines.extend(
        _md_approach_table(
            "Matched, anomaly-filtered",
            pace1.get("abcd_matched_no_anomaly") or {},
            "ms/lap",
        )
    )
    for h in (3, 5):
        block = ((results.get("pace") or {}).get(str(h)) or {}).get("abcd_matched") or {}
        lines.extend(_md_approach_table(f"Matched horizon {h} mean pace", block, "ms/lap"))

    lines += ["## Tyre wear — horizon 1 (matched)", ""]
    lines.extend(_md_approach_table("Matched wear_end_pct", wear1.get("abcd_matched") or {}, "percent"))

    stab = results.get("profile_stability") or {}
    lines += ["## Profile feature stability (sliding causal windows)", ""]
    lines.append("| Dimension | n | mean | std | min | max | range | identifiable |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---|")
    for k in DIMENSIONS:
        b = stab.get(k) or {}
        lines.append(
            f"| {k} | {b.get('n', 0)} | {_fmt(b.get('mean'))} | {_fmt(b.get('std'))} | "
            f"{_fmt(b.get('min'))} | {_fmt(b.get('max'))} | {_fmt(b.get('range'))} | {b.get('identifiable')} |"
        )
    lines += ["", stab.get("aggressiveness", {}).get("note") or "", ""]

    strat = results.get("strategy_sensitivity") or {}
    lines += [
        "## Strategy sensitivity (offline, unmatched to pit-window calibration)",
        "",
        strat.get("note") or "",
        "",
        f"Reference BOX threshold (locked phase5_v2 ns1-dev cal): {BOX_THRESHOLD_MS:.1f} ms.",
        "",
    ]
    for app, block in (strat.get("approaches") or {}).items():
        lines.append(
            f"- {app}: mean h=1 correction {_fmt(block.get('mean_h1_correction_ms'))} ms; "
            f"mean |10-lap cost| proxy {_fmt(block.get('mean_10lap_cost_delta_ms'))} ms; "
            f"fraction |10×correction| > BOX {_fmt(block.get('frac_10lap_abs_gt_box'), 3)}."
        )
    lines += [
        "",
        "## Recommendation",
        "",
        f"**{rec.get('choice')}. {rec.get('label')}**",
        "",
        rec.get("rule") or "",
        "",
        "This is not independent confirmation. Descriptive Driver DNA, predictive personalization, "
        "and strategic personalization are separate claims. A negative prediction result means "
        "Phase 5 already captures most of the useful information in this one-driver corpus.",
        "",
    ]
    return "\n".join(lines).rstrip() + "\n"


def write_artifacts(
    results: dict[str, Any],
    *,
    output: Path,
    fingerprint_before: dict[str, Any],
    fingerprint_after: dict[str, Any],
    last_correctors: Optional[dict[str, Any]] = None,
) -> dict[str, str]:
    output.mkdir(parents=True, exist_ok=True)
    rec = recommend(results)
    objects = dict(last_correctors or results.get("_last_corrector_objects") or {})
    serializable = {k: v for k, v in results.items() if not str(k).startswith("_")}
    paths = {
        "experiment_manifest.json": experiment_manifest(find_backend_dir(), fingerprint_before, fingerprint_after),
        "dataset_summary.json": results.get("dataset"),
        "feature_definitions.json": feature_definitions(),
        "model_comparison.json": {
            "pace": serializable.get("pace"),
            "wear": serializable.get("wear"),
            "recommendation": rec,
            "independent_confirmation": False,
        },
        "per_race_metrics.json": {
            "pace_h1": ((results.get("pace") or {}).get("1") or {}).get("per_race_matched"),
            "wear_h1": ((results.get("wear") or {}).get("1") or {}).get("per_race_matched"),
            "fold_meta": results.get("fold_meta"),
        },
        "per_compound_metrics.json": {
            "pace_h1": ((results.get("pace") or {}).get("1") or {}).get("per_compound_matched"),
            "wear_h1": ((results.get("wear") or {}).get("1") or {}).get("per_compound_matched"),
            "per_circuit_pace_h1": ((results.get("pace") or {}).get("1") or {}).get("per_circuit_matched"),
        },
        "profile_stability.json": results.get("profile_stability"),
        "strategy_sensitivity.json": results.get("strategy_sensitivity"),
        "corrector_log.json": results.get("correctors"),
    }
    written: dict[str, str] = {}
    for name, payload in paths.items():
        path = write_json(output / name, payload)
        written[name] = str(path)
    summary = render_summary(results, rec)
    (output / "SUMMARY.md").write_text(summary, encoding="utf-8")
    written["SUMMARY.md"] = str(output / "SUMMARY.md")
    fitted = output / "fitted"
    n_dump = 0
    for key, corr in objects.items():
        if not hasattr(corr, "predict"):
            continue
        dump_corrector(corr, fitted / f"{key}.joblib")
        n_dump += 1
    written["fitted_count"] = str(n_dump)
    if (output / "active.json").exists():
        raise AssertionError("personalized ML must not create active.json")
    write_json(output / "recommendation.json", rec)
    written["recommendation.json"] = str(output / "recommendation.json")
    write_json(
        output / "full_results.json",
        {k: v for k, v in serializable.items() if k != "correctors"},
    )
    written["full_results.json"] = str(output / "full_results.json")
    logger.info("wrote %s artifacts under %s", len(written), output)
    return written


def run(*, output_dir: Optional[Path] = None, root: Optional[Path] = None) -> dict[str, Any]:
    base = root or find_backend_dir()
    out = Path(output_dir) if output_dir else artifact_dir(base)
    before = protected_fingerprint(base)
    corpus = load_corpus_from_db(base)
    results = evaluate_corpus(corpus)
    rec = recommend(results)
    results["recommendation"] = rec
    # Re-bind last_correctors from evaluate via a second pass is unnecessary;
    # evaluate_corpus already stores public last_correctors. Dump skipped unless objects remain.
    write_artifacts(results, output=out, fingerprint_before=before, fingerprint_after=protected_fingerprint(base))
    after = protected_fingerprint(base)
    if before != after:
        raise AssertionError("protected production/ns1/DNA files changed during the experiment")
    if (base / "models" / "phase6" / "next_stint" / "active.json").exists():
        raise AssertionError("next_stint/active.json must not exist")
    print(render_summary(results, rec))
    print(f"Artifacts: {out}")
    print(f"Recommendation: {rec['choice']}. {rec['label']}")
    return results


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="PHASE 7.2 personalized ML offline experiment.")
    p.add_argument("--output-dir", type=Path, default=None)
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    run(output_dir=args.output_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
