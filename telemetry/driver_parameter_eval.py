"""
PHASE 7.3 experiment runner.

CLI (from the Backend directory)::

    python -m telemetry.driver_parameter_eval
"""
from __future__ import annotations

import argparse
import logging
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from telemetry.lap_builder import find_backend_dir
from telemetry.personalized_ml import (
    _eligible_dev_races,
    chronological_races,
    load_corpus_from_db,
    protected_fingerprint,
    select_profile_history,
)
from telemetry.driver_parameter_model import (
    PHASE5_ASSESSMENT,
    SCHEMA_VERSION,
    artifact_dir,
    code_hash,
    estimate_profile,
    evaluate_ablation,
    recommend,
)
from telemetry.strategy_model import write_json

logger = logging.getLogger("telemetry.driver_parameter_eval")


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


def parameter_definitions() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "parameters": {
            "slope_global_ms": {
                "unit": "ms/lap",
                "meaning": "Lap-weighted mean of per-stint OLS slopes on fuel-corrected time vs tyre age.",
            },
            "slope_by_softness": {
                "unit": "ms/lap",
                "meaning": "Partial pooling of compound-softness slopes toward the global mean (n0=2).",
            },
            "wear_global_pct": {"unit": "%/lap", "meaning": "Median usable per-lap tyre wear."},
            "fuel_kg": {"unit": "kg/lap", "meaning": "Median green-lap fuel consumption."},
            "residual_mad_ms": {
                "unit": "ms",
                "meaning": "MAD of fuel-and-age detrended green-lap residuals. Used for intervals, not the point forecast.",
            },
            "fresh_tyre_offset_ms": {
                "unit": "ms",
                "meaning": "First green laps after a stop minus later-stint projection. Race starts excluded. Applied only if identifiable.",
            },
            "intensity_wear_corr": {
                "unit": "pearson_r",
                "meaning": "Uncontrolled correlation. Never used as a wear multiplier without circuit/compound residualization.",
            },
        },
        "adaptation": {
            "when": "after a completed stint of ≥5 clean laps",
            "update": "one-observation shrinkage into compound and global slope/wear/fuel",
            "anomaly": "stint slope farther than 3× robust scale from historical global is ignored",
            "reset": "stint-local tracking resets on pit; persistent driver means are kept",
            "vs_phase5": "Phase 5 already blends live slope inside a stint. D only updates the prior between stints.",
        },
        "phase5_assessment": PHASE5_ASSESSMENT,
    }


def _md_table(title: str, table: dict[str, Any], unit: str) -> list[str]:
    lines = [
        f"### {title}",
        "",
        f"Predictions: {table.get('n_predictions', table.get('n'))} · races: {table.get('n_races')}",
        "",
        f"| Approach | MAE ({unit}) | Bias | Median abs | P90 | RMSE | Δ vs A |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    labels = {
        "A": "A Phase 5 v2",
        "B": "B reduced-history prior",
        "C": "C historical driver params",
        "D": "D C + live stint adapt",
    }
    for app in ("A", "B", "C", "D"):
        b = table.get(app) or {}
        lines.append(
            f"| {labels[app]} | {_fmt(b.get('mae'))} | {_fmt(b.get('bias'))} | {_fmt(b.get('median_abs'))} | "
            f"{_fmt(b.get('p90_abs'))} | {_fmt(b.get('rmse'))} | {_fmt(b.get('mae_delta_vs_A'))} |"
        )
    lines.append("")
    for app in ("B", "C", "D"):
        vs = (table.get(app) or {}).get("vs_A") or {}
        lines.append(
            f"- {app} vs A race-clustered MAE diff {_fmt(vs.get('mean_mae_diff'))} "
            f"(SE {_fmt(vs.get('se'))}, CI {vs.get('ci95')}, n={vs.get('n_races')})."
        )
    lines.append("")
    return lines


