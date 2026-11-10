"""
PHASE 7.4 evaluations.

Track A: real human chronological held-out.
Track B: Barcelona synthetic scenarios (same-track controlled tests).

Never writes Postgres. Never promotes models. Never mixes tracks into one headline.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np

from telemetry.driver_dna import list_eligible_races, parse_uid, uid_str
from telemetry.driver_model_lifecycle import (
    KIND_SYNTHETIC,
    artifacts_root,
    adaptation_trace,
    calibrate,
    compare_models,
    inspect_prior,
    load_model_prior,
    load_snaps_for_uids,
    shadow_prediction,
    traces_for_race,
)
from telemetry.lap_builder import find_backend_dir
from telemetry.ml_models import to_jsonable
from telemetry.race_state import LapSnapshot, is_green_lap, snapshots_from_db
from telemetry.strategy_benchmark import production_fingerprint
from telemetry.strategy_model import _phase5_prediction, fit_prior, horizon_target
from telemetry.synthetic_race import (
    C2,
    C3,
    SCENARIO_IDS,
    STYLES,
    SYNTHETIC_SESSION_BASE,
    HistoricalCalibration,
    ScenarioSpec,
    attach_derived,
    calibrate_barcelona,
    generate_fixed_race,
    initial_world,
    pack_race,
    scenario_specs,
    snapshots_only,
    step_lap,
)
from telemetry.synthetic_race_replay import (
    build_engineer_context,
    replay_closed_loop,
    replay_fixed,
)

logger = logging.getLogger("telemetry.driver_model_eval")

PIT_VARIANTS: tuple[tuple[tuple[int, ...], tuple[int, ...]], ...] = (
    ((22,), (C3,)),
    ((16, 38), (C2, C3)),
    ((30,), (C3,)),
)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(to_jsonable(payload), indent=2) + "\n", encoding="utf-8")


def _write_md(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.rstrip() + "\n", encoding="utf-8")


def _mae(pairs: Sequence[tuple[float, float]]) -> Optional[float]:
    if not pairs:
        return None
    return float(np.mean([abs(a - b) for a, b in pairs]))


def _race_stats(snaps: Sequence[LapSnapshot]) -> dict[str, Any]:
    green = [s for s in snaps if is_green_lap(s) and s.lap_time_ms]
    times = [float(s.lap_time_ms) for s in green]
    wears = [float(s.wear_delta_avg) for s in green if s.wear_delta_avg is not None]
    fuels = [float(s.fuel_consumed_kg) for s in green if s.fuel_consumed_kg is not None]
    pits = [s.lap_number for s in snaps if s.pit_this_lap]
    return {
        "n_laps": len(snaps),
        "n_green": len(green),
        "lap_time_mean_ms": None if not times else float(np.mean(times)),
        "lap_time_sd_ms": None if len(times) < 2 else float(np.std(times, ddof=1)),
        "wear_mean_pct": None if not wears else float(np.mean(wears)),
        "fuel_mean_kg": None if not fuels else float(np.mean(fuels)),
        "pit_laps": pits,
    }


def synthetic_calibration_specs(style_id: str) -> list[ScenarioSpec]:
    """Same-track variants: different seed, pit schedule and compounds. Not independent humans."""
    base = scenario_specs()[style_id]
    style_i = list(SCENARIO_IDS).index(style_id)
    out: list[ScenarioSpec] = []
    for i, (pits, comps) in enumerate(PIT_VARIANTS):
        uid = SYNTHETIC_SESSION_BASE - 10 - style_i * 3 - i
        out.append(
            replace(
                base,
                scenario_id=f"{style_id}_cal{i + 1}",
                title=f"{base.title} calibration variant {i + 1}",
                seed=int(base.seed) + 1000 * (i + 1),
                session_uid=uid,
                scripted_inlaps=pits,
                compounds_after_stop=comps,
                sc_laps=(),
                notes=(
                    "Same Catalunya physics as the canonical scenarios. Different seed and pit script. "
                    "Not an independent circuit or independent human driver.",
                ),
            )
        )
    return out


def generate_transition_race(
    cal: HistoricalCalibration,
    spec_a: ScenarioSpec,
    spec_b: ScenarioSpec,
    switch_lap: int,
) -> dict[str, Any]:
    spec = replace(
        spec_a,
        scenario_id=f"transition_{spec_a.scenario_id}_to_{spec_b.scenario_id}",
        session_uid=SYNTHETIC_SESSION_BASE - 50,
        seed=spec_a.seed + 777,
        notes=(f"Style {spec_a.style.label} until lap {switch_lap}, then {spec_b.style.label}. Isolated test.",),
    )
    rng_exog = np.random.default_rng(spec.seed)
    rng_tyre = np.random.default_rng(spec.seed + 91)
    world = initial_world(cal, spec)
    raw: list[LapSnapshot] = []
    extras: list[dict[str, Any]] = []
    stop_idx = 0
    for n in range(1, cal.total_laps + 1):
        world.lap_number = n
        active = spec_a if n < switch_lap else spec_b
        step_spec = replace(spec, style=active.style)
        force = n in spec.scripted_inlaps
        nxt_c = None
        if force:
            nxt_c = spec.compounds_after_stop[min(stop_idx, len(spec.compounds_after_stop) - 1)]
            stop_idx += 1
        snap, extra, world = step_lap(
            world, cal, step_spec, rng_exog, rng_tyre, force_inlap=force, next_compound=nxt_c
        )
        raw.append(snap)
        extras.append(extra)
    snaps = attach_derived(raw)
    return pack_race(cal, spec, snaps, extras, mode="transition")


def _eval_forecast(snaps: Sequence[LapSnapshot], prior, horizon: int = 1) -> dict[str, Any]:
    by = {s.lap_number: s for s in snaps}
    pairs: list[tuple[float, float]] = []
    for current in snaps:
        prefix = [s for s in snaps if s.lap_number <= current.lap_number]
        target = horizon_target(current, by, horizon)
        if target is None or target.cum_time_ms is None:
            continue
        pred = shadow_prediction(current, prefix, prior, horizon)
        if pred.get("cum_time_ms") is None:
            continue
        pairs.append((float(pred["cum_time_ms"]), float(target.cum_time_ms)))
    return {"n": len(pairs), "mae_ms": _mae(pairs)}


def run_real_track(backend: Path) -> dict[str, Any]:
    races = [r for r in list_eligible_races() if r.get("eligible") and not r.get("synthetic")]
    races = sorted(races, key=lambda r: (r.get("first_seen_at") or "", r.get("session_uid") or ""))
    out: dict[str, Any] = {
        "track": "real_human",
        "n_eligible": len(races),
        "independent_confirmation": False,
        "exploratory": True,
    }
    if len(races) < 6:
        out["status"] = "insufficient_history"
        out["reason"] = f"need ≥6 eligible real races for two 5-race subsets plus a holdout, got {len(races)}"
        return out
    target = races[-1]
    earlier = races[:-1]
    if len(earlier) < 5:
        out["status"] = "insufficient_history"
        return out
    subset_a = earlier[:5]
    subset_b = earlier[-5:]
    if {r["session_uid"] for r in subset_a} == {r["session_uid"] for r in subset_b}:
        out["status"] = "subsets_not_distinguishable"
        out["reason"] = "only five earlier races; first-5 and last-5 are identical"
    uids_a = [parse_uid(r["session_uid"]) for r in subset_a]
    uids_b = [parse_uid(r["session_uid"]) for r in subset_b]
    uids_t = parse_uid(target["session_uid"])
    snaps_a = load_snaps_for_uids(uids_a)
    snaps_b = load_snaps_for_uids(uids_b)
    snaps_t = load_snaps_for_uids([uids_t])
    snaps_earlier = load_snaps_for_uids([parse_uid(r["session_uid"]) for r in earlier])
    model_a = calibrate(uids_a, inventory=subset_a, snapshots=snaps_a, backend=backend, label="real-subset-early")
    model_b = calibrate(uids_b, inventory=subset_b, snapshots=snaps_b, backend=backend, label="real-subset-late")
    prior_a, _ = load_model_prior(model_a["model_id"], backend)
    prior_b, _ = load_model_prior(model_b["model_id"], backend)
    prior_p5 = fit_prior(snaps_earlier)
    eval_a = _eval_forecast(snaps_t, prior_a)
    eval_b = _eval_forecast(snaps_t, prior_b)
    eval_p5 = _eval_forecast(snaps_t, prior_p5)
    inactive = _eval_forecast(snaps_t, prior_p5)
    traces = traces_for_race(snaps_t, prior_b, model_id=model_b["model_id"], prior_source="personalized_driver_model", every=5)
    live_share = []
    for tr in traces:
        if not tr.get("available"):
            continue
        pw = float(tr["slope_prior_weight_laps"])
        lw = float(tr["slope_live_weight_laps"])
        live_share.append(lw / (pw + lw) if (pw + lw) else 0.0)
    cmp_ = compare_models([model_a["model_id"], model_b["model_id"]], backend)
    slope_delta = abs(
        (model_a["parameters"]["slope_fallback_ms"] or 0) - (model_b["parameters"]["slope_fallback_ms"] or 0)
    )
    out.update(
        {
            "status": "ok",
            "target": {"session_uid": target["session_uid"], "track": target.get("track")},
            "subset_a": [r["session_uid"] for r in subset_a],
            "subset_b": [r["session_uid"] for r in subset_b],
            "subset_a_tracks": [r.get("track") for r in subset_a],
            "subset_b_tracks": [r.get("track") for r in subset_b],
            "model_a": model_a["model_id"],
            "model_b": model_b["model_id"],
            "parameters_a": model_a["parameters"],
            "parameters_b": model_b["parameters"],
            "quality_a": model_a["quality"],
            "quality_b": model_b["quality"],
            "slope_fallback_delta_ms": slope_delta,
            "subsets_distinguishable": slope_delta > 5.0,
            "forecast_target_h1": {"phase5_all_earlier": eval_p5, "model_a": eval_a, "model_b": eval_b, "inactive_equals_phase5": inactive},
            "comparison": cmp_,
            "n_traces": len(traces),
            "mean_live_slope_weight_share": None if not live_share else float(np.mean(live_share)),
            "sample_traces": [t for t in traces if t.get("available")][:8],
            "note": (
                "Held-out last eligible race. Subset A = earliest five earlier races; "
                "subset B = latest five. Phase 5 baseline uses all earlier races. Exploratory."
            ),
        }
    )
    return out


def _encoded_vs_inferred(models: dict[str, dict[str, Any]]) -> dict[str, Any]:
    rows = {}
    for sid, model in models.items():
        rows[sid] = {
            "encoded_wear_scale": STYLES[sid.split("_cal")[0] if "_cal" in sid else sid].wear_scale
            if sid in STYLES or sid in SCENARIO_IDS
            else STYLES.get(sid, STYLES["A_normal"]).wear_scale,
            "inferred_wear_pct": (model.get("parameters") or {}).get("wear_fallback_pct"),
            "inferred_slope_ms": (model.get("parameters") or {}).get("slope_fallback_ms"),
            "inferred_fuel_kg": (model.get("parameters") or {}).get("fuel_rate_kg"),
            "inferred_mad_ms": (model.get("parameters") or {}).get("residual_mad_ms"),
        }
    return {
        "rows": rows,
        "note": (
            "Wear/pace differences were programmed via StyleParams.wear_scale and pace_offset_ms. "
            "Recovering them is a detector test, not a discovery that aggression causes wear."
        ),
    }


def run_synthetic_track(backend: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"track": "synthetic_barcelona", "independent_humans": False, "same_track": True}
    try:
        cal = calibrate_barcelona()
    except Exception as exc:
        out["status"] = "barcelona_unavailable"
        out["reason"] = str(exc)
        return out
    specs = scenario_specs()
    canonical = {sid: generate_fixed_race(cal, specs[sid]) for sid in SCENARIO_IDS}
    differentiation = {sid: _race_stats(snapshots_only(race)) for sid, race in canonical.items()}
    encoded = {sid: {"wear_scale": STYLES[sid].wear_scale, "pace_offset_ms": STYLES[sid].pace_offset_ms, "noise_scale": STYLES[sid].noise_scale} for sid in SCENARIO_IDS}

    models: dict[str, dict[str, Any]] = {}
    for sid in SCENARIO_IDS:
        variants = synthetic_calibration_specs(sid)
        snaps: list[LapSnapshot] = []
        inv = []
        uids = []
        for spec in variants:
            race = generate_fixed_race(cal, spec)
            part = snapshots_only(race)
            snaps.extend(part)
            uids.append(spec.session_uid)
            inv.append(
                {
                    "session_uid": uid_str(spec.session_uid),
                    "track": "Catalunya",
                    "n_laps": len(part),
                    "n_green_laps": sum(1 for s in part if is_green_lap(s)),
                    "n_stints": len({s.stint_id for s in part if s.stint_id is not None}),
                    "eligible": False,
                    "synthetic": True,
                    "first_seen_at": None,
                    "compounds": [],
                    "eligibility_reasons": ["synthetic_session"],
                }
            )
        models[sid] = calibrate(
            uids,
            kind=KIND_SYNTHETIC,
            allow_synthetic=True,
            min_races=3,
            max_races=3,
            snapshots=snaps,
            inventory=inv,
            backend=backend,
            label=f"synthetic-{sid}",
        )

    matrix: dict[str, dict[str, Any]] = {}
    for test_id, race in canonical.items():
        snaps = snapshots_only(race)
        matrix[test_id] = {}
        for model_id, model in models.items():
            prior, _ = load_model_prior(model["model_id"], backend)
            matrix[test_id][model_id] = _eval_forecast(snaps, prior)

    matched_better = 0
    compared = 0
    for test_id in SCENARIO_IDS:
        own = (matrix.get(test_id) or {}).get(test_id) or {}
        others = [(k, v) for k, v in (matrix.get(test_id) or {}).items() if k != test_id]
        if own.get("mae_ms") is None or not others:
            continue
        compared += 1
        if all(own["mae_ms"] <= (v.get("mae_ms") or math.inf) + 1e-6 for _, v in others):
            matched_better += 1

    trans = generate_transition_race(cal, specs["C_smooth"], specs["B_aggressive"], switch_lap=28)
    trans_snaps = snapshots_only(trans)
    prior_smooth, _ = load_model_prior(models["C_smooth"]["model_id"], backend)
    traces = traces_for_race(
        trans_snaps,
        prior_smooth,
        model_id=models["C_smooth"]["model_id"],
        prior_source="synthetic_smooth_profile",
        every=4,
    )
    before = [t for t in traces if t.get("available") and t["lap_number"] < 28]
    after = [t for t in traces if t.get("available") and t["lap_number"] >= 34]
    adapt = {
        "switch_lap": 28,
        "mean_wear_before": None if not before else float(np.mean([t["wear_rate_pct"] for t in before])),
        "mean_wear_after": None if not after else float(np.mean([t["wear_rate_pct"] for t in after])),
        "mean_live_weight_before": None
        if not before
        else float(np.mean([t["slope_live_weight_laps"] for t in before])),
        "mean_live_weight_after": None
        if not after
        else float(np.mean([t["slope_live_weight_laps"] for t in after])),
        "note": "Wear source becomes current-stint live after a few green laps; historical prior is not the detector of the style switch.",
    }

    strategy: dict[str, Any] = {"status": "skipped", "reason": None}
    try:
        from telemetry.synthetic_race import is_synthetic_session_uid as syn

        real_snaps = [s for s in snapshots_from_db() if not syn(s.session_uid)]
        if len(real_snaps) >= 80:
            ctx = build_engineer_context(real_snaps)
            prior_match, _ = load_model_prior(models["A_normal"]["model_id"], backend)
            prior_mis, _ = load_model_prior(models["B_aggressive"]["model_id"], backend)
            cl_std = replay_closed_loop(cal, specs["A_normal"], ctx, policy="phase5_v2", use_ns1=False)
            ctx_match = replace_prior(ctx, prior_match)
            ctx_mis = replace_prior(ctx, prior_mis)
            cl_match = replay_closed_loop(cal, specs["A_normal"], ctx_match, policy="phase5_v2", use_ns1=False)
            cl_mis = replay_closed_loop(cal, specs["A_normal"], ctx_mis, policy="phase5_v2", use_ns1=False)
            strategy = {
                "status": "ok",
                "policy": "phase5_v2",
                "use_ns1": False,
                "cost_function": "simulate() remaining-race time with Phase 5 pit-loss and tyre sets; driver_compliance=1",
                "equivalent_initial_conditions": True,
                "same_scenario": "A_normal",
                "same_seed_and_disturbances": True,
                "standard_phase5_prior": _cl_summary(cl_std),
                "matched_normal_profile": _cl_summary(cl_match),
                "mismatched_aggressive_profile": _cl_summary(cl_mis),
                "note": (
                    "Simulator-only. Not evidence of improved real-player strategy. "
                    "Each replay uses initial_world(cal, A_normal) and the same exogenous/tyre RNGs; "
                    "only ctx.prior is replaced. A slower matched run is a different BOX schedule, not a cost bug."
                ),
            }
        else:
            strategy = {"status": "skipped", "reason": "not enough real snapshots to build engineer context"}
    except Exception as exc:
        logger.exception("closed-loop strategy comparison failed")
        strategy = {"status": "error", "reason": str(exc)}

    out.update(
        {
            "status": "ok",
            "source_track": cal.track,
            "source_uid": cal.source_session_uid_str,
            "total_laps": cal.total_laps,
            "encoded_style_params": encoded,
            "canonical_differentiation": differentiation,
            "synthetic_models": {sid: {"model_id": m["model_id"], "parameters": m["parameters"], "quality": m["quality"]} for sid, m in models.items()},
            "encoded_vs_inferred": _encoded_vs_inferred({sid: models[sid] for sid in SCENARIO_IDS}),
            "forecast_matrix_h1": matrix,
            "matched_not_worse_count": matched_better,
            "matched_comparisons": compared,
            "generalization": "in_sample_sensitivity_same_track",
            "transition": adapt,
            "strategy": strategy,
            "limitations": [
                "All scenarios share one Catalunya HistoricalCalibration.",
                "Wear and pace offsets are programmed StyleParams, not identified from throttle.",
                "Calibration variants change seed and pit script only; they are not new circuits.",
                "The four names are not four human drivers.",
                "Matched-vs-mismatched is a sensitivity test, not a cross-driver generalization result.",
            ],
        }
    )
    return out


def replace_prior(ctx, prior):
    return replace(ctx, prior=prior)


def _cl_summary(result: dict[str, Any]) -> dict[str, Any]:
    decisions = result.get("decisions") or []
    box = sum(1 for d in decisions if isinstance(d, dict) and d.get("action") == "BOX")
    return {
        "n_decisions": len(decisions) if isinstance(decisions, list) else None,
        "n_box_calls": box,
        "executed_pits": result.get("executed_pits"),
        "final_time_ms": result.get("final_time_ms"),
        "n_laps": result.get("n_laps"),
        "compounds_used": result.get("compounds_used"),
    }


def render_docs(real: dict[str, Any], synthetic: dict[str, Any], out: Path) -> None:
    _write_md(
        out / "ARCHITECTURE.md",
        """# Personalized Driver Model architecture

