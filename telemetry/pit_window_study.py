"""
PHASE 6 — calibrate and evaluate uncertainty-aware pit windows (replay).

CLI (from the Backend directory)::

    python -m telemetry.pit_window_study replay  --pit-loss-version v1
    python -m telemetry.pit_window_study evaluate [--write v1]
    python -m telemetry.pit_window_study promote v1

``replay`` re-runs the decision laps of the early-stop study (every lap of
the stint before each measured F1 26 stop, priors from earlier races only)
and stores two cost curves per lap: the engineer's prediction (``base``) and
the same plans priced with the tyre behaviour the race then showed
(``judge``, = early-stop study ``oracle_all``). Cost curve = best total race
time per first-stop lap, plus "no further stop".

``evaluate`` calibrates U(k) on the error of the predicted cost of a k-lap
timing difference, (C(a+k) - C(a)) predicted minus judged, with races
strictly before the evaluated race (chronological; the first races have no
calibration and use the old rule). It then replays both policies:

  old   box when stopping this lap is the cheapest plan
  new   pit_window.decide with the isotonic (per-lap expected delay cost) threshold
  reg   pit_window.decide with the threshold minimising whole-stint regret on earlier races

for every engineer model in ENGINEER_MODELS (new-stint slope phase5_v2 / ns1 x
fresh pace phase5_v2 / fp1 / fp1_learned), and under two judges that differ
only in how the compounds not fitted are priced (JUDGES). It reports, against
the judge (observed tyre behaviour):
  - first box call minus the actual in-lap (early/late)
  - regret: extra race time of the stop lap the policy would have taken,
    priced by the judge at the first decision lap with tyre age >= 5
  - unnecessary box calls: BOX while the judge says some later option is
    at least as good
  - missed necessary stops: STAY OUT while the judge says boxing now beats
    every later option, and the time that cost
``--write`` stores the calibration (fitted on all replayed races) and the
evaluation as models/phase6/pit_window/<version>/; nothing becomes active
until ``promote``.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

import numpy as np

from telemetry.pit_window import (
    NO_STOP,
    Calibration,
    cost_curve,
    decide,
    delay_cost,
    fit_calibration,
    models_dir,
)

logger = logging.getLogger("telemetry.pit_window_study")

MIN_AGE = 5


def _key(k: Any) -> str:
    return str(k)


def _unkey(k: str) -> Any:
    return NO_STOP if k == NO_STOP else int(k)


def _replay(job: dict[str, Any]) -> dict[str, Any]:
    from telemetry.early_stop_study import _actual_stops, _stint_fit
    from telemetry.fresh_pace import CANDIDATES, REPLAY_VARIANTS, fit_fresh_pace
    from telemetry.next_stint import fit_next_stint, observed_current_stint
    from telemetry.strategy_model import build_state, fit_prior, softness
    from telemetry.strategy_sim import (
        Damage,
        default_compounds,
        engineer_stint_models,
        enumerate_plans,
        fit_damage_cost,
        new_stint_model,
    )

    from telemetry import range_judge
    from telemetry.race_state import race_start_rule, set_race_start_rule

    set_race_start_rule(job.get("start_rule", "off"))
    hist = job["hist"]
    judge_rules = (range_judge.JUDGE_RULE, "first_two_laps")
    judge_prior, judge_cost = {}, {}
    for rule in judge_rules:
        with race_start_rule(rule):
            judge_prior[rule] = fit_prior(job["earlier"])
            judge_cost[rule] = fit_damage_cost(job["earlier"], job["wing_earlier"])
    prior = fit_prior(job["earlier"])
    ns = fit_next_stint(job["earlier"])
    earlier_uids = {str(u) for u in job["earlier_uids"]}
    assert str(job["session_uid"]) not in earlier_uids
    fp_rows = [t for t in job["fresh_rows"] if t["session_uid"] in earlier_uids]
    fps = {name: fit_fresh_pace(fp_rows, **CANDIDATES[cand]) for name, cand in REPLAY_VARIANTS.items()}
    # Judge for the compounds not fitted: relative pace / slope from models fitted on all races.
    alt_fp, alt_ns = job["judge_alt_fp"], job["judge_alt_ns"]
    cost = fit_damage_cost(job["earlier"], job["wing_earlier"])
    wing_by_lap = job["wing_by_lap"]
    total = job["total_laps"]
    by_lap = {s.lap_number: s for s in hist}
    actual = _actual_stops(hist)
    stints: list[dict[str, Any]] = []
    for stop in job["stops"]:
        P = int(stop["in_lap"])
        cur = by_lap.get(P - 1)
        nxt = next((by_lap[n] for n in sorted(by_lap) if n > P and not by_lap[n].pit_this_lap), None)
        if cur is None or nxt is None or cur.stint_id is None or nxt.stint_id is None:
            continue
        old_fit, new_fit = _stint_fit(hist, cur.stint_id), _stint_fit(hist, nxt.stint_id)
        if old_fit is None or new_fit is None:
            continue
        to_code = int(stop["compound_to"])
        stint_laps = sorted(s.lap_number for s in hist if s.stint_id == cur.stint_id)
        used_before = {
            int(s.compound_at_start) for s in hist if s.lap_number < stint_laps[0] and s.compound_at_start is not None
        }
        evidence_by_rule = {}
        for rule in judge_rules:
            with race_start_rule(rule):
                ev = range_judge.stint_evidence(hist, cur.stint_id, P)
            if ev is not None:
                evidence_by_rule[rule] = ev
        laps = []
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
            anchor = [s for s in seen if s.stint_id == snap.stint_id][-3:]
            dmg = Damage(
                front_wing_pct=wing_by_lap.get(L, 0.0),
                anchor_front_wing_pct=float(np.mean([wing_by_lap.get(s.lap_number, 0.0) for s in anchor]))
                if anchor
                else 0.0,
                ms_per_pct=cost.effective_ms_per_pct(),
            )
            common = dict(
                total_laps=total,
                current_compound=code,
                used_compounds=used_before | ({int(code)} if code is not None else set()),
                compounds=cands,
                damage=dmg,
                pit_loss_ms=job["pit_loss_ms"],
            )

            def curve(models, st=state):
                return {_key(k): v for k, v in cost_curve(enumerate_plans(st, prior, stint_models=models, **common)).items()}

            base_models = {c: new_stint_model(state, prior, c) for c in cands}
            pred_to = base_models[to_code]
            fresh_shift = new_fit["intercept_ms"] - pred_to.fresh_ms
            slope_shift = new_fit["slope_ms"] - pred_to.slope_ms
            judge_models = {
                c: replace(m, fresh_ms=m.fresh_ms + fresh_shift, slope_ms=max(0.0, m.slope_ms + slope_shift))
                for c, m in base_models.items()
            }
            s_to = softness(to_code)
            judge_alt_models = {
                c: replace(
                    m,
                    fresh_ms=new_fit["intercept_ms"] - (alt_fp.g(softness(c)) - alt_fp.g(s_to)),
                    slope_ms=max(0.0, new_fit["slope_ms"] * alt_ns.base_ms(softness(c)) / alt_ns.base_ms(s_to)),
                )
                for c, m in base_models.items()
            }
            judge_state = replace(state, slope_ms_per_lap=old_fit["slope_ms"])
            observed = observed_current_stint(seen, snap)
            row = {
                "lap": L,
                "tyre_age": state.tyre_age_at_start,
                "base": curve(base_models),
                "judge": curve(judge_models, judge_state),
                "judge_alt": curve(judge_alt_models, judge_state),
                "new_slope_obs_ms": new_fit["slope_ms"],
                "new_slope_v2_ms": pred_to.slope_ms,
                "fresh_obs_ms": new_fit["intercept_ms"],
                "fresh_v2_ms": pred_to.fresh_ms,
            }
            variants = {"ns1": (ns, None)} if ns is not None else {}
            for fp_name, fp in fps.items():
                variants[fp_name] = (None, fp)
                if ns is not None:
                    variants[f"ns1_{fp_name}"] = (ns, fp)
            for name, (ns_m, fp_m) in variants.items():
                models, source = engineer_stint_models(
                    state, prior, cands, observed, ns_m, fp_m, current_code=code
                )
                row[f"base_{name}"] = curve(models)
                if ns_m is not None and fp_m is None:
                    row["new_slope_ns1_ms"] = models[to_code].slope_ms
                if fp_m is not None and ns_m is None:
                    row[f"fresh_{name}_ms"] = models[to_code].fresh_ms
                    row[f"fresh_{name}_source"] = source
            if ns is not None:
                # Diagnostic only (uses the observed new-stint intercept): is a degradation gain
                # hidden by the fresh-pace error?
                ns_models, _ = engineer_stint_models(state, prior, cands, observed, ns, None, current_code=code)
                for name, models in (("diag_v2_fresh", base_models), ("diag_ns1_fresh", ns_models)):
                    row[name] = curve({c: replace(m, fresh_ms=m.fresh_ms + fresh_shift) for c, m in models.items()})
            if range_judge.JUDGE_RULE in evidence_by_rule:
                state_by_rule, plan_kwargs = {}, None
                for rule in judge_rules:
                    with race_start_rule(rule):
                        state_by_rule[rule] = build_state(snap, seen, judge_prior[rule])
                j_state = state_by_rule[range_judge.JUDGE_RULE]
                if j_state is not None:
                    j_dmg = replace(dmg, ms_per_pct=judge_cost[range_judge.JUDGE_RULE].effective_ms_per_pct())
                    plan_kwargs = {k: v for k, v in common.items() if k != "pit_loss_ms"} | {"damage": j_dmg}
                    j_prior = judge_prior[range_judge.JUDGE_RULE]
                    row.update(
                        range_judge.judge_curves(
                            evidence_by_rule=evidence_by_rule,
                            state_by_rule=state_by_rule,
                            prior_by_rule=judge_prior,
                            cands=cands,
                            to_code=to_code,
                            engineer_wear={c: new_stint_model(j_state, j_prior, c).wear_rate_pct for c in cands},
                            fam_fp=job.get("judge_family_fp"),
                            fam_ns=job.get("judge_family_ns"),
                            plan_kwargs=plan_kwargs,
                            pit_loss_ms=job["pit_loss_ms"],
                            pit_loss_sd_ms=job.get("pit_loss_sd_ms"),
                            in_lap=P,
                            driver_stops=[(p, c) for p, c in actual if p >= P],
                        )
                    )
            laps.append(row)
        stints.append(
            {
                "in_lap": P,
                "compound_from": stop["compound_from"],
                "compound_to": to_code,
                "driver_stops": [p for p, _ in actual],
                "safety_car_laps": sorted(s.lap_number for s in hist if s.had_safety_car and s.lap_number >= stint_laps[0]),
                "evidence": evidence_by_rule.get(range_judge.JUDGE_RULE),
                "laps": laps,
            }
        )
    return {
        "session_uid": str(job["session_uid"]),
        "race_index": job["race_index"],
        "track": job["track"],
        "total_laps": total,
        "stints": stints,
    }


# --------------------------------------------------------------------------- calibration


def _engineer(lap: dict[str, Any], key: str) -> dict[str, float]:
    """Curve ``key``; a model with ns1 falls back to the same model without it when the earlier
    races had too few stints for the ns1 curve (``base_ns1_fpr`` -> ``base_fpr``, ``base_ns1`` -> ``base``)."""
    for k in (key, key.replace("_ns1", ""), "base"):
        if lap.get(k):
            return lap[k]
    return lap["base"]


def _curves(
    lap: dict[str, Any], key: str = "base", judge: str = "judge"
) -> tuple[dict[Any, float], dict[Any, float]]:
    """(engineer curve ``key``, judge curve ``judge``)."""
    return (
        {_unkey(k): v for k, v in _engineer(lap, key).items()},
        {_unkey(k): v for k, v in lap[judge].items()},
    )


def timing_errors(races: Sequence[dict[str, Any]], key: str = "base", judge: str = "judge") -> list[tuple[int, float]]:
    """(k, predicted - judged cost difference between two first-stop options k laps apart).

    Pairs are anchored at the stop-now lap and at the predicted best lap, the
    two references ``decide`` uses.
    """
    out: list[tuple[int, float]] = []
    for race in races:
        T = race["total_laps"]
        for st in race["stints"]:
            for lap in st["laps"]:
                base, jc = _curves(lap, key, judge)
                best = min(base, key=lambda k: base[k])
                anchors = {lap["lap"] + 1, best}
                for a in anchors:
                    if a not in base or a not in jc:
                        continue
                    ia = T if a == NO_STOP else a
                    for o in base:
                        if o == a or o not in jc:
                            continue
                        io = T if o == NO_STOP else o
                        k = abs(io - ia)
                        out.append((k, (base[o] - base[a]) - (jc[o] - jc[a])))
    return out


def delay_pairs(races: Sequence[dict[str, Any]], key: str = "base", judge: str = "judge") -> list[tuple[float, float]]:
    """(predicted, judged) cost of not boxing now (pit_window.delay_cost), one per decision lap."""
    out: list[tuple[float, float]] = []
    for race in races:
        for st in race["stints"]:
            for lap in st["laps"]:
                base, jc = _curves(lap, key, judge)
                p, j = delay_cost(base, lap["lap"]), delay_cost(jc, lap["lap"])
                if p is not None and j is not None:
                    out.append((p[1], j[1]))
    return out


def calibrate(races: Sequence[dict[str, Any]], key: str = "base", judge: str = "judge") -> Calibration:
    return fit_calibration(
        timing_errors(races, key, judge), delay_pairs(races, key, judge), [r["session_uid"] for r in races]
    )


# --------------------------------------------------------------------------- policy replay


def _policy_call(base: dict[Any, float], lap: int, total: int, cal: Optional[Calibration]) -> bool:
    return decide(base, lap, total, cal)["call"] == "BOX"


def _continue(last: dict[str, Any], total: int, cal: Optional[Calibration], key: str = "base") -> Any:
    """Stop lap of a policy that had not boxed by the driver's in-lap.

    The race after that lap ran on new tyres, so the policy keeps deciding on
    the last prediction it had (the curve at the lap before the in-lap),
    dropping the options that have passed, until it boxes or no stop is left.
    """
    base, _ = _curves(last, key)
    L = last["lap"] + 1
    while True:
        curve = {o: c for o, c in base.items() if o == NO_STOP or o >= L + 1}
        if not any(o != NO_STOP for o in curve):
            return NO_STOP
        if decide(curve, L, total, cal)["call"] == "BOX":
            return L + 1
        L += 1


def _ref_lap(laps: Sequence[dict[str, Any]], earliest_stop: Optional[int]) -> dict[str, Any]:
    """Lap whose judged curve prices the regret: first lap with tyre age >= MIN_AGE, or earlier
    if a compared policy stops before that (its stop must still be an option)."""
    ref = next((x for x in laps if x["tyre_age"] >= MIN_AGE), laps[0])
    if earliest_stop is not None and ref["lap"] + 1 > earliest_stop:
        ref = next((x for x in reversed(laps) if x["lap"] + 1 <= earliest_stop), laps[0])
    return ref


def evaluate_policy(
    races: Sequence[dict[str, Any]],
    cal_for: Any,
    earliest_stop: Optional[dict[tuple[str, int], int]] = None,
    key: str = "base",
    judge: str = "judge",
) -> dict[str, Any]:
    """``cal_for(race)`` returns the Calibration to use for that race (None = old rule);
    ``key`` the engineer's cost curve (``base`` = phase5_v2, ``base_ns1``).

    ``earliest_stop[(uid, in_lap)]`` is the earliest stop of all compared
    policies, so every policy's regret is priced from the same lap.
    """
    per_stint = []
    unnecessary: list[float] = []
    missed: list[float] = []
    n_laps = 0
    n_box = 0
    for race in races:
        T = race["total_laps"]
        cal = cal_for(race)
        for st in race["stints"]:
            laps = st["laps"]
            if not laps:
                continue
            P = st["in_lap"]
            first_call = None
            for lap in laps:
                base, jc = _curves(lap, key, judge)
                L = lap["lap"]
                now = L + 1
                box = _policy_call(base, L, T, cal)
                n_laps += 1
                later = [jc[o] for o in jc if o != now]
                if now in jc and later:
                    margin = min(later) - jc[now]
                    if box and margin <= 0:
                        unnecessary.append(-margin)
                    if not box and margin > 0:
                        missed.append(margin)
                if box:
                    n_box += 1
                    if first_call is None:
                        first_call = now
            censored = first_call is None
            stop = first_call if first_call is not None else _continue(laps[-1], T, cal, key)
            ref = _ref_lap(laps, (earliest_stop or {}).get((race["session_uid"], P)))
            _, judge0 = _curves(ref, key, judge)
            best0 = min(judge0.values()) if judge0 else None
            regret = judge0[stop] - best0 if best0 is not None and stop in judge0 else None
            judge_best = min(judge0, key=lambda k: judge0[k]) if judge0 else None
            per_stint.append(
                {
                    "session_uid": race["session_uid"],
                    "track": race["track"],
                    "in_lap": P,
                    "ref_lap": ref["lap"],
                    "first_box_call": first_call,
                    "policy_stop": stop,
                    "call_minus_actual": None if first_call is None else first_call - P,
                    "stop_minus_actual": None if stop == NO_STOP else stop - P,
                    "judge_best_lap": judge_best,
                    "regret_s": None if regret is None else round(regret / 1000.0, 2),
                    "censored": censored,
                    "calibrated": cal is not None,
                }
            )
    regrets = [s["regret_s"] for s in per_stint if s["regret_s"] is not None]
    offsets = [s["call_minus_actual"] for s in per_stint if s["call_minus_actual"] is not None]
    return {
        "n_stints": len(per_stint),
        "n_decision_laps": n_laps,
        "box_calls": n_box,
        "never_called_before_actual": sum(1 for s in per_stint if s["first_box_call"] is None),
        "first_call_minus_actual_median": None if not offsets else float(np.median(offsets)),
        "first_call_early_by_3plus": sum(1 for o in offsets if o <= -3),
        "stop_minus_actual": [s["stop_minus_actual"] for s in per_stint],
        "stop_minus_judge_best": [
            None
            if s["policy_stop"] == NO_STOP or s["judge_best_lap"] in (NO_STOP, None)
            else s["policy_stop"] - s["judge_best_lap"]
            for s in per_stint
        ],
        "regret_median_s": None if not regrets else round(float(np.median(regrets)), 2),
        "regret_mean_s": None if not regrets else round(float(np.mean(regrets)), 2),
        "regret_p90_s": None if not regrets else round(float(np.quantile(regrets, 0.9)), 2),
        "regret_total_s": None if not regrets else round(float(np.sum(regrets)), 2),
        "unnecessary_box_calls": len(unnecessary),
        "unnecessary_box_cost_s": round(sum(unnecessary) / 1000.0, 2),
        "missed_necessary_laps": len(missed),
        "missed_necessary_cost_s": round(sum(missed) / 1000.0, 2),
        "missed_necessary_cost_median_s": None if not missed else round(float(np.median(missed)) / 1000.0, 2),
        "missed_necessary_cost_max_s": None if not missed else round(max(missed) / 1000.0, 2),
        "per_stint": per_stint,
    }


def chronological(races: Sequence[dict[str, Any]], key: str = "base", judge: str = "judge"):
    """Calibration per race from strictly earlier races (cached)."""
    cache: dict[int, Optional[Calibration]] = {}

    def cal_for(race: dict[str, Any]) -> Optional[Calibration]:
        i = race["race_index"]
        if i not in cache:
            cal = calibrate([r for r in races if r["race_index"] < i], key, judge)
            cache[i] = cal if cal.box_threshold_ms is not None else None
        return cache[i]

    return cal_for


def common_earliest(results: Sequence[dict[str, Any]]) -> dict[tuple[str, int], int]:
    earliest: dict[tuple[str, int], int] = {}
    for res in results:
        for s in res["per_stint"]:
            if s["policy_stop"] != NO_STOP:
                k = (s["session_uid"], s["in_lap"])
                earliest[k] = min(earliest.get(k, s["policy_stop"]), s["policy_stop"])
    return earliest


def regret_threshold(
    races: Sequence[dict[str, Any]], key: str = "base", judge: str = "judge"
) -> Optional[Calibration]:
    """Calibration whose box threshold minimises the judged regret of whole stints on ``races``
    (unnecessary urgency and waiting too long both count). Candidates: 0 (= box when cheapest)
    and the deciles of the positive predicted delay costs; ties go to the larger threshold.
    None while the isotonic calibration has no evidence either (same races, same rule)."""
    base_cal = calibrate(races, key, judge)
    if base_cal.box_threshold_ms is None:
        return None
    pred = [p for p, _ in delay_pairs(races, key, judge) if p > 0]
    cands = sorted({0.0} | {float(q) for q in np.quantile(pred, np.linspace(0.1, 0.9, 9))} if pred else {0.0})
    cals = {t: replace(base_cal, box_threshold_ms=t, version="regret") for t in cands}
    first = [evaluate_policy(races, lambda r, c=c: c, key=key, judge=judge) for c in cals.values()]
    earliest = common_earliest(first)
    totals = {
        t: sum(s["regret_s"] or 0.0 for s in evaluate_policy(races, lambda r, c=c: c, earliest, key, judge)["per_stint"])
        for t, c in cals.items()
    }
    best = min(totals.values())
    return cals[max(t for t, v in totals.items() if v <= best + 1e-9)]


def regret_chronological(races: Sequence[dict[str, Any]], key: str = "base", judge: str = "judge"):
    cache: dict[int, Optional[Calibration]] = {}

    def cal_for(race: dict[str, Any]) -> Optional[Calibration]:
        i = race["race_index"]
        if i not in cache:
            cache[i] = regret_threshold([r for r in races if r["race_index"] < i], key, judge)
        return cache[i]

    return cal_for


# Engineer predictions: new-stint slope (phase5_v2 / ns1) x fresh pace (phase5_v2 / fp1 = current-stint
# reference with the assumed 300 ms/step / fp1_learned = plus learned offset and compound step).
ENGINEER_MODELS: dict[str, str] = {
    "base": "phase5_v2",
    "base_ns1": "ns1",
    "base_fpr": "phase5_v2+fp1",
    "base_ns1_fpr": "ns1+fp1",
    "base_fpl": "phase5_v2+fp1_learned",
    "base_ns1_fpl": "ns1+fp1_learned",
}
# judge: other compounds priced relative to the fitted one with phase5_v2's step and slope prior;
# judge_alt: with fp1_learned's step and ns1's compound curve fitted on all races (robustness check).
JUDGES: tuple[str, ...] = ("judge", "judge_alt")
LIVE_POLICY = "old_base"
# Not deployable: fresh pace set to the observed new-stint intercept.
DIAGNOSTIC_CURVES: tuple[str, ...] = ("diag_v2_fresh", "diag_ns1_fresh")


def run_evaluation(races: Sequence[dict[str, Any]], judge: str = "judge") -> dict[str, Any]:
    """Old rule (box when cheapest) and the chronologically calibrated window, for every engineer
    model. Every policy is priced by the same judge from the same lap per stint."""
    chrono = {key: chronological(races, key, judge) for key in ENGINEER_MODELS}
    by_regret = {key: regret_chronological(races, key, judge) for key in ENGINEER_MODELS}
    policies: dict[str, tuple[Any, str]] = {}
    for key in ENGINEER_MODELS:
        policies[f"old_{key}"] = (lambda r: None, key)
        policies[f"new_{key}"] = (chrono[key], key)
        policies[f"reg_{key}"] = (by_regret[key], key)
    groups = [policies]
    if judge == "judge":
        groups.append({f"old_{diag}": (lambda r: None, diag) for diag in DIAGNOSTIC_CURVES})
    out: dict[str, Any] = {}
    # Each group shares one pricing lap per stint; the diagnostics must not move the main group's.
    for group in groups:
        earliest = common_earliest([evaluate_policy(races, c, key=k, judge=judge) for c, k in group.values()])
        out.update(
            {name: evaluate_policy(races, cal_for, earliest, key, judge) for name, (cal_for, key) in group.items()}
        )

    def thresholds(cal_for: Any) -> list[Optional[float]]:
        return [
            None if cal_for(r) is None else round(cal_for(r).box_threshold_ms / 1000.0, 2)
            for r in sorted(races, key=lambda r: r["race_index"])
        ]

    out["thresholds_s"] = {
        **{f"new_{key}": thresholds(chrono[key]) for key in ENGINEER_MODELS},
        **{f"reg_{key}": thresholds(by_regret[key]) for key in ENGINEER_MODELS},
    }
    return out


PREDICTIONS: dict[str, tuple[str, str, dict[str, str]]] = {
    "slope": ("new_slope_obs_ms", "new_slope_v2_ms", {"phase5_v2": "new_slope_v2_ms", "ns1": "new_slope_ns1_ms"}),
    "fresh": (
        "fresh_obs_ms",
        "fresh_v2_ms",
        {"phase5_v2": "fresh_v2_ms", "fp1": "fresh_fpr_ms", "fp1_learned": "fresh_fpl_ms"},
    ),
}


def prediction_errors(races: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Predicted minus observed new-stint slope and fresh pace (compound actually fitted), at every
    decision lap and per stint (median over its laps with tyre age >= MIN_AGE)."""
    out: dict[str, Any] = {}
    for what, (obs, fallback, models) in PREDICTIONS.items():
        out[what] = {}
        for name, field in models.items():
            per_stint, laps_err = [], []
            for race in races:
                for st in race["stints"]:
                    laps = [x for x in st["laps"] if x["tyre_age"] >= MIN_AGE] or st["laps"]
                    if not laps:
                        continue
                    e = [x.get(field, x[fallback]) - x[obs] for x in laps]
                    laps_err.extend(e)
                    per_stint.append(float(np.median(e)))
            s, l = np.asarray(per_stint), np.asarray(laps_err)
            out[what][name] = {
                "n_stints": len(s),
                "stint_mae_ms": round(float(np.mean(np.abs(s))), 1),
                "stint_median_abs_ms": round(float(np.median(np.abs(s))), 1),
                "stint_bias_ms": round(float(np.mean(s)), 1),
                "lap_mae_ms": round(float(np.mean(np.abs(l))), 1),
                "per_stint_ms": [round(v, 1) for v in s],
            }
    return out