def render_summary(results: dict[str, Any]) -> str:
    rec = results.get("recommendation") or recommend(results)
    ds = results.get("dataset") or {}
    pace1 = ((results.get("pace") or {}).get("1") or {})
    wear1 = ((results.get("wear") or {}).get("1") or {})
    fuel1 = ((results.get("fuel") or {}).get("1") or {})
    burn = ((results.get("fuel_burn") or {}).get("1") or {})
    lines = [
        "# Phase 7.3 — Driver-Specific Parameter Model",
        "",
        f"Generated `{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}`. "
        "Offline. Phase 5 v2, live strategy, Driver DNA JSON, ns1 freeze, and Phase 7.2 artifacts are unchanged.",
        "",
        "## Architecture assessment",
        "",
        PHASE5_ASSESSMENT["one_driver"],
        "",
        "Phase 5 already personalizes this corpus:",
        "",
    ]
    for k, v in PHASE5_ASSESSMENT["already_driver_specific"].items():
        lines.append(f"- **{k}**: {v}")
    lines += [
        "",
        "This experiment adds explicit parameters Phase 5 does not store: hierarchical compound slope, "
        "residual MAD, fresh-tyre offset, and between-stint adaptation. Intensity is measured but not "
        "applied to wear unless identifiable after circuit/compound control (it is not).",
        "",
        "## Dataset",
        "",
        f"- Eligible races: {ds.get('n_races')}",
        f"- Player laps: {ds.get('n_player_laps')} (green {ds.get('n_green')})",
        f"- Causal predictions: {results.get('n_predictions')}",
        f"- C/D folds with ≥5 earlier races: {results.get('n_cd_folds')} / {results.get('n_eval_folds')}",
        f"- Circuits: {', '.join(results.get('circuits') or []) or '—'}",
        "",
        "Exploratory. Not independent confirmation.",
        "",
        "## Pace — horizon 1",
        "",
    ]
    lines.extend(_md_table("Matched A/B/C/D", pace1.get("abcd_matched") or {}, "ms/lap"))
    lines.extend(_md_table("Broader A/B", pace1.get("ab_all") or {}, "ms/lap"))
    for h in (3, 5):
        block = ((results.get("pace") or {}).get(str(h)) or {}).get("abcd_matched") or {}
        lines.extend(_md_table(f"Matched horizon {h}", block, "ms/lap"))
    lines += ["## Wear — horizon 1", ""]
    lines.extend(_md_table("Matched wear_end_pct", wear1.get("abcd_matched") or {}, "percent"))
    lines += ["## Fuel", ""]
    lines.extend(_md_table("Matched fuel_end_kg h=1", fuel1.get("abcd_matched") or {}, "kg"))
    lines.extend(_md_table("Matched next-lap burn h=1", burn.get("abcd_matched") or {}, "kg"))
    lines += ["## Future-stint slope (OLS of held-out stint)", ""]
    lines.extend(_md_table("Stint slope ms/lap", results.get("stint_slope") or {}, "ms/lap"))
    stab = results.get("parameter_stability") or {}
    lines += ["## Parameter stability (sliding causal windows)", "", "| Parameter | n | mean | std | min | max | ident. rate |", "|---|---:|---:|---:|---:|---:|---:|"]
    for key in ("slope_global_ms", "wear_global_pct", "fuel_kg", "residual_mad_ms", "fresh_offset_ms"):
        b = stab.get(key) or {}
        lines.append(
            f"| {key} | {b.get('n', 0)} | {_fmt(b.get('mean'))} | {_fmt(b.get('std'))} | "
            f"{_fmt(b.get('min'))} | {_fmt(b.get('max'))} | {_fmt(b.get('identifiable_rate'), 2)} |"
        )
    lines += ["", stab.get("note") or "", ""]
    loo = stab.get("leave_one_calibration_race") or {}
    if loo.get("n_refits"):
        lines += [
            "## Leave-one-calibration-race-out",
            "",
            f"Refits: {loo.get('n_refits')} on {loo.get('n_races')} races (remaining ≥5).",
            "",
            "| Parameter | mean |Δ| | max |Δ| | min Δ | max Δ |",
            "|---|---:|---:|---:|---:|",
        ]
        for key, b in (loo.get("summary") or {}).items():
            lines.append(
                f"| {key} | {_fmt(b.get('mean_abs_delta'))} | {_fmt(b.get('max_abs_delta'))} | "
                f"{_fmt(b.get('min_delta'))} | {_fmt(b.get('max_delta'))} |"
            )
        lines += ["", loo.get("note") or "", ""]
    lines += ["## Recommendation", "", f"**{rec.get('choice')}. {rec.get('label')}**", "", rec.get("rule") or "", ""]
    lp = results.get("last_profile") or {}
    if lp:
        lines += ["## Last causal historical profile (held-out last race's calibration set)", ""]
        for key in ("slope_global_ms", "wear_global_pct", "fuel_kg", "residual_mad_ms", "fresh_offset_ms", "intensity_median", "intensity_wear_corr"):
            est = lp.get(key) or {}
            lines.append(
                f"- **{key}**: value={est.get('value')} {est.get('unit')} · n={est.get('n')} · "
                f"identifiable={est.get('identifiable')} · {est.get('notes') or est.get('method')}"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_artifacts(results: dict[str, Any], *, output: Path, fingerprint_before: dict, fingerprint_after: dict, historical_model: Optional[dict]) -> None:
    output.mkdir(parents=True, exist_ok=True)
    rec = results.get("recommendation") or recommend(results)
    root = find_backend_dir()
    write_json(
        output / "experiment_manifest.json",
        {
            "schema_version": SCHEMA_VERSION,
            "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "git": {
                "branch": _git(["rev-parse", "--abbrev-ref", "HEAD"], root),
                "commit": _git(["rev-parse", "HEAD"], root),
                "main": _git(["rev-parse", "main"], root),
                "dirty": bool(_git(["status", "--porcelain"], root)),
            },
            "code_sha256": code_hash(),
            "phase5_baseline": "phase5_v2",
            "production_unchanged": fingerprint_before == fingerprint_after,
            "fingerprint_before": fingerprint_before,
            "fingerprint_after": fingerprint_after,
            "phase7_2_untouched": True,
            "writes": {
                "operational_tables": False,
                "active_json": False,
                "driver_dna_v1": False,
                "personalized_ml_v1": False,
                "ns1_validation": False,
            },
            "independent_confirmation": False,
        },
    )
    write_json(output / "parameter_definitions.json", parameter_definitions())
    write_json(output / "historical_driver_model.json", historical_model)
    write_json(
        output / "ablation_comparison.json",
        {
            "pace": results.get("pace"),
            "wear": results.get("wear"),
            "fuel": results.get("fuel"),
            "fuel_burn": results.get("fuel_burn"),
            "stint_slope": results.get("stint_slope"),
            "recommendation": rec,
        },
    )
    write_json(
        output / "per_race_metrics.json",
        {
            "pace_h1": ((results.get("pace") or {}).get("1") or {}).get("per_race_matched"),
            "fold_meta": results.get("fold_meta"),
        },
    )
    write_json(output / "parameter_stability.json", results.get("parameter_stability"))
    (output / "SUMMARY.md").write_text(render_summary(results), encoding="utf-8")
    write_json(output / "full_results.json", {k: v for k, v in results.items() if k != "fold_meta"})
    if (output / "active.json").exists():
        raise AssertionError("driver parameter model must not create active.json")
    logger.info("wrote artifacts under %s", output)


