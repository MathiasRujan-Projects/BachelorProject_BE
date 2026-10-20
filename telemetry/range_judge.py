"""
PHASE 6 — range-based counterfactual evaluation of pit timing.

CLI (from the Backend directory)::

    python -m telemetry.pit_window_study replay --start-rule off
    python -m telemetry.pit_window_study replay --start-rule standing_start
    python -m telemetry.range_judge evaluate

What is observed and what is modelled
-------------------------------------
Observed (fits of laps the car actually drove, race-start laps removed with the
``standing_start`` rule, independent of the engineer being evaluated):
  - the current set up to the driver's in-lap P: OLS slope +- SE, wear rate
  - every later stint of the race: fresh pace at age 0 (+- SE), slope (+- SE), wear rate,
    oldest tyre age reached, per compound (first such stint after P)
Modelled (assumptions, varied across SCENARIOS):
  - the current set after lap P, every new set past its oldest observed age, every compound
    the race did not run, the pit loss, the fuel effect, the race-start rule of the fits.
  - degradation is linear in tyre age. Checked on the 33 F1 26 stints with >= 12 clean laps:
    pooled curvature 0.43 +- 0.39 ms/lap^2 (no systematic acceleration); a last-laps slope is
    dominated by noise, so it is not used as a scenario.

A judge curve gives, per first-stop lap, the best plan cost under one scenario.
Two curves per scenario:
  R:<scenario>  all plans (the model-based answer)
  S:<scenario>  only plans that stay within the evidence: first stop <= P + EXTRAPOLATION_TOL_LAPS,
                every new stint on a compound observed after P and no older than its oldest
                observed age + EXTRAPOLATION_TOL_LAPS (the evidence-based answer)

Regret of a policy's stop lap = its cost minus the best option, priced at one common lap
per stint for every policy and every scenario. It is reported as a range over scenarios,
never as one number, with a verdict:
  bad             evidence- and model-based regret >= MATERIAL_S in every scenario
  fine            evidence- and model-based regret <= MATERIAL_S in every scenario
  uncertain       a range crosses MATERIAL_S, or evidence and model disagree (the supported
                  curve can only reach a stop through an extra stop or a shorter stint)
  bad_model_only  stop beyond the evidence; model-based regret >= MATERIAL_S in every scenario
  not_established stop beyond the evidence and the model-based range does not exclude a small regret
A policy is called better than another only if its total regret is lower in every scenario.

Fairness: every candidate is replayed on the same decision laps (intersection over replays),
priced by the same judge curves (identical across replays, checked), with the window
calibrations fitted on the central judge only. Compounds the race did not run are priced by
the midpoint of two families (phase5_v2: 300 ms/step + additive prior slope; learned: fp1
offsets + ns1 compound ratio, refitted on every race with start laps removed), each family
is also a scenario of its own, so a candidate sharing one family's assumption is not judged
by it alone.

Constants are set a priori, not tuned on the results.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from dataclasses import dataclass, replace
from typing import Any, Optional, Sequence

import numpy as np

from telemetry.race_state import LapSnapshot

logger = logging.getLogger("telemetry.range_judge")

JUDGE_RULE = "standing_start"
EXTRAPOLATION_TOL_LAPS = 3
MATERIAL_S = 3.0
Z90 = 1.645
LATE_SLOPE_LAPS = 8
MIN_LATE_LAPS = 5
MIN_FIT_LAPS = 4
FUEL_EFFECT_DELTA_MS_PER_KG = 5.0


@dataclass(frozen=True)
class Scenario:
    name: str
    family: str = "mid"  # how compounds not run in the race are priced: mid / v2 / learned
    stat: int = 0  # +1 favours stopping earlier (observed slopes at a joint 90% bound), -1 later
    rule: str = JUDGE_RULE  # race-start rule of the observed fits
    pit: int = 0  # pit loss -/+ Z90 * posterior SD
    fuel: int = 0  # fuel effect -/+ FUEL_EFFECT_DELTA_MS_PER_KG through the fuel-corrected slopes
    note: str = ""


SCENARIOS: tuple[Scenario, ...] = (
    Scenario("central", note="observed fits; unobserved compounds at the midpoint of both families"),
    Scenario("stat_early", stat=1, note="joint 90% slope bound: current set steeper, new sets flatter"),
    Scenario("stat_late", stat=-1, note="joint 90% slope bound: current set flatter, new sets steeper"),
    Scenario("family_v2", family="v2", note="unobserved compounds: 300 ms/step, additive prior slope"),
    Scenario("family_learned", family="learned", note="unobserved compounds: fp1 offsets, ns1 compound ratio"),
    Scenario("start_two_laps", rule="first_two_laps", note="race laps 1-2 removed from the fits"),
    Scenario("pit_low", pit=-1, note="pit loss at its lower 90% bound"),
    Scenario("pit_high", pit=1, note="pit loss at its upper 90% bound"),
    Scenario("fuel_low", fuel=-1, note="fuel effect 25 ms/kg"),
    Scenario("fuel_high", fuel=1, note="fuel effect 35 ms/kg"),
)
CENTRAL = "R:central"


# --------------------------------------------------------------------------- observed fits


def observed_fit(hist: Sequence[LapSnapshot], stint_id: int) -> Optional[dict[str, Any]]:
    """OLS of fuel-corrected time on tyre age over the clean laps of one stint (active race-start rule)."""
    from telemetry.ml_models import is_usable_for_degradation
    from telemetry.strategy_model import clean_stint_laps, corrected_time_ms

    laps = [s for s in hist if s.stint_id == stint_id]
    if not laps:
        return None
    clean = clean_stint_laps(hist, max(laps, key=lambda s: s.lap_number))
    if len(clean) < MIN_FIT_LAPS:
        return None
    x = np.asarray([float(s.tyre_age_at_start) for s in clean])  # type: ignore[arg-type]
    y = np.asarray([corrected_time_ms(s) for s in clean], dtype=float)
    sxx = float(np.sum((x - x.mean()) ** 2))
    if sxx <= 0:
        return None
    slope = float(np.sum((x - x.mean()) * (y - y.mean())) / sxx)
    intercept = float(y.mean() - slope * x.mean())
    resid = y - (intercept + slope * x)
    s2 = float(resid @ resid) / max(1, len(x) - 2)
    late = None
    if len(clean) >= MIN_LATE_LAPS:
        xl, yl = x[-LATE_SLOPE_LAPS:], y[-LATE_SLOPE_LAPS:]
        if len(xl) >= MIN_LATE_LAPS and float(np.sum((xl - xl.mean()) ** 2)) > 0:
            late = float(np.polyfit(xl, yl, 1)[0])
    wear = [float(s.wear_delta_avg) for s in laps if is_usable_for_degradation(s, hist)]  # type: ignore[arg-type]
    fuel = [float(s.fuel_consumed_kg) for s in clean if s.fuel_consumed_kg is not None]
    return {
        "stint_id": stint_id,
        "compound": None if clean[0].compound_at_start is None else int(clean[0].compound_at_start),
        "n_laps": len(clean),
        "first_lap": min(s.lap_number for s in laps),
        "last_lap": max(s.lap_number for s in laps),
        "age_range": [int(x.min()), int(x.max())],
        "mean_age": float(x.mean()),
        "slope_ms": slope,
        "se_slope_ms": math.sqrt(s2 / sxx),
        "intercept_ms": intercept,
        "se_intercept_ms": math.sqrt(s2 * (1.0 / len(x) + x.mean() ** 2 / sxx)),
        "late_slope_ms": late,
        "resid_sd_ms": math.sqrt(s2),
        "wear_rate_pct": float(np.mean(wear[-5:])) if wear else None,
        "fuel_rate_kg": float(np.mean(fuel)) if fuel else None,
    }


def stint_evidence(hist: Sequence[LapSnapshot], cur_stint: int, in_lap: int) -> Optional[dict[str, Any]]:
    """Observed fits for one decision stint: the current set and the first later stint per compound."""
    current = observed_fit(hist, cur_stint)
    if current is None:
        return None
    later: dict[int, dict[str, Any]] = {}
    for sid in sorted({s.stint_id for s in hist if s.stint_id is not None and s.lap_number > in_lap}):
        f = observed_fit(hist, sid)
        if f is None or f["compound"] is None:
            continue
        later.setdefault(f["compound"], f)
    max_age = {c: f["age_range"][1] for c, f in later.items()}
    for sid in sorted({s.stint_id for s in hist if s.stint_id is not None and s.lap_number > in_lap}):
        f = observed_fit(hist, sid)
        if f is not None and f["compound"] is not None:
            max_age[f["compound"]] = max(max_age.get(f["compound"], 0), f["age_range"][1])
    return {"current": current, "later": {str(c): f for c, f in later.items()}, "max_age": {str(c): a for c, a in max_age.items()}}


# --------------------------------------------------------------------------- support


def plan_supported(
    stops: Sequence[Sequence[int]],
    in_lap: int,
    total_laps: int,
    max_age: dict[str, int],
    driver_stops: Sequence[Sequence[int]] = (),
) -> bool:
    """Plan stays within the evidence (module docstring). ``max_age`` keyed by compound code as str.

    A new stint identical to one the driver ran (same stop lap, compound and end) is accepted even
    without a pace fit: it costs the same in every option that contains it."""
    first = stops[0][0] if stops else total_laps
    if first - in_lap > EXTRAPOLATION_TOL_LAPS:
        return False
    bounds = [p for p, _ in stops] + [total_laps]
    driver = [(int(p), int(c)) for p, c in driver_stops]
    driver_bounds = [p for p, _ in driver] + [total_laps]
    for k, (p, code) in enumerate(stops):
        end = bounds[k + 1]
        if (int(p), int(code)) in driver and driver_bounds[driver.index((int(p), int(code))) + 1] == end:
            continue
        oldest = max_age.get(str(int(code)))
        if oldest is None:
            return False
        if (end - p) - 1 > oldest + EXTRAPOLATION_TOL_LAPS:
            return False
    return True


def plan_unobserved_compounds(stops: Sequence[Sequence[int]], max_age: dict[str, int]) -> list[int]:
    return sorted({int(c) for _p, c in stops if str(int(c)) not in max_age})


# --------------------------------------------------------------------------- judge models


def _family_offsets(
    family: str, c: int, to_code: int, prior: Any, temp: Optional[float], fam_fp: Any, fam_ns: Any, new_slope: float
) -> tuple[float, float]:
    """(fresh pace offset, slope) of compound ``c`` relative to the observed ``to_code`` stint."""
    from telemetry.strategy_model import softness
    from telemetry.strategy_sim import COMPOUND_STEP_MS

    sc, st = softness(c), softness(to_code)
    if sc is None or st is None:
        return 0.0, new_slope
    v2 = (-COMPOUND_STEP_MS * (sc - st), new_slope + prior.slope_ms(sc, temp) - prior.slope_ms(st, temp))
    if fam_fp is None or fam_ns is None:
        return v2
    learned = (-(fam_fp.g(sc) - fam_fp.g(st)), new_slope * fam_ns.base_ms(sc) / fam_ns.base_ms(st))
    if family == "v2":
        return v2
    if family == "learned":
        return learned
    return (0.5 * (v2[0] + learned[0]), 0.5 * (v2[1] + learned[1]))


def scenario_models(
    sc: Scenario,
    evidence: dict[str, Any],
    state: Any,
    cands: Sequence[int],
    to_code: int,
    prior: Any,
    engineer_wear: dict[int, float],
    fam_fp: Any,
    fam_ns: Any,
) -> tuple[Any, dict[int, Any]]:
    """Judge state (current set) and new-stint models under one scenario."""
    from telemetry.strategy_sim import StintModel

    # Two independent slope errors (current set, new set) moved together: Z90 / sqrt(2) each is a
    # joint 90% bound along the direction that moves the stop. Slopes rotate about the stint's mean
    # observed age (the current set about its anchor), so the laps actually driven keep their pace.
    z = Z90 / math.sqrt(2.0) * sc.stat
    dk = FUEL_EFFECT_DELTA_MS_PER_KG * sc.fuel

    def rotated(f: dict[str, Any], sign: float) -> tuple[float, float]:
        d = sign * z * f["se_slope_ms"] + dk * (f.get("fuel_rate_kg") or 0.0)
        return f["intercept_ms"] - d * f["mean_age"], f["slope_ms"] + d

    cur = evidence["current"]
    _i, cur_slope = rotated(cur, 1.0)
    jstate = replace(
        state,
        slope_ms_per_lap=cur_slope,
        wear_rate_pct=cur["wear_rate_pct"] if cur["wear_rate_pct"] is not None else state.wear_rate_pct,
    )
    later = evidence["later"]
    new_fresh, new_slope = rotated(later[str(to_code)], -1.0)
    models: dict[int, Any] = {}
    for c in cands:
        f = later.get(str(c))
        if f is not None:
            fresh, slope = rotated(f, -1.0)
            wear = f["wear_rate_pct"]
        else:
            d_fresh, slope = _family_offsets(sc.family, c, to_code, prior, state.track_temperature, fam_fp, fam_ns, new_slope)
            fresh = new_fresh + d_fresh
            wear = None
        models[c] = StintModel(c, fresh, max(0.0, slope), engineer_wear[c] if wear is None else max(0.0, wear))
    return jstate, models


def judge_curves(
    *,
    evidence_by_rule: dict[str, dict[str, Any]],
    state_by_rule: dict[str, Any],
    prior_by_rule: dict[str, Any],
    cands: Sequence[int],
    to_code: int,
    engineer_wear: dict[int, float],
    fam_fp: Any,
    fam_ns: Any,
    plan_kwargs: dict[str, Any],
    pit_loss_ms: float,
    pit_loss_sd_ms: Optional[float],
    in_lap: int,
    driver_stops: Sequence[Sequence[int]] = (),
) -> dict[str, Any]:
    """R:/S: curves for every scenario at one decision lap, and the central best plan per option."""
    from telemetry.pit_window import cost_curve
    from telemetry.strategy_sim import enumerate_plans

    out: dict[str, Any] = {}
    fallbacks: list[str] = []
    total = plan_kwargs["total_laps"]
    for sc in SCENARIOS:
        rule = sc.rule
        if evidence_by_rule.get(rule) is None or state_by_rule.get(rule) is None:
            rule = JUDGE_RULE
            if sc.rule != JUDGE_RULE:
                fallbacks.append(sc.name)
        ev, st = evidence_by_rule.get(rule), state_by_rule.get(rule)
        if ev is None or st is None or str(to_code) not in ev["later"]:
            continue
        jstate, models = scenario_models(sc, ev, st, cands, to_code, prior_by_rule[rule], engineer_wear, fam_fp, fam_ns)
        pit = pit_loss_ms + (Z90 * sc.pit * pit_loss_sd_ms if pit_loss_sd_ms else 0.0)
        plans = enumerate_plans(jstate, prior_by_rule[rule], stint_models=models, pit_loss_ms=pit, **plan_kwargs)
        sup = [p for p in plans if plan_supported(p.stops, in_lap, total, ev["max_age"], driver_stops)]
        out[f"R:{sc.name}"] = {str(k): v for k, v in cost_curve(plans).items()}
        out[f"S:{sc.name}"] = {str(k): v for k, v in cost_curve(sup).items()}
        if sc.name == "central":
            best: dict[str, Any] = {}
            for p in plans:
                k = str(p.stops[0][0]) if p.stops else "none"
                if k not in best:
                    best[k] = [list(s) for s in p.stops]
            out["central_plan"] = best
    if fallbacks:
        # No fit / state under the scenario's race-start rule at this lap: priced with JUDGE_RULE.
        out["scenario_fallbacks"] = fallbacks
    return out


# --------------------------------------------------------------------------- evaluation


def merge_replays(replays: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """One race list with engineer curves prefixed by replay tag (``off:base``) on the decision laps
    present in every replay. Judge curves must be identical across replays."""
    tags = list(replays)
    ref = replays[tags[0]]["races"]
    merged: list[dict[str, Any]] = []
    for race in ref:
        others = {t: next((r for r in replays[t]["races"] if r["session_uid"] == race["session_uid"]), None) for t in tags}
        if any(o is None for o in others.values()):
            continue
        stints = []
        for st in race["stints"]:
            per_tag = {t: next((s for s in others[t]["stints"] if s["in_lap"] == st["in_lap"]), None) for t in tags}
            if any(s is None or not s.get("evidence") for s in per_tag.values()):
                continue
            laps_by_tag = {t: {x["lap"]: x for x in s["laps"]} for t, s in per_tag.items()}
            common = sorted(set.intersection(*(set(v) for v in laps_by_tag.values())))
            laps = []
            for L in common:
                first = laps_by_tag[tags[0]][L]
                if CENTRAL not in first:
                    continue
                row = {
                    k: v for k, v in first.items()
                    if k.startswith(("R:", "S:")) or k in ("lap", "tyre_age", "central_plan", "scenario_fallbacks")
                }
                for t in tags:
                    x = laps_by_tag[t][L]
                    for k, v in x[CENTRAL].items():
                        if abs(v - first[CENTRAL][k]) > 1e-6:
                            raise ValueError(f"judge differs between replays at {race['track']} lap {L}")
                    for k, v in x.items():
                        if k == "base" or k.startswith("base_") or k.startswith(("new_slope_", "fresh_")):
                            row[f"{t}:{k}"] = v
                row["judge"] = row[CENTRAL]
                laps.append(row)
            if laps:
                stints.append({**{k: v for k, v in st.items() if k != "laps"}, "laps": laps})
        if stints:
            merged.append({**{k: v for k, v in race.items() if k != "stints"}, "stints": stints})
    return merged


def judge_names(races: Sequence[dict[str, Any]]) -> list[str]:
    names = [f"R:{s.name}" for s in SCENARIOS]
    return [n for n in names if all(n in lap for r in races for st in r["stints"] for lap in st["laps"])]


def verdict(evidence: Optional[list[float]], model: list[float]) -> str:
    if evidence:
        both = list(evidence) + list(model or [])
        if min(both) >= MATERIAL_S:
            return "bad"
        if max(both) <= MATERIAL_S:
            return "fine"
        return "uncertain"
    if model and min(model) >= MATERIAL_S:
        return "bad_model_only"
    return "not_established"


def assess(
    races: Sequence[dict[str, Any]], results: dict[str, dict[str, dict[str, Any]]], judges: Sequence[str]
) -> dict[str, Any]:
    """Per policy and stint: regret ranges (model / evidence), support and verdict.

    ``results[policy][judge]`` = pit_window_study.evaluate_policy output."""
    stint_meta = {(r["session_uid"], st["in_lap"]): (r, st) for r in races for st in r["stints"]}
    out: dict[str, Any] = {}
    for name, by_judge in results.items():
        rows = []
        central = by_judge[CENTRAL]["per_stint"]
        for i, base in enumerate(central):
            race, st = stint_meta[(base["session_uid"], base["in_lap"])]
            stops = {by_judge[j]["per_stint"][i]["policy_stop"] for j in judges}
            assert len(stops) == 1, f"{name}: policy stop depends on the judge"
            stop = base["policy_stop"]
            model = [by_judge[j]["per_stint"][i]["regret_s"] for j in judges]
            evid = [by_judge["S:" + j[2:]]["per_stint"][i]["regret_s"] for j in judges]
            model = [m for m in model if m is not None]
            evidence = None if any(e is None for e in evid) else [float(e) for e in evid]
            P = st["in_lap"]
            T = race["total_laps"]
            beyond = (T if stop == "none" else int(stop)) - P
            ref = next(x for x in st["laps"] if x["lap"] == base["ref_lap"])
            plan = (ref.get("central_plan") or {}).get(str(stop))
            max_age = st["evidence"]["max_age"]
            rows.append({
                "session_uid": base["session_uid"],
                "track": base["track"],
                "in_lap": P,
                "ref_lap": base["ref_lap"],
                "scenario_fallbacks_at_ref_lap": ref.get("scenario_fallbacks", []),
                "policy_stop": stop,
                "first_box_call": base["first_box_call"],
                "laps_beyond_observed_current_set": max(0, beyond),
                "central_plan": plan,
                "central_plan_unobserved_compounds": None if plan is None else plan_unobserved_compounds(plan, max_age),
                "regret_model_s": [round(min(model), 2), round(max(model), 2)] if model else None,
                "regret_evidence_s": None if evidence is None else [round(min(evidence), 2), round(max(evidence), 2)],
                "regret_central_s": base["regret_s"],
                "regret_by_scenario_s": {j[2:]: by_judge[j]["per_stint"][i]["regret_s"] for j in judges},
                "judge_best_central": base["judge_best_lap"],
                "judge_best_range": _best_range(by_judge, judges, i),
                "verdict": verdict(evidence, model),
            })
        counts: dict[str, int] = {}
        for r in rows:
            counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
        totals = {j[2:]: round(sum(by_judge[j]["per_stint"][i]["regret_s"] or 0.0 for i in range(len(central))), 2) for j in judges}
        out[name] = {
            "verdicts": counts,
            "total_regret_model_s": totals,
            "total_regret_model_range_s": [min(totals.values()), max(totals.values())],
            "unnecessary_box_calls_central": by_judge[CENTRAL]["unnecessary_box_calls"],
            "missed_necessary_laps_central": by_judge[CENTRAL]["missed_necessary_laps"],
            "missed_necessary_laps_range": [
                min(by_judge[j]["missed_necessary_laps"] for j in judges),
                max(by_judge[j]["missed_necessary_laps"] for j in judges),
            ],
            "unnecessary_box_calls_range": [
                min(by_judge[j]["unnecessary_box_calls"] for j in judges),
                max(by_judge[j]["unnecessary_box_calls"] for j in judges),
            ],
            "per_stint": rows,
        }
    return out


def _best_range(by_judge: dict[str, Any], judges: Sequence[str], i: int) -> Optional[list[Any]]:
    laps = [by_judge[j]["per_stint"][i]["judge_best_lap"] for j in judges]
    laps = [b for b in laps if b is not None]
    nums = [b for b in laps if b != "none"]
    if not nums:
        return ["none", "none"]
    return [min(nums), max(nums)] + (["none"] if len(nums) < len(laps) else [])


def compare(a: dict[str, Any], b: dict[str, Any], judges: Sequence[str]) -> dict[str, Any]:
    """Policy b vs a (negative = b lower regret), per scenario, plus per-stint robustness."""
    pa, pb = a["per_stint"], b["per_stint"]
    totals = {}
    for j in judges:
        n = j[2:]
        totals[n] = round(sum((y["regret_by_scenario_s"][n] or 0.0) - (x["regret_by_scenario_s"][n] or 0.0) for x, y in zip(pa, pb)), 2)
    better = worse = mixed = same = 0
    ev_better = ev_worse = ev_mixed = ev_n = 0
    races_better: set[str] = set()
    races_worse: set[str] = set()
    for x, y in zip(pa, pb):
        d = [(y["regret_by_scenario_s"][j[2:]] or 0.0) - (x["regret_by_scenario_s"][j[2:]] or 0.0) for j in judges]
        if max(abs(v) for v in d) < 0.005:
            same += 1
        elif max(d) < -MATERIAL_S:
            better += 1
            races_better.add(x["session_uid"])
        elif min(d) > MATERIAL_S:
            worse += 1
            races_worse.add(x["session_uid"])
        else:
            mixed += 1
        if x["regret_evidence_s"] is not None and y["regret_evidence_s"] is not None:
            ev_n += 1
    lo, hi = min(totals.values()), max(totals.values())
    if hi < 0:
        ranking = "b better in every scenario"
    elif lo > 0:
        ranking = "b worse in every scenario"
    else:
        ranking = "not established (scenarios disagree)"
    return {
        "total_diff_by_scenario_s": totals,
        "total_diff_range_s": [lo, hi],
        "ranking": ranking,
        "stints_identical": same,
        "stints_better_by_material_margin_in_every_scenario": better,
        "stints_worse_by_material_margin_in_every_scenario": worse,
        "stints_mixed_or_small": mixed,
        "stints_both_within_evidence": ev_n,
        "races_robustly_better": len(races_better),
        "races_robustly_worse": len(races_worse),
    }


# Engineer models x decision rules evaluated (replay tag : engineer curve, rule).
POLICY_RULES = ("old", "new", "reg")
NAMED_POLICIES: dict[str, str] = {
    "live (phase5_v2, box when cheapest)": "old|off:base",
    "pit-window v1 (phase5_v2, isotonic)": "new|off:base",
    "pit-window v2 (ns1+fp1, regret)": "reg|off:base_ns1_fpr",
    "ns1 (box when cheapest)": "old|off:base_ns1",
    "fp1 (box when cheapest)": "old|off:base_fpr",
    "ns1+fp1 (box when cheapest)": "old|off:base_ns1_fpr",
}


def run(replays: dict[str, dict[str, Any]]) -> dict[str, Any]:
    from telemetry.pit_window_study import (
        ENGINEER_MODELS,
        chronological,
        common_earliest,
        evaluate_policy,
        regret_chronological,
    )

    races = merge_replays(replays)
    judges = judge_names(races)
    policies: dict[str, tuple[Any, str]] = {}
    for tag in replays:
        for key in ENGINEER_MODELS:
            k = f"{tag}:{key}"
            policies[f"old|{k}"] = (lambda r: None, k)
            policies[f"new|{k}"] = (chronological(races, k, CENTRAL), k)
            policies[f"reg|{k}"] = (regret_chronological(races, k, CENTRAL), k)
    earliest = common_earliest([evaluate_policy(races, c, key=k, judge=CENTRAL) for c, k in policies.values()])
    results = {
        name: {
            j: evaluate_policy(races, cal_for, earliest, key, j)
            for j in judges + ["S:" + j[2:] for j in judges]
        }
        for name, (cal_for, key) in policies.items()
    }
    assessed = assess(races, results, judges)
    live = assessed["old|off:base"]
    comparisons = {name: compare(live, res, judges) for name, res in assessed.items() if name != "old|off:base"}
    fix_vs_off = {
        name: compare(assessed[name], assessed[name.replace("|off:", "|fix:")], judges)
        for name in assessed
        if "|off:" in name and name.replace("|off:", "|fix:") in assessed
    }
    return {
        "constants": {
            "judge_rule": JUDGE_RULE,
            "extrapolation_tol_laps": EXTRAPOLATION_TOL_LAPS,
            "material_s": MATERIAL_S,
            "z": Z90,
            "late_slope_laps": LATE_SLOPE_LAPS,
            "fuel_effect_delta_ms_per_kg": FUEL_EFFECT_DELTA_MS_PER_KG,
        },
        "scenarios": [{"name": s.name, "note": s.note} for s in SCENARIOS if f"R:{s.name}" in judges],
        "n_races": len(races),
        "n_stints": sum(len(r["stints"]) for r in races),
        "n_decision_laps": sum(len(st["laps"]) for r in races for st in r["stints"]),
        "stints": [
            {
                "track": r["track"], "session_uid": r["session_uid"], "in_lap": st["in_lap"], "total_laps": r["total_laps"],
                "compound_from": st["compound_from"], "compound_to": st["compound_to"], "driver_stops": st["driver_stops"],
                "safety_car_laps": st.get("safety_car_laps"), "evidence": st["evidence"],
            }
            for r in races for st in r["stints"]
        ],
        "policies": assessed,
        "vs_live": comparisons,
        "start_fix_vs_off": fix_vs_off,
        "prediction_errors": prediction_errors(races, list(replays)),
    }


def prediction_errors(races: Sequence[dict[str, Any]], tags: Sequence[str]) -> dict[str, Any]:
    """Predicted minus observed (judge-rule fits) new-stint slope and fresh pace of the compound fitted,
    per stint (median over decision laps with tyre age >= 5), per replay."""
    fields = {
        "slope": {"phase5_v2": "new_slope_v2_ms", "ns1": "new_slope_ns1_ms"},
        "fresh": {"phase5_v2": "fresh_v2_ms", "fp1": "fresh_fpr_ms", "fp1_learned": "fresh_fpl_ms"},
    }
    out: dict[str, Any] = {}
    for tag in tags:
        for what, models in fields.items():
            for name, field in models.items():
                per = []
                for r in races:
                    for st in r["stints"]:
                        new = st["evidence"]["later"].get(str(st["compound_to"]))
                        if new is None:
                            continue
                        truth = new["slope_ms"] if what == "slope" else new["intercept_ms"]
                        laps = [x for x in st["laps"] if x["tyre_age"] >= 5] or st["laps"]
                        e = [x[f"{tag}:{field}"] - truth for x in laps if x.get(f"{tag}:{field}") is not None]
                        if e:
                            per.append(float(np.median(e)))
                if per:
                    a = np.asarray(per)
                    out[f"{tag}:{what}:{name}"] = {
                        "n_stints": len(a), "mae_ms": round(float(np.mean(np.abs(a))), 1),
                        "bias_ms": round(float(np.mean(a)), 1), "per_stint_ms": [round(v, 1) for v in a],
                    }
    return out


# --------------------------------------------------------------------------- CLI

FOCUS_TRACKS = ("Monza", "Monaco", "Jeddah", "Sakhir (Bahrain)", "Hungaroring")


def _fmt_range(r: Optional[list[float]]) -> str:
    return "      -      " if r is None else f"{r[0]:>5.1f}..{r[1]:<5.1f}"


def main(argv: Optional[Sequence[str]] = None) -> int:
    from telemetry.pit_loss import _write
    from telemetry.pit_window import models_dir

    p = argparse.ArgumentParser(description="Range-based counterfactual evaluation of pit timing.")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("evaluate")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    if args.cmd != "evaluate":
        return 1
    replays = {
        "off": json.loads((models_dir() / "replay_off.json").read_text(encoding="utf-8")),
        "fix": json.loads((models_dir() / "replay_standing_start.json").read_text(encoding="utf-8")),
    }
    rep = run(replays)
    _write(models_dir() / "range_evaluation.json", rep)
    print(f"{rep['n_races']} races, {rep['n_stints']} stints, {rep['n_decision_laps']} decision laps; scenarios "
          + ", ".join(s["name"] for s in rep["scenarios"]))
    names = list(NAMED_POLICIES.items()) + [(f"{n} [start fix]", k.replace("|off:", "|fix:")) for n, k in NAMED_POLICIES.items()]
    print(f"\n{'policy':<48} {'total regret range (s)':>22}  verdicts            missed laps  unnecessary  vs live (total diff range, ranking)")
    for label, key in names:
        a = rep["policies"][key]
        c = rep["vs_live"].get(key)
        print(f"{label:<48} {a['total_regret_model_range_s'][0]:>9.1f} .. {a['total_regret_model_range_s'][1]:<9.1f}  "
              f"{json.dumps(a['verdicts']):<40} {str(a['missed_necessary_laps_range']):>9} {str(a['unnecessary_box_calls_range']):>10}  "
              + ("" if c is None else f"[{c['total_diff_range_s'][0]:+.1f}, {c['total_diff_range_s'][1]:+.1f}] {c['ranking']}; "
                 f"stints +{c['stints_better_by_material_margin_in_every_scenario']}/-{c['stints_worse_by_material_margin_in_every_scenario']}"
                 f"/~{c['stints_mixed_or_small']}"))
    print("\nper stint: policy stop [model regret range | evidence regret range] verdict")
    for i, st in enumerate(rep["stints"]):
        print(f"\n{st['track']} in-lap {st['in_lap']} ({st['compound_from']}->{st['compound_to']}), driver stops {st['driver_stops']}, "
              f"SC laps {st['safety_car_laps']}; current set slope {st['evidence']['current']['slope_ms']:.0f}"
              f"±{st['evidence']['current']['se_slope_ms']:.0f} ms/lap; later sets "
              + ", ".join(f"{c}: {f['slope_ms']:.0f}±{f['se_slope_ms']:.0f} ages {f['age_range']}" for c, f in st["evidence"]["later"].items()))
        for label, key in names:
            r = rep["policies"][key]["per_stint"][i]
            print(f"   {label:<48} stop {str(r['policy_stop']):>4} (+{r['laps_beyond_observed_current_set']:>2} beyond)  "
                  f"[{_fmt_range(r['regret_model_s'])}| {_fmt_range(r['regret_evidence_s'])}] {r['verdict']:<16} "
                  f"best {r['judge_best_range']}  unobserved {r['central_plan_unobserved_compounds']}")
    print("\nprediction errors (stint median, ms):")
    for k, v in rep["prediction_errors"].items():
        print(f"  {k:<28} n {v['n_stints']:>2} MAE {v['mae_ms']:>7} bias {v['bias_ms']:>7}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