Two profiles remain distinct:

1. **Driver DNA** — six descriptive scores. Not forecast multipliers.
2. **Personalized Driver Model (PDM)** — Phase 5 v2 `fit_prior` on a user-selected 5–7 race subset, plus inspectable diagnostics (units, sample sizes, identifiability, residual MAD).

Lifecycle: select races → validate (real, eligible, 5–7, no synthetics) → `fit_prior` → immutable `model.json` + `prior.joblib` → registry → **select for shadow** → isolated `_phase5_prediction`.

Live BOX activation is blocked. When no model is selected, the live engineer still uses `load_strategy_excluding` / corpus `fit_prior`.

Historical vs live: slope blends with prior weight 8 laps vs `n_clean - 2` live OLS laps. Wear uses recency-weighted current-stint deltas when present. Fuel uses recent green mean when present.

Reproduction: `python -m telemetry.driver_model_eval` from the backend directory.

Local `models/phase7/driver_models/` and `synthetic_driver_models/` registries are gitignored. They are shadow-selection state, not production models.
""",
    )
    _write_md(
        out / "MODEL_SCHEMA.md",
        """# Model schema (`personalized_driver_model_v1`)

Each model directory contains `model.json` and `prior.joblib`.

JSON fields: `model_id`, `schema_version`, `implementation_version`, `phase5_version`, `kind` (`real`|`synthetic`), `created_utc`, `session_uids`, `data_fingerprint`, `parameters` (slope/wear/fuel with units and identifiability), `quality`, `dna_scores_used=false`, `activation_eligible=false`.