def run(*, output_dir: Optional[Path] = None, root: Optional[Path] = None) -> dict[str, Any]:
    base = root or find_backend_dir()
    out = Path(output_dir) if output_dir else artifact_dir(base)
    before = protected_fingerprint(base)
    corpus = load_corpus_from_db(base)
    results = evaluate_ablation(corpus)
    races = _eligible_dev_races(corpus)
    selected = select_profile_history(chronological_races(races))
    historical = None if selected is None else estimate_profile(selected).public()
    if historical:
        historical["note"] = (
            "Illustrative profile from the most recent 5–7 eligible development races. "
            "Ablation folds never read this file; they rebuild from earlier races only."
        )
    write_artifacts(
        results,
        output=out,
        fingerprint_before=before,
        fingerprint_after=protected_fingerprint(base),
        historical_model=historical,
    )
    after = protected_fingerprint(base)
    if before != after:
        raise AssertionError("protected production/ns1/DNA files changed")
    print(render_summary(results))
    rec = results["recommendation"]
    print(f"Artifacts: {out}")
    print(f"Recommendation: {rec['choice']}. {rec['label']}")
    return results


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description="PHASE 7.3 driver-parameter ablation.")
    p.add_argument("--output-dir", type=Path, default=None)
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    run(output_dir=args.output_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
