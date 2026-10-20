"""
PHASE 6 item 2 — why does the simulator call stops early? (replay study)

CLI (from the Backend directory)::

    python -m telemetry.early_stop_study --pit-loss-version v1

For every measured dry tyre stop in an F1 26 race (``pit_loss`` status "ok"),
the stint before it is replayed lap by lap with the prior, wing cost and pit
loss of the races first seen before that race (strict chronology).

1. Prediction errors, against what the race actually did:
   - current-stint slope (ms/lap) vs the OLS slope of the whole stint
   - fresh pace of the compound actually fitted vs the new stint's OLS
     intercept at tyre age 0
   - new-stint slope vs the new stint's OLS slope
   All in fuel-corrected ms (FUEL_EFFECT_MS_PER_KG), like the model.

2. Decision sensitivity: the same decision laps re-planned with one input
   replaced by the observed value ("oracle"), everything else unchanged:
     base            what the engineer said
     oracle_slope    current-stint slope = observed stint slope
     oracle_fresh    fresh pace of every new compound shifted so the fitted
                     compound matches the observed new-stint intercept
     oracle_new      oracle_fresh + new-stint slope = observed
     oracle_all      oracle_slope + oracle_new
     no_step         COMPOUND_STEP_MS = 0
     no_cliff        wear-cliff penalty removed
     one_stop        at most one more stop
   Reported: planned first-stop lap minus the actual in-lap, per decision lap.

The observed values use the whole stint, i.e. information the engineer did
not have. They are a diagnostic, not a model. The actual stop is the
driver's choice, not a proven optimum; ``oracle_all`` is the timing the
simulator itself would pick with the observed tyre behaviour.
Writes models/phase6/early_stop/study.json.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from typing import Any, Optional, Sequence

import numpy as np

from telemetry.race_state import LapSnapshot

logger = logging.getLogger("telemetry.early_stop_study")

VARIANTS: tuple[str, ...] = (
    "base",
    "oracle_slope",
    "oracle_fresh",
    "oracle_new",
    "oracle_all",
    "no_step",
    "no_cliff",
    "one_stop",
)
MIN_TRUTH_LAPS = 4


def _stint_fit(hist: Sequence[LapSnapshot], stint_id: int) -> Optional[dict[str, Any]]:
    from telemetry.strategy_model import clean_stint_laps, corrected_time_ms

    laps = [s for s in hist if s.stint_id == stint_id]
    if not laps:
        return None
    clean = clean_stint_laps(hist, max(laps, key=lambda s: s.lap_number))
    if len(clean) < MIN_TRUTH_LAPS:
        return None
    age = np.asarray([float(s.tyre_age_at_start) for s in clean])
    y = np.asarray([corrected_time_ms(s) for s in clean], dtype=float)
    slope, intercept = np.polyfit(age, y, 1)
    out = {
        "n_laps": len(clean),
        "age_range": [int(age.min()), int(age.max())],
        "slope_ms": float(slope),
        "intercept_ms": float(intercept),
        "first_age": int(min(s.tyre_age_at_start for s in laps if s.tyre_age_at_start is not None)),
        "curvature_ms": None,
    }
    if len(clean) >= 8:
        out["curvature_ms"] = float(np.polyfit(age, y, 2)[0])
    return out


def _first_stop(plan: Any) -> Optional[int]:
    return plan.stops[0][0] if plan is not None and plan.stops else None


def _actual_stops(hist: Sequence[LapSnapshot]) -> list[tuple[int, int]]:
    """(in-lap, compound fitted) for every pit run in the race."""
    by_lap = {s.lap_number: s for s in hist}
    out: list[tuple[int, int]] = []
    for n in sorted(by_lap):
        s = by_lap[n]
        if not s.pit_this_lap or (n - 1 in by_lap and by_lap[n - 1].pit_this_lap):
            continue
        after = next((by_lap[m] for m in sorted(by_lap) if m > n and not by_lap[m].pit_this_lap), None)
        if after is not None and after.compound_at_start is not None:
            out.append((n, int(after.compound_at_start)))
    return out


def _window(plans: Sequence[Any], tol_ms: float) -> Optional[list[int]]:
    """First-stop laps whose best plan is within ``tol_ms`` of the overall best: [earliest, latest]."""
    if not plans:
        return None
    best = plans[0].total_ms
    laps = sorted({p.stops[0][0] for p in plans if p.stops and p.total_ms - best <= tol_ms})
    return [laps[0], laps[-1]] if laps else None


def _cost_of(plans: Sequence[Any], stops: Sequence[tuple[int, int]]) -> Optional[float]:
    key = list(stops)
    costs = [p.total_ms for p in plans if p.stops == key]
    return min(costs) if costs else None


def _replay_stop(job: dict[str, Any]) -> dict[str, Any]:
    from telemetry.strategy_model import build_state, fit_prior, softness
    from telemetry.strategy_sim import (
        COMPOUND_STEP_MS,
        Damage,
        default_compounds,
        enumerate_plans,
        fit_damage_cost,
        new_stint_model,
    )

    hist: list[LapSnapshot] = job["hist"]
    stops: list[dict[str, Any]] = job["stops"]
    prior = fit_prior(job["earlier"])
    cost = fit_damage_cost(job["earlier"], job["wing_earlier"])
    wing_by_lap: dict[int, float] = job["wing_by_lap"]
    total: int = job["total_laps"]
    pit_ms: float = job["pit_loss_ms"]
    by_lap = {s.lap_number: s for s in hist}
    actual = _actual_stops(hist)
    results: list[dict[str, Any]] = []
    for stop in stops:
        P = int(stop["in_lap"])
        # The in-lap is its own one-lap stint in ``lap``; the out-lap opens the new stint.
        cur = by_lap.get(P - 1)
        nxt = next((by_lap[n] for n in sorted(by_lap) if n > P and not by_lap[n].pit_this_lap), None)
        if cur is None or nxt is None or cur.stint_id is None or nxt.stint_id is None:
            continue
        old_fit = _stint_fit(hist, cur.stint_id)
        new_fit = _stint_fit(hist, nxt.stint_id)
        row: dict[str, Any] = {
            "session_uid": str(job["session_uid"]),
            "track": job["track"],
            "in_lap": P,
            "compound_from": stop["compound_from"],
            "compound_to": stop["compound_to"],
            "pit_loss_ms": pit_ms,
            "old_stint": old_fit,
            "new_stint": new_fit,
            "laps": [],
        }
        if old_fit is None or new_fit is None:
            row["skipped"] = "too few clean laps in the old or new stint"
            results.append(row)
            continue
        to_code = int(stop["compound_to"])
        stint_laps = sorted(s.lap_number for s in hist if s.stint_id == cur.stint_id)
        used_before = {int(s.compound_at_start) for s in hist if s.lap_number < stint_laps[0] and s.compound_at_start is not None}
        for L in range(stint_laps[0], P):
            snap = by_lap.get(L)
            if snap is None:
                continue
            seen = [s for s in hist if s.lap_number <= L]
            state = build_state(snap, seen, prior)
            if state is None:
                continue
            code = snap.compound_at_start
            cands = sorted(set(default_compounds(code)) | {to_code})
            used = used_before | ({int(code)} if code is not None else set())
            anchor = [s for s in seen if s.stint_id == snap.stint_id][-3:]
            anchor_pct = float(np.mean([wing_by_lap.get(s.lap_number, 0.0) for s in anchor])) if anchor else 0.0
            dmg = Damage(
                front_wing_pct=wing_by_lap.get(L, 0.0),
                anchor_front_wing_pct=anchor_pct,
                ms_per_pct=cost.effective_ms_per_pct(),
            )
            base_models = {c: new_stint_model(state, prior, c) for c in cands}
            pred_to = base_models[to_code]
            fresh_shift = new_fit["intercept_ms"] - pred_to.fresh_ms
            fresh_models = {c: replace(m, fresh_ms=m.fresh_ms + fresh_shift) for c, m in base_models.items()}
            slope_shift = new_fit["slope_ms"] - pred_to.slope_ms
            new_models = {
                c: replace(m, slope_ms=max(0.0, m.slope_ms + slope_shift)) for c, m in fresh_models.items()
            }
            soft_cur = softness(code)
            no_step_models = {
                c: replace(m, fresh_ms=m.fresh_ms + COMPOUND_STEP_MS * ((softness(c) or 0) - (soft_cur or 0)))
                for c, m in base_models.items()
            }
            oracle_state = replace(state, slope_ms_per_lap=old_fit["slope_ms"])
            common = dict(
                total_laps=total,
                current_compound=code,
                used_compounds=used,
                compounds=cands,
                damage=dmg,
                pit_loss_ms=pit_ms,
            )
            plans = {
                "base": enumerate_plans(state, prior, stint_models=base_models, **common),
                "oracle_slope": enumerate_plans(oracle_state, prior, stint_models=base_models, **common),
                "oracle_fresh": enumerate_plans(state, prior, stint_models=fresh_models, **common),
                "oracle_new": enumerate_plans(state, prior, stint_models=new_models, **common),
                "oracle_all": enumerate_plans(oracle_state, prior, stint_models=new_models, **common),
                "no_step": enumerate_plans(state, prior, stint_models=no_step_models, **common),
                "one_stop": enumerate_plans(state, prior, stint_models=base_models, max_stops=1, **common),
            }
            plans["no_cliff"] = sorted(plans["base"], key=lambda p: p.total_ms - p.cliff_ms)
            fresh_same = state.anchor_ms - state.slope_ms_per_lap * state.anchor_age
            lap_row: dict[str, Any] = {
                "lap": L,
                "tyre_age": state.tyre_age_at_start,
                "slope_pred_ms": state.slope_ms_per_lap,
                "slope_obs_live_ms": state.slope_observed_ms,
                "slope_prior_ms": state.slope_prior_ms,
                "fresh_same_pred_ms": fresh_same,
                "fresh_to_pred_ms": pred_to.fresh_ms,
                "slope_to_pred_ms": pred_to.slope_ms,
                "wear_end_pct": state.wear_end_pct,
                "wear_rate_pct": state.wear_rate_pct,
                "box": {},
                "first_stop": {},
                "n_stops": {},
            }
            for v in VARIANTS:
                best = plans[v][0] if plans[v] else None
                lap_row["first_stop"][v] = _first_stop(best)
                lap_row["n_stops"][v] = None if best is None else len(best.stops)
                lap_row["box"][v] = _first_stop(best) == L + 1
            for tol in (1000.0, 2000.0):
                lap_row[f"window_{int(tol / 1000)}s"] = _window(plans["base"], tol)
            # Regret under the observed tyre behaviour (oracle_all): extra race time of a plan vs the best one.
            judge = plans["oracle_all"]
            if judge and plans["base"]:
                driver = [(p, c) for p, c in actual if p > L][:2]
                base_cost = _cost_of(judge, plans["base"][0].stops)
                driver_cost = _cost_of(judge, driver)
                lap_row["regret_base_ms"] = None if base_cost is None else base_cost - judge[0].total_ms
                lap_row["regret_driver_ms"] = None if driver_cost is None else driver_cost - judge[0].total_ms
                lap_row["driver_plan"] = driver
                lap_row["base_plan"] = plans["base"][0].stops
                lap_row["judge_plan"] = judge[0].stops
            row["laps"].append(lap_row)
        results.append(row)
    return {"session_uid": str(job["session_uid"]), "track": job["track"], "stops": results}


def _median(xs: Sequence[float]) -> Optional[float]:
    return float(np.median(xs)) if xs else None


def summarise(races: Sequence[dict[str, Any]], min_age: int = 5) -> dict[str, Any]:
    """Per stop: errors at decision laps with tyre age >= min_age, and planned-stop offsets."""
    per_stop: list[dict[str, Any]] = []
    pooled: dict[str, list[float]] = {k: [] for k in ("slope_err", "fresh_err", "new_slope_err", "fresh_same_err")}
    offsets: dict[str, list[float]] = {v: [] for v in VARIANTS}
    first_call: dict[str, list[int]] = {v: [] for v in VARIANTS}
    regret: dict[str, list[float]] = {"base": [], "driver": []}
    windows: dict[str, list[float]] = {"window_1s": [], "window_2s": []}
    inside: dict[str, list[float]] = {"window_1s": [], "window_2s": []}
    for race in races:
        for st in race["stops"]:
            if st.get("skipped"):
                per_stop.append({"track": st["track"], "in_lap": st["in_lap"], "skipped": st["skipped"]})
                continue
            old, new = st["old_stint"], st["new_stint"]
            laps = [x for x in st["laps"] if x["tyre_age"] >= min_age] or st["laps"]
            slope_err = [x["slope_pred_ms"] - old["slope_ms"] for x in laps]
            fresh_err = [x["fresh_to_pred_ms"] - new["intercept_ms"] for x in laps]
            new_slope_err = [x["slope_to_pred_ms"] - new["slope_ms"] for x in laps]
            fresh_same_err = [x["fresh_same_pred_ms"] - old["intercept_ms"] for x in laps]
            row: dict[str, Any] = {
                "track": st["track"],
                "in_lap": st["in_lap"],
                "compounds": [st["compound_from"], st["compound_to"]],
                "new_stint_first_age": new["first_age"],
                "obs_slope_old_ms": round(old["slope_ms"], 1),
                "obs_slope_new_ms": round(new["slope_ms"], 1),
                "obs_curvature_old": None if old["curvature_ms"] is None else round(old["curvature_ms"], 2),
                "obs_fresh_gain_ms": round(old["intercept_ms"] - new["intercept_ms"], 0),
                "new_stint_age_range": new["age_range"],
                "median_slope_err_ms": round(_median(slope_err), 1),
                "median_fresh_err_ms": round(_median(fresh_err), 0),
                "median_fresh_same_err_ms": round(_median(fresh_same_err), 0),
                "median_new_slope_err_ms": round(_median(new_slope_err), 1),
                "planned_minus_actual": {},
                "first_box_call_lap": {},
            }
            for key in ("window_1s", "window_2s"):
                ws = [x[key] for x in laps if x.get(key)]
                widths = [w[1] - w[0] + 1 for w in ws]
                row[f"{key}_median_width"] = None if not widths else _median(widths)
                row[f"{key}_actual_inside"] = None if not ws else round(
                    sum(1 for w in ws if w[0] <= st["in_lap"] <= w[1]) / len(ws), 2
                )
                windows[key].extend(widths)
                inside[key].extend(1.0 if w[0] <= st["in_lap"] <= w[1] else 0.0 for w in ws)
            rb = [x["regret_base_ms"] for x in laps if x.get("regret_base_ms") is not None]
            rd = [x["regret_driver_ms"] for x in laps if x.get("regret_driver_ms") is not None]
            row["median_regret_base_s"] = None if not rb else round(_median(rb) / 1000.0, 2)
            row["median_regret_driver_s"] = None if not rd else round(_median(rd) / 1000.0, 2)
            if rb:
                regret["base"].append(_median(rb))
            if rd:
                regret["driver"].append(_median(rd))
            pooled["slope_err"].append(_median(slope_err))
            pooled["fresh_err"].append(_median(fresh_err))
            pooled["new_slope_err"].append(_median(new_slope_err))
            pooled["fresh_same_err"].append(_median(fresh_same_err))
            for v in VARIANTS:
                d = [x["first_stop"][v] - st["in_lap"] for x in laps if x["first_stop"][v] is not None]
                row["planned_minus_actual"][v] = None if not d else round(_median(d), 1)
                if d:
                    offsets[v].append(_median(d))
                call = next((x["lap"] + 1 for x in st["laps"] if x["box"][v]), None)
                row["first_box_call_lap"][v] = call
                first_call[v].append((call if call is not None else st["in_lap"]) - st["in_lap"])
            per_stop.append(row)
    ok = [r for r in per_stop if not r.get("skipped") and r["planned_minus_actual"]["base"] is not None]
    offset = np.asarray([r["planned_minus_actual"]["base"] for r in ok], dtype=float)
    corr = {}
    for key in ("median_slope_err_ms", "median_fresh_err_ms", "median_new_slope_err_ms"):
        xs = np.asarray([r[key] for r in ok], dtype=float)
        corr[key] = round(float(np.corrcoef(xs, offset)[0, 1]), 2) if len(ok) >= 3 else None
    return {
        "min_tyre_age": min_age,
        "n_stops": len(pooled["slope_err"]),
        "corr_with_base_offset": corr,
        "window_median_width_laps": {k: _median(v) for k, v in windows.items()},
        "actual_stop_inside_window_share": {k: round(float(np.mean(v)), 2) if v else None for k, v in inside.items()},
        "median_regret_s": {k: None if not v else round(_median(v) / 1000.0, 2) for k, v in regret.items()},
        "mean_regret_s": {k: None if not v else round(float(np.mean(v)) / 1000.0, 2) for k, v in regret.items()},
        "median_errors": {k: None if not v else round(_median(v), 1) for k, v in pooled.items()},
        "mean_errors": {k: None if not v else round(float(np.mean(v)), 1) for k, v in pooled.items()},
        "planned_minus_actual_median": {v: None if not xs else round(_median(xs), 1) for v, xs in offsets.items()},
        "first_box_call_minus_actual_median": {
            v: None if not xs else round(_median(xs), 1) for v, xs in first_call.items()
        },
        "per_stop": per_stop,
    }


def build_jobs(pit_loss_version: str) -> list[dict[str, Any]]:
    """One job per F1 26 race (after the first) with measured "ok" stops; inputs strictly from earlier races."""
    from telemetry.lap_builder import connect
    from telemetry.pit_loss import (
        StopMeasurement,
        f1_26_races,
        load_sessions,
        pit_loss_for,
        profile_as_of,
    )
    from telemetry.pit_loss import models_dir as pit_dir
    from telemetry.race_state import group_by_car, snapshots_from_db
    from telemetry.strategy_sim import load_lap_wing_damage, session_total_laps

    rows = json.loads((pit_dir() / pit_loss_version / "stops.json").read_text(encoding="utf-8"))
    all_stops = [StopMeasurement(**r) for r in rows]
    conn = connect()
    try:
        races = sorted(f1_26_races(load_sessions(conn)), key=lambda s: s.first_seen_at)
    finally:
        conn.close()
    snaps = snapshots_from_db()
    wing = load_lap_wing_damage()
    jobs = []
    for i, race in enumerate(races):
        if i == 0:
            continue
        earlier_uids = {r.session_uid for r in races[:i]}
        cars = group_by_car([s for s in snaps if s.session_uid == race.session_uid])
        if not cars:
            continue
        (uid, vid), hist = sorted(cars.items())[0]
        race_stops = [asdict_stop(s) for s in all_stops if s.session_uid == uid and s.status == "ok"]
        if not race_stops:
            continue
        pit = pit_loss_for(profile_as_of(all_stops, as_of=race.first_seen_at), race.track)
        jobs.append(
            {
                "pit_loss_sd_ms": pit.get("posterior_sd_ms"),
                "session_uid": uid,
                "race_index": i,
                "track": race.track,
                "hist": sorted(hist, key=lambda s: s.lap_number),
                "earlier": [s for s in snaps if s.session_uid in earlier_uids],
                "wing_earlier": {k: w for k, w in wing.items() if k[0] in earlier_uids},
                "wing_by_lap": {lap: w.max_pct for (u, v, lap), w in wing.items() if u == uid and v == vid},
                "stops": race_stops,
                "total_laps": session_total_laps(uid) or max(s.lap_number for s in hist),
                "pit_loss_ms": pit_loss_for(profile_as_of(all_stops, as_of=race.first_seen_at), race.track)[
                    "pit_loss_ms"
                ],
            }
        )
    return jobs


def main(argv: Optional[Sequence[str]] = None) -> int:
    from telemetry.pit_loss import _write
    from telemetry.strategy_model import find_backend_dir

    p = argparse.ArgumentParser(description="Why are stops called early? (replay study)")
    p.add_argument("--pit-loss-version", default="v1")
    p.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")

    jobs = build_jobs(args.pit_loss_version)
    with ProcessPoolExecutor(max_workers=args.workers) as ex:
        results = list(ex.map(_replay_stop, jobs))
    summary = summarise(results)
    out_dir = find_backend_dir() / "models" / "phase6" / "early_stop"
    _write(out_dir / "study.json", {"summary": summary, "races": results})
    print(json.dumps({k: v for k, v in summary.items() if k != "per_stop"}, indent=2))
    for r in summary["per_stop"]:
        if r.get("skipped"):
            print(f"{r['track']:<14} in {r['in_lap']:>3}  skipped: {r['skipped']}")
            continue
        pm = r["planned_minus_actual"]
        print(
            f"{r['track']:<14} in {r['in_lap']:>3} {r['compounds']} age0={r['new_stint_first_age']} "
            f"slope obs {r['obs_slope_old_ms']:>6} err {r['median_slope_err_ms']:>6} | "
            f"fresh err {r['median_fresh_err_ms']:>6} (same {r['median_fresh_same_err_ms']:>6}) | "
            f"new slope obs {r['obs_slope_new_ms']:>6} {r['new_stint_age_range']} err {r['median_new_slope_err_ms']:>6} | "
            f"curv {r['obs_curvature_old']} | regret base {r['median_regret_base_s']} s driver {r['median_regret_driver_s']} s | "
            + " ".join(f"{v}={pm[v]}" for v in VARIANTS)
        )
    return 0


def asdict_stop(s: Any) -> dict[str, Any]:
    return {"in_lap": s.in_lap, "compound_from": s.compound_from, "compound_to": s.compound_to}


if __name__ == "__main__":
    sys.exit(main())