`prior.joblib` is the exact Phase 5 `StrategyPrior` dataclass (sklearn pipelines when sample sizes allow). Incompatible payloads fall back to corpus `fit_prior`.
""",
    )
    _write_md(
        out / "CALIBRATION_METHOD.md",
        """# Calibration method

Real production path:

- 5–7 eligible real F1 26 races.
- Synthetic session UIDs rejected.
- Snapshots loaded read-only.
- Estimator: Phase 5 v2 `fit_prior` (Ridge on softness + track temperature for slope when ≥4 stints; wear Ridge when ≥20 usable laps; mean green-lap fuel).
- Diagnostics: residual MAD of clean stints (not a point-forecast input); compound grid evaluations of the fitted prior; coverage counts.
- If a parameter is not identifiable, the JSON flag is false and Phase 5 already falls back to its scalar mean or 0.

Synthetic harness may use 3 same-track variants. That floor is **not** applied to the real API.
""",
    )
    _write_md(
        out / "REAL_DRIVER_EVALUATION.md",
        _real_md(real),
    )
    _write_md(
        out / "SYNTHETIC_DRIVER_EVALUATION.md",
        _synth_md(synthetic),
    )
    _write_md(
        out / "LIMITATIONS.md",
        """# Limitations

- One human driver in the real corpus. Historical priors cannot be split into driver vs F1 26 car.
- Phase 7.2/7.3 already showed that extra residual/DNA corrections and extra explicit parameters do not beat Phase 5 v2 on MAE.
- Synthetic scenarios share one Catalunya calibration. They are not four humans and not new circuits.
- Aggressive/smooth wear differences are **encoded** by `wear_scale`, not inferred from throttle.
- Seed + pit-script variants are same-track sensitivity tests.
- Closed-loop strategy results exist only inside the simulator. The three A_normal replays share the same initial world and RNGs; a slower matched run is a different BOX schedule, not unequal cost accounting.
- Live activation remains blocked until independent confirmation exists.
- Exploratory: the development corpus has been used for Phase 5, DNA, 7.2 and 7.3.
""",
    )


def _fmt(v: Any, nd: int = 1) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    return str(v)


def _real_md(real: dict[str, Any]) -> str:
    if real.get("status") != "ok":
        return f"# Real-driver evaluation\n\nStatus: `{real.get('status')}` — {real.get('reason')}\n"
    p5 = (real.get("forecast_target_h1") or {}).get("phase5_all_earlier") or {}
    a = (real.get("forecast_target_h1") or {}).get("model_a") or {}
    b = (real.get("forecast_target_h1") or {}).get("model_b") or {}
    pa = real.get("parameters_a") or {}
    pb = real.get("parameters_b") or {}
    return f"""# Real-driver evaluation