def paired(a: dict[str, Any], b: dict[str, Any], n_boot: int = 4000, seed: int = 0) -> dict[str, Any]:
    """Regret of policy b minus policy a, per stint (negative = b better). Uncertainty by resampling
    races (stints of one race are not independent); no significance test is claimed."""
    rows = [
        (x["session_uid"], x["track"], x["in_lap"], y["regret_s"] - x["regret_s"])
        for x, y in zip(a["per_stint"], b["per_stint"])
        if x["regret_s"] is not None and y["regret_s"] is not None
    ]
    by_race: dict[str, list[float]] = {}
    for uid, _t, _p, d in rows:
        by_race.setdefault(uid, []).append(d)
    uids = sorted(by_race)
    total = float(sum(d for *_, d in rows))
    rng = np.random.default_rng(seed)
    boot = [sum(sum(by_race[u]) for u in rng.choice(uids, len(uids))) for _ in range(n_boot)]
    loro = [total - sum(by_race[u]) for u in uids]
    race_tot = {u: sum(v) for u, v in by_race.items()}
    worst = sorted(rows, key=lambda r: -r[3])[:3]
    return {
        "n_stints": len(rows),
        "n_races": len(uids),
        "total_diff_s": round(total, 2),
        "total_diff_90pct_race_bootstrap_s": [round(float(v), 2) for v in np.quantile(boot, [0.05, 0.95])],
        "total_diff_leave_one_race_out_range_s": [round(min(loro), 2), round(max(loro), 2)],
        "races_better": sum(1 for v in race_tot.values() if v < -0.005),
        "races_worse": sum(1 for v in race_tot.values() if v > 0.005),
        "stints_better": sum(1 for *_, d in rows if d < -0.005),
        "stints_worse": sum(1 for *_, d in rows if d > 0.005),
        "largest_regressions": [{"track": t, "in_lap": p, "diff_s": round(d, 2)} for _u, t, p, d in worst if d > 0],
    }


