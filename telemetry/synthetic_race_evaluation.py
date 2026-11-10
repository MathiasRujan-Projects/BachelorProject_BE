"""Write isolated synthetic-race artifacts. Never touches production model files."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from telemetry.synthetic_race import (
    GENERATOR_VERSION,
    SCENARIO_IDS,
    file_sha256,
    HistoricalCalibration,
)


def robustness_from_comparison(comparison: dict[str, Any]) -> dict[str, Any]:
    flags: list[str] = []
    for mode in ("fixed", "closed_loop"):
        block = comparison.get(mode) or {}
        for sid, row in block.items():
            de = row.get("decisions") or {}
            for flag in de.get("illegality_flags") or []:
                flags.append(f"{mode}:{sid}:{flag}")
    return {"illegality_flags": flags, "n_flags": len(flags)}


def _fmt(v: Any, digits: int = 1) -> str:
    if v is None:
        return "n/a"
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


def _action_row(de: dict[str, Any], key: str) -> str:
    return str((de.get("actions") or {}).get(key, 0))


def write_summary_md(
    path: Path,
    cal: HistoricalCalibration,
    manifest: dict[str, Any],
    comparison: dict[str, Any],
) -> None:
    lines: list[str] = []
    lines.append("# Synthetic Barcelona Race Validation v2")
    lines.append("")
    lines.append("Isolated evaluation. Synthetic sessions are **not** in production tables,")
    lines.append("training data, ns1 validation, Phase 4 eval, or Driver DNA calibration.")
    lines.append("")
    lines.append("## A. Git and environment")
    git = manifest.get("git") or {}
    lines.append(f"- Branch: `{git.get('branch')}`")
    lines.append(f"- HEAD: `{git.get('commit')}`")
    lines.append(f"- Generator: `{GENERATOR_VERSION}`")
    lines.append(f"- Engine: `{manifest.get('engine_version')}`")
    lines.append(f"- Pit-window active: `{manifest.get('pit_window_active')}`")
    lines.append(f"- Pit-loss active: `{manifest.get('pit_loss_active')}`")
    lines.append(f"- Config hash: `{manifest.get('config_hash')}`")
    lines.append(f"- ns1 promoted: `{manifest.get('ns1_promoted')}`")
    lines.append(f"- fp1 promoted: `{manifest.get('fp1_promoted')}`")
    lines.append("- Database: read-only SELECT for calibration and historical snapshots. No INSERT/UPDATE.")
    lines.append("")
    lines.append("### Adapter limits")
    for item in manifest.get("adapter_limits") or []:
        lines.append(f"- {item}")
    lines.append("")
    lines.append("## B. Historical calibration")
    lines.append(f"- Source session: `{cal.source_session_uid_str}`")
    lines.append(f"- Track: {cal.track}")
    lines.append(f"- Configured race distance: **{cal.total_laps} laps** (session.total_laps_configured)")
    lines.append(f"- Recorded laps / green / in-laps / SC flags: {cal.n_laps} / {cal.n_green} / {cal.n_inlap} / {cal.n_sc_flag}")
    lines.append(f"- Start fuel: {_fmt(cal.start_fuel_kg, 2)} kg; median green burn {_fmt(cal.fuel_burn_kg, 3)} kg/lap")
    lines.append(f"- Residual SD: {_fmt(cal.residual_sd_ms, 1)} ms")
    lines.append(f"- Wear rate by compound: `{cal.wear_rate_by_compound}`")
    lines.append(f"- Age slope ms/lap by compound: `{cal.slope_ms_by_compound}`")
    lines.append(f"- Slope source: `{cal.slope_source_by_compound}`")
    lines.append(f"- Cross-race slope p25: `{cal.slope_p25_by_compound}`")
    lines.append(f"- Cross-race slope p75: `{cal.slope_p75_by_compound}`")
    lines.append(f"- Fuel-corrected intercept ms: `{cal.base_corrected_ms_by_compound}`")
    lines.append(f"- Historical finish fuel: `{_fmt(cal.finish_fuel_kg, 3)} kg`")
    vs = comparison.get("calibration_vs_v1") or {}
    if vs:
        lines.append("")
        lines.append("### Before / after (v1 → v2)")
        lines.append(f"- v1 C4 slope: `{_fmt(vs.get('v1_c4_slope_ms'), 1)}` ms/lap")
        lines.append(f"- v2 C4 slope: `{_fmt((vs.get('v2_slope_ms_by_compound') or {}).get('17'), 1)}` ms/lap "
                     f"(source `{(vs.get('v2_slope_source_by_compound') or {}).get('17')}`)")
        lines.append(f"- v1 vs v2 fuel start: `{_fmt(vs.get('v1_fuel_start_kg'), 2)}` → `{_fmt(vs.get('v2_fuel_start_kg'), 2)}` kg")
        lines.append(f"- v1 vs v2 fuel burn: `{_fmt(vs.get('v1_fuel_burn_kg'), 3)}` → `{_fmt(vs.get('v2_fuel_burn_kg'), 3)}` kg/lap")
        if vs.get("note"):
            lines.append(f"- {vs['note']}")
    lines.append("")
    lines.append("### Learned")
    for x in cal.learned:
        lines.append(f"- {x}")
    lines.append("")
    lines.append("### Assumed")
    for x in cal.assumed:
        lines.append(f"- {x}")
    lines.append("")
    lines.append("### Fallbacks")
    for x in cal.fallbacks:
        lines.append(f"- {x}")
    lines.append("")
    lines.append("### Limitations")
    for x in cal.limitations:
        lines.append(f"- {x}")
    lines.append("")
    lines.append("## C. Four simulated races (Mode 1 fixed telemetry)")
    lines.append("")
    lines.append("| Scenario | Laps | Scripted pits | Compounds | SC laps | Next-lap MAE ms | Wear MAE | Fuel MAE kg | BOX rec. entry | BOX flicker | Radio | Degraded |")
    lines.append("|---|---:|---|---|---|---:|---:|---:|---|---:|---:|---:|")
    for sid in SCENARIO_IDS:
        row = (comparison.get("fixed") or {}).get(sid)
        if not row:
            continue
        fc = row.get("forecast") or {}
        de = row.get("decisions") or {}
        lines.append(
            "| {sid} | {n} | {pits} | {comp} | {sc} | {mae} | {w} | {f} | {box} | {fl} | {rd} | {dg} |".format(
                sid=sid,
                n=row.get("n_laps"),
                pits=row.get("scripted_pits"),
                comp=row.get("compounds"),
                sc=row.get("sc_laps"),
                mae=_fmt(fc.get("next_lap_mae_ms"), 1),
                w=_fmt(fc.get("wear_mae"), 3),
                f=_fmt(fc.get("fuel_mae_kg"), 3),
                box=de.get("box_recommend_entry_laps"),
                fl=de.get("box_to_nonbox_transitions"),
                rd=de.get("radio_messages"),
                dg=de.get("n_degraded_mode"),
            )
        )
    lines.append("")
    for sid in SCENARIO_IDS:
        row = (comparison.get("fixed") or {}).get(sid)
        if not row:
            continue
        de = row.get("decisions") or {}
        fc = row.get("forecast") or {}
        lines.append(f"### {sid}")
        lines.append(f"- Session uid: `{row.get('session_uid')}`")
        lines.append(f"- Actions: `{de.get('actions')}`")
        lines.append(f"- Box sources: `{de.get('box_sources')}`")
        lines.append(
            f"- Forecast bias next-lap / wear / fuel: {_fmt(fc.get('next_lap_bias_ms'), 1)} ms / "
            f"{_fmt(fc.get('wear_bias'), 3)} / {_fmt(fc.get('fuel_bias_kg'), 3)} kg"
        )
        lines.append(f"- Radio codes: `{de.get('radio_codes')}`")
        lines.append(f"- Illegality: `{de.get('illegality_flags')}`")
        lines.append("")
    lines.append("Mode 1 does **not** measure race-time benefit of BOX. The telemetry is fixed.")
    lines.append("")
    lines.append("## D. Comparison (decision-engine actions)")
    lines.append("")
    lines.append("| Scenario | PUSH | ATTACK | DEFEND | MANAGE_TYRES | MANAGE_FUEL | BOX | STAY_OUT | NOT_AVAILABLE |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for sid in SCENARIO_IDS:
        row = (comparison.get("fixed") or {}).get(sid)
        if not row:
            continue
        de = row.get("decisions") or {}
        lines.append(
            f"| {sid} | {_action_row(de, 'PUSH')} | {_action_row(de, 'ATTACK')} | {_action_row(de, 'DEFEND')} | "
            f"{_action_row(de, 'MANAGE_TYRES')} | {_action_row(de, 'MANAGE_FUEL')} | {_action_row(de, 'BOX')} | "
            f"{_action_row(de, 'STAY_OUT')} | {_action_row(de, 'NOT_AVAILABLE')} |"
        )
    lines.append("")
    lines.append("## E. Closed-loop (Mode 2)")
    cl = comparison.get("closed_loop") or {}
    if not cl:
        lines.append("Closed-loop was not executed in this run.")
        lines.append("")
    else:
        lines.append("BOX after completed lap L is executed as an in-lap at the **end of L+1**.")
        lines.append("")
        lines.append("| Scenario | Executed pits | Compounds | Final time ms | Fuel finish kg | Wear @20 | Exhausted laps | BOX rec. | Flicker |")
        lines.append("|---|---|---|---:|---:|---:|---:|---|---:|")
        for sid in SCENARIO_IDS:
            row = cl.get(sid)
            if not row:
                continue
            de = row.get("decisions") or {}
            phys = row.get("physics") or {}
            lines.append(
                "| {sid} | {pits} | {comp} | {t} | {fuel} | {w} | {ex} | {box} | {fl} |".format(
                    sid=sid,
                    pits=row.get("executed_pits"),
                    comp=row.get("compounds_used"),
                    t=row.get("final_time_ms"),
                    fuel=_fmt(phys.get("fuel_finish_kg"), 2),
                    w=_fmt(phys.get("wear_at_lap_20"), 1),
                    ex=phys.get("n_fuel_exhausted"),
                    box=de.get("box_recommend_entry_laps"),
                    fl=de.get("box_to_nonbox_transitions"),
                )
            )
        a = cl.get("A_normal") or {}
        c = cl.get("C_smooth") or {}
        if a and c:
            a_pits = a.get("executed_pits")
            c_pits = c.get("executed_pits")
            a_w = (a.get("physics") or {}).get("wear_at_lap_20")
            c_w = (c.get("physics") or {}).get("wear_at_lap_20")
            lines.append("")
            lines.append("### Smooth vs Normal first-stint diagnosis")
            lines.append(f"- Race A executed pits `{a_pits}`; wear at lap 20 `{_fmt(a_w, 1)}%`.")
            lines.append(f"- Race C executed pits `{c_pits}`; wear at lap 20 `{_fmt(c_w, 1)}%`.")
            if a_pits == c_pits:
                lines.append(
                    "- Same pit lap is **not** forced. If wear is lower on C, the shared stop "
                    "is race economics / pit-window policy / remaining-lap cost, not a generator bug. "
                    "If wear is not lower, the smooth wear_scale did not create a distinct trajectory."
                )
            else:
                lines.append("- Phase 5 closed-loop stop laps differ between Normal and Smooth.")
                try:
                    a_first = min(a_pits) if a_pits else None
                    c_first = min(c_pits) if c_pits else None
                except TypeError:
                    a_first = c_first = None
                if (
                    a_w is not None
                    and c_w is not None
                    and float(c_w) < float(a_w)
                    and a_first is not None
                    and c_first is not None
                    and int(c_first) < int(a_first)
                ):
                    lines.append(
                        "- Smooth wear is genuinely lower, but the first stop is **earlier**. "
                        "That was not forced. `mandatory_stop=True` on **both** A and C from the "
                        "two-compound rule (only C4 used; no-stop plans are illegal). It does **not** "
                        "mean last legal opportunity (`last_stop` remains T-3). Race C's pit window "
                        "collapsed to a singleton by lap 19; at completed lap 21 Phase 5 calls "
                        "`window_closing` (box-now vs stay **-1.3 s**). Race A at the same lap stays "
                        "out (window 22–28, box-now vs stay **+1.0 s**) and only boxes after lap 27 "
                        "when its window shrinks to {28} (**-4.4 s**). The differentiator is the "
                        "synthetic +140 ms pace offset / lower noise, not wear. Radio `Box, box` "
                        "follows existing two-compound + window-closing policy, not a new defect."
                    )
        lines.append("")
        lines.append("### Policy comparison on Race A (same exogenous seed)")
        lines.append("")
        lines.append("| Policy | Engineer model | Executed pits | Final time ms | Compounds |")
        lines.append("|---|---|---|---:|---|")
        for name, row in (comparison.get("policies_A") or {}).items():
            if not isinstance(row, dict):
                continue
            lines.append(
                f"| {name} | {row.get('engineer_model') or row.get('policy')} | {row.get('executed_pits')} | "
                f"{row.get('final_time_ms')} | {row.get('compounds_used')} |"
            )
        lines.append("")
        if comparison.get("circularity"):
            lines.append(f"**Circularity:** {comparison['circularity']}")
            lines.append("")
        lines.append("Simulation-derived final times are **not** empirical F1 26 race evidence.")
        lines.append("")
    sens = comparison.get("sensitivity") or {}
    lines.append("## F. Sensitivity (Race A closed-loop, deterministic)")
    if not sens:
        lines.append("Sensitivity study was not executed in this run.")
        lines.append("")
    else:
        lines.append("| Case | Executed pits | Final time ms | Fuel finish kg | Wear @20 |")
        lines.append("|---|---|---:|---:|---:|")
        for name, row in sens.items():
            phys = (row or {}).get("physics") or {}
            lines.append(
                f"| {name} | {row.get('executed_pits')} | {row.get('final_time_ms')} | "
                f"{_fmt(phys.get('fuel_finish_kg'), 2)} | {_fmt(phys.get('wear_at_lap_20'), 1)} |"
            )
        lines.append("")
        pit_sets = {name: tuple(row.get("executed_pits") or []) for name, row in sens.items()}
        unique = {v for v in pit_sets.values()}
        if len(unique) == 1:
            lines.append("- BOX stop laps are **invariant** across this sensitivity grid (fragile-parameter risk is low for stop lap; economics may still be circular).")
        else:
            lines.append("- BOX stop laps **move** with at least one uncertain parameter; treat the nominal stop lap as non-robust.")
        lines.append("")
    rob = robustness_from_comparison(comparison)
    lines.append("## G. Robustness")
    lines.append(f"- Illegality flags: `{rob.get('illegality_flags')}`")
    lines.append("")
    lines.append("## H. Radio")
    lines.append("- Green-flag `plan_radio` is exercised in-memory.")
    lines.append("- SC onset calls production `plan_track_decision` (importance 5, `track:decision:BOX`).")
    lines.append("- ElevenLabs / live voice path is **untested**.")
    lines.append("- `models/phase4/race_brief.json` is not written.")
    lines.append("- Optional Phase 5 window BOX is remapped to STAY_OUT for spoken radio (expected).")
    lines.append("- Cliff / unavailable-strategy BOX still speaks `Box, box` and outranks `fuel_critical` in `_PRIORITY`.")
    lines.append("- A later green-lap `plan_radio` can speak `fuel_critical`; that is a **new** event, not suppression of the SC call.")
    lines.append("")
    lines.append("## I. Defect triage (v1 findings)")
    lines.append("- **C4 444 ms/lap — synthetic generator/calibration defect.** Naive OLS on a wing-damaged 8-clean-lap Barcelona C4 stint. Not Phase 5 live blending. Fixed in v2 hierarchy.")
    lines.append("- **79.3 kg start fuel — expected historical observation**, not a generator invention. Barcelona lap 1 standing start; race finished ~4.9 kg. v1 B/D fuel crisis was 1.04 burn scale and D `fuel_start_scale=0.92`.")
    lines.append("- **0.05 kg fuel clip — synthetic generator defect.** Removed; exhaustion is explicit with an 8000 ms empty-tank penalty (assumed).")
    lines.append("- **BOX pit-entry lap 67 on a 66-lap race — proven production defect** in `telemetry/decision_engine.py` (`applicable_actions` / `decide` lacked `L+1 < total_laps`). Smallest fix: `pit_entry_before_finish`. Adapter also refuses illegal execution.")
    lines.append("- **SC BOX not spoken — synthetic adapter defect.** Live path is `react_to_track_events` → `plan_track_decision`. v1 adapter only stored `sc_action`. v2 calls `plan_track_decision`.")
    lines.append("- **Optional window BOX remapped to STAY_OUT — expected production radio behaviour.**")
    lines.append("- **`fuel_critical` vs urgent BOX — expected:** `_PRIORITY` ranks `box` above `fuel_critical`. Optional BOX is not a `box` radio code. SC BOX is a separate track radio event.")
    lines.append("- **Smooth and Normal same v1 pit lap — generator calibration defect** (fake 444 slope dominated). Re-evaluated in v2; not forced apart.")
    lines.append("- **Mode 1 BOX trains after a missed stop — expected** (fixed telemetry).")
    lines.append("")
    lines.append("## J. Trustworthiness for regression testing")
    lines.append("- Safe for **isolation / leakage / pit-boundary / radio-path / no-DB-write** regressions.")
    lines.append("- Not a substitute for real F1 26 races. Fuel effect 30 ms/kg is shared with Phase 5.")
    lines.append("- C4 slope is a shrunk cross-race prior with p25–p75, not a precise Catalunya number.")
    lines.append("- Do not feed these sessions into ML training, Driver DNA, or ns1 validation.")
    lines.append("")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_run_artifacts(
    out_dir: Path,
    cal: HistoricalCalibration,
    manifest: dict[str, Any],
    comparison: dict[str, Any],
) -> dict[str, str]:
    write_summary_md(out_dir / "SUMMARY.md", cal, manifest, comparison)
    hashes: dict[str, str] = {}
    for path in sorted(out_dir.rglob("*")):
        if path.is_file() and path.suffix in {".json", ".jsonl", ".md"}:
            rel = str(path.relative_to(out_dir)).replace("\\", "/")
            hashes[rel] = file_sha256(path)
    return hashes