Exploratory. Not independent confirmation.

- Holdout: {real.get('target')}
- Subset A (earliest five earlier): {real.get('subset_a_tracks')}
- Subset B (latest five earlier): {real.get('subset_b_tracks')}
- Slope fallback A/B: {_fmt(pa.get('slope_fallback_ms'))} vs {_fmt(pb.get('slope_fallback_ms'))} ms/lap (Δ { _fmt(real.get('slope_fallback_delta_ms')) })
- Distinguishable subsets: {real.get('subsets_distinguishable')}
- Holdout h=1 MAE Phase 5 (all earlier): {_fmt(p5.get('mae_ms'))} ms (n={p5.get('n')})
- Holdout h=1 MAE model A: {_fmt(a.get('mae_ms'))} ms
- Holdout h=1 MAE model B: {_fmt(b.get('mae_ms'))} ms
- Mean live slope-weight share on holdout traces: {_fmt(real.get('mean_live_slope_weight_share'), 2)}

A lower MAE is **not** required. Different calibration windows are expected to move historical priors; live blending still dominates later in a stint.
"""


def _synth_md(syn: dict[str, Any]) -> str:
    if syn.get("status") != "ok":
        return f"# Synthetic-driver evaluation\n\nStatus: `{syn.get('status')}` — {syn.get('reason')}\n"
    diff = syn.get("canonical_differentiation") or {}
    lines = ["# Synthetic-driver evaluation", "", "Same-track controlled tests. Not four human drivers.", "", "## Encoded vs measured", ""]
    for sid, st in diff.items():
        enc = (syn.get("encoded_style_params") or {}).get(sid) or {}
        lines.append(
            f"- **{sid}**: encoded wear_scale={enc.get('wear_scale')}, pace_offset={enc.get('pace_offset_ms')} ms; "
            f"measured wear {_fmt(st.get('wear_mean_pct'), 2)} %/lap, lap SD {_fmt(st.get('lap_time_sd_ms'))} ms, pits {st.get('pit_laps')}"
        )
    lines += ["", f"Forecast matrix generalization label: `{syn.get('generalization')}`.", ""]
    lines.append(f"Matched profile not-worse on {syn.get('matched_not_worse_count')} / {syn.get('matched_comparisons')} canonical races (sensitivity, not generalization).")
    tr = syn.get("transition") or {}
    lines += ["", "## Smooth → aggressive transition", "", f"Wear rate before/after switch: {_fmt(tr.get('mean_wear_before'), 2)} → {_fmt(tr.get('mean_wear_after'), 2)} %/lap.", ""]
    stg = syn.get("strategy") or {}
    std = stg.get("standard_phase5_prior") or {}
    match = stg.get("matched_normal_profile") or {}
    mis = stg.get("mismatched_aggressive_profile") or {}
    lines += [
        "## Closed-loop",
        "",
        f"Status `{stg.get('status')}`. {stg.get('note') or stg.get('reason') or ''}",
        "",
    ]
    if stg.get("status") == "ok":
        lines += [
            f"- Equivalent initial conditions: `{stg.get('equivalent_initial_conditions')}`; same scenario `{stg.get('same_scenario')}`; same seed/disturbances `{stg.get('same_seed_and_disturbances')}`.",
            f"- Standard Phase 5: pits {std.get('executed_pits')} · {std.get('final_time_ms')} ms.",
            f"- Matched Normal profile: pits {match.get('executed_pits')} · {match.get('final_time_ms')} ms.",
            f"- Mismatched Aggressive profile: pits {mis.get('executed_pits')} · {mis.get('final_time_ms')} ms.",
            "",
        ]
    lines += ["## Limitations", ""]
    for item in syn.get("limitations") or []:
        lines.append(f"- {item}")
    return "\n".join(lines) + "\n"


def run(*, backend: Optional[Path] = None) -> dict[str, Any]:
    root = backend or find_backend_dir()
    out = artifacts_root(root)
    out.mkdir(parents=True, exist_ok=True)
    before = production_fingerprint(root)
    real = run_real_track(root)
    synthetic = run_synthetic_track(root)
    _write_json(out / "PROFILE_COMPARISON.json", {"real": real.get("comparison"), "synthetic_models": synthetic.get("synthetic_models")})
    _write_json(out / "FORECAST_COMPARISON.json", {"real": real.get("forecast_target_h1"), "synthetic_matrix": synthetic.get("forecast_matrix_h1")})
    _write_json(out / "ADAPTATION_TRACES.json", {"real_sample": real.get("sample_traces"), "synthetic_transition": synthetic.get("transition")})
    _write_json(out / "STRATEGY_SENSITIVITY.json", synthetic.get("strategy"))
    _write_json(out / "full_results.json", {"real": real, "synthetic": synthetic, "created_utc": _now()})
    render_docs(real, synthetic, out)
    after = production_fingerprint(root)
    summary = {
        "created_utc": _now(),
        "real_status": real.get("status"),
        "synthetic_status": synthetic.get("status"),
        "production_fingerprint_unchanged": before == after,
        "live_activation": False,
        "independent_confirmation": False,
    }
    _write_json(out / "experiment_manifest.json", summary)
    _write_md(
        out / "SUMMARY.md",
        f"""# Phase 7.4 summary

Generated `{_now()}`.

Real track: `{real.get('status')}`. Synthetic track: `{synthetic.get('status')}`.
Production fingerprint unchanged: {before == after}.
Live activation: blocked.
Independent confirmation: false.

See REAL_DRIVER_EVALUATION.md and SYNTHETIC_DRIVER_EVALUATION.md.
""",
    )
    if before != after:
        raise AssertionError("production fingerprint changed during Phase 7.4 evaluation")
    if (out / "active.json").exists():
        raise AssertionError("lifecycle eval must not create active.json")
    return {"real": real, "synthetic": synthetic, "output": str(out)}


def main(argv: Optional[Sequence[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    p = argparse.ArgumentParser()
    p.parse_args(argv)
    result = run()
    print(json.dumps({"real": result["real"].get("status"), "synthetic": result["synthetic"].get("status"), "output": result["output"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