# --------------------------------------------------------------------------- CLI


def _replay_path(start_rule: Optional[str] = None):
    """``replay.json`` = the baseline replay (before the race-start rule existed)."""
    return models_dir() / ("replay.json" if start_rule is None else f"replay_{start_rule}.json")


def main(argv: Optional[Sequence[str]] = None) -> int:
    from telemetry.pit_loss import _write

    p = argparse.ArgumentParser(description="Uncertainty-aware pit windows: replay, evaluate, promote.")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("replay")
    r.add_argument("--pit-loss-version", default="v1")
    r.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    r.add_argument("--start-rule", choices=("off", "standing_start", "first_two_laps"), default="off",
                   help="race-start rule of the engineer's fits (the range judge always uses its own)")
    e = sub.add_parser("evaluate")
    e.add_argument("--replay", choices=("off", "standing_start", "first_two_laps"),
                   help="replay_<rule>.json instead of the baseline replay.json")
    e.add_argument("--write", metavar="VERSION")
    e.add_argument("--key", choices=sorted(ENGINEER_MODELS), default="base",
                   help="engineer predictions the written calibration is fitted on")
    e.add_argument("--rule", choices=("isotonic", "regret"), default="isotonic",
                   help="box threshold: per-lap isotonic (v1) or minimum whole-stint regret")
    pr = sub.add_parser("promote")
    pr.add_argument("version")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")

    if args.cmd == "replay":
        from telemetry.early_stop_study import build_jobs

        from telemetry import range_judge
        from telemetry.fresh_pace import CANDIDATES, fit_fresh_pace, load_transitions
        from telemetry.next_stint import NextStintModel, fit_next_stint
        from telemetry.next_stint import models_dir as ns_dir
        from telemetry.race_state import race_start_rule, snapshots_from_db

        jobs = build_jobs(args.pit_loss_version)
        with race_start_rule(args.start_rule):
            rows = load_transitions()
        # Judges only (never the engineer): fitted on every F1 26 race.
        judge_fp = fit_fresh_pace(rows, **CANDIDATES["ols+huber"])
        judge_ns = NextStintModel(**json.loads((ns_dir() / "ns1" / "model.json").read_text(encoding="utf-8")))
        race_uids = {j["session_uid"] for j in jobs} | {s.session_uid for j in jobs for s in j["earlier"]}
        with race_start_rule(range_judge.JUDGE_RULE):
            fam_fp = fit_fresh_pace(load_transitions(), **CANDIDATES["ols+huber"])
            fam_ns = fit_next_stint([s for s in snapshots_from_db() if s.session_uid in race_uids])
        for j in jobs:
            j["earlier_uids"] = sorted({s.session_uid for s in j["earlier"]})
            j["fresh_rows"] = rows
            j["judge_alt_fp"], j["judge_alt_ns"] = judge_fp, judge_ns
            j["judge_family_fp"], j["judge_family_ns"] = fam_fp, fam_ns
            j["start_rule"] = args.start_rule
        with ProcessPoolExecutor(max_workers=args.workers) as ex:
            races = list(ex.map(_replay, jobs))
        _write(_replay_path(args.start_rule), {
            "pit_loss_version": args.pit_loss_version, "start_rule": args.start_rule,
            "judge_rule": range_judge.JUDGE_RULE, "races": races,
        })
        print(f"replayed {sum(len(s['laps']) for r in races for s in r['stints'])} decision laps")
        return 0

    if args.cmd == "promote":
        d = models_dir() / args.version
        if not (d / "calibration.json").exists():
            raise SystemExit(f"{d} has no calibration.json")
        _write(models_dir() / "active.json", {"active": args.version, "promoted_at": datetime.now(timezone.utc).isoformat()})
        print(f"active pit-window calibration: {args.version}")
        return 0

    races = json.loads(_replay_path(args.replay).read_text(encoding="utf-8"))["races"]
    errors = prediction_errors(races)
    for what, models in errors.items():
        for name, e in models.items():
            print(
                f"{what:<5} {name:<12} stints {e['n_stints']}  MAE {e['stint_mae_ms']:>6}  median |e| "
                f"{e['stint_median_abs_ms']:>6}  bias {e['stint_bias_ms']:>7}  (all laps MAE {e['lap_mae_ms']})"
            )
    report: dict[str, Any] = {"prediction_errors": errors, "judges": {}}
    for judge in JUDGES:
        result = run_evaluation(races, judge)
        thresholds = result.pop("thresholds_s")
        summary = {name: {k: v for k, v in res.items() if k != "per_stint"} for name, res in result.items()}
        comparisons = {
            name: {ref: paired(result[ref], result[name]) for ref in (LIVE_POLICY, "new_base")}
            for name in result
            if not name.startswith("old_diag")
        }
        report["judges"][judge] = {
            "summary": summary, "thresholds_s": thresholds, "paired": comparisons, "detail": result,
        }
        print(f"\n=== {judge} ===")
        for name, s in summary.items():
            c = comparisons.get(name, {}).get(LIVE_POLICY)
            print(
                f"{name:<20} box {s['box_calls']:>3}  call-actual {str(s['first_call_minus_actual_median']):>5}  "
                f"early3+ {s['first_call_early_by_3plus']:>2}  regret med/mean/p90/total "
                f"{s['regret_median_s']}/{s['regret_mean_s']}/{s['regret_p90_s']}/{s['regret_total_s']} s  "
                f"unnecessary {s['unnecessary_box_calls']:>2} ({s['unnecessary_box_cost_s']} s)  "
                f"missed {s['missed_necessary_laps']:>2} ({s['missed_necessary_cost_s']} s)"
                + (
                    ""
                    if not c
                    else f"  | vs live {c['total_diff_s']:+.1f} s [{c['total_diff_90pct_race_bootstrap_s'][0]:+.1f}, "
                    f"{c['total_diff_90pct_race_bootstrap_s'][1]:+.1f}] LORO [{c['total_diff_leave_one_race_out_range_s'][0]:+.1f}, "
                    f"{c['total_diff_leave_one_race_out_range_s'][1]:+.1f}] races +{c['races_better']}/-{c['races_worse']}"
                )
            )
        for rule in ("old_", "new_", "reg_"):
            names = [LIVE_POLICY] + [f"{rule}{k}" for k in ENGINEER_MODELS if f"{rule}{k}" != LIVE_POLICY]
            print(f"per stint regret (s) [policy stop lap], rule {rule[:-1]}:")
            print(f"{'track':<14} {'in':>3} " + " ".join(f"{n.split('_', 1)[1] if n != LIVE_POLICY else 'live':>13}" for n in names))
            for rows in zip(*(result[n]["per_stint"] for n in names)):
                a = rows[0]
                print(
                    f"{a['track'][:14]:<14} {a['in_lap']:>3} "
                    + " ".join(f"{str(r['regret_s']) + ('*' if r['censored'] else ''):>7}[{str(r['policy_stop']):>4}]" for r in rows)
                )
        print("chronological box thresholds (s):")
        for k, v in thresholds.items():
            print(f"  {k:<18} {v}")
    _write(models_dir() / ("comparison.json" if args.replay is None else f"comparison_{args.replay}.json"), report)
    full = calibrate(races, args.key) if args.rule == "isotonic" else regret_threshold(races, args.key)
    if full is None:
        raise SystemExit("no calibration evidence")
    full.engineer_model = ENGINEER_MODELS[args.key]
    print(
        f"\nall races ({args.key}, {args.rule}): box threshold "
        f"{None if full.box_threshold_ms is None else round(full.box_threshold_ms / 1000, 2)} s "
        f"(n={full.n_delay}, {full.n_delay_positive} with predicted cost > 0); window U(k) "
        + ", ".join("-" if u is None else f"{u / 1000:.2f}" for u in full.u_ms)
        + f"; isotonic {full.isotonic}"
    )
    if args.write:
        d = models_dir() / args.write
        main_judge = report["judges"]["judge"]
        _write(d / "calibration.json", full.to_json())
        _write(
            d / "evaluation.json",
            {
                "engineer_model": full.engineer_model,
                "summary": main_judge["summary"],
                "summary_judge_alt": report["judges"]["judge_alt"]["summary"],
                "paired": main_judge["paired"],
                "thresholds_s": main_judge["thresholds_s"],
                "prediction_errors": errors,
            },
        )
        print(f"wrote {d} (not active; run promote)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
