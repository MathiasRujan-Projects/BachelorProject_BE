"""Compare a requested pit lap with the published Phase 5 plan.

Nothing here calls the decision engine or writes a new call. A race-time
advantage is included only when both plans can be costed from the published
pit-loss and tyre-life figures. Otherwise the answer says the number is not
available.
"""
from __future__ import annotations

import itertools
import re
from typing import Any, Optional

from telemetry.driver_tyre_speech import speak_plan_line
from telemetry.strategy_sim import cost_explicit_stops, compound_label
from telemetry.voice_talkback.context import RaceContext

_LAP = re.compile(r"\blap\s+(\d{1,3})\b", re.I)
_CODE = re.compile(r"\bC[1-6]\b", re.I)


def baseline_lap(ctx: RaceContext) -> Optional[int]:
    strategy = ctx.strategy or {}
    target = _int(strategy.get("target_lap"))
    if target is not None:
        return target
    window = strategy.get("pit_window") if isinstance(strategy.get("pit_window"), dict) else {}
    first = _int(window.get("first_lap"))
    if first is not None:
        return first
    found = _LAP.search(str(strategy.get("plan") or ""))
    if found:
        return int(found.group(1))
    return None


NEAR_TIE_S = 0.5


def _basis(ctx: RaceContext) -> Optional[dict[str, Any]]:
    raw = (ctx.strategy or {}).get("cost_basis")
    return raw if isinstance(raw, dict) and raw.get("anchor_ms") is not None else None


def _compound_code(basis: dict[str, Any], spoken: Optional[str]) -> Optional[int]:
    if not spoken:
        labels = basis.get("tyre_labels") if isinstance(basis.get("tyre_labels"), dict) else {}
        # Prefer the first modelled compound that is not the current tyre.
        current = basis.get("current_compound")
        for key in basis.get("models") or {}:
            if current is None or str(key) != str(current):
                try:
                    return int(key)
                except (TypeError, ValueError):
                    continue
        return int(current) if current is not None else None
    wanted = spoken.replace(" tyres", "").replace("tyres", "").strip()
    aliases = {
        "soft": "softs",
        "medium": "mediums",
        "hard": "hards",
        "intermediate": "inters",
        "intermediates": "inters",
        "wet": "wets",
        "wets": "wets",
    }
    target = aliases.get(wanted, wanted)
    labels = basis.get("tyre_labels") if isinstance(basis.get("tyre_labels"), dict) else {}
    for code, name in labels.items():
        if str(name).lower() == target:
            try:
                return int(code)
            except (TypeError, ValueError):
                continue
    return None


def _stops_for(ctx: RaceContext, basis: dict[str, Any], lap: int, compound: Optional[int], two_stop: bool) -> Optional[list[tuple[int, int]]]:
    if compound is None:
        return None
    if not two_stop:
        return [(lap, compound)]
    total = int(basis["total_laps"])
    gap = int(basis.get("min_stint_laps") or 3)
    second = total - gap
    if second - lap < gap:
        return None
    return [(lap, compound), (second, compound)]


def _compound_codes(basis: dict[str, Any]) -> list[int]:
    models = basis.get("models") if isinstance(basis.get("models"), dict) else {}
    codes: list[int] = []
    for key in models:
        try:
            codes.append(int(key))
        except (TypeError, ValueError):
            continue
    return sorted(set(codes))


def _search_best_two_stops(
    basis: dict[str, Any],
    *,
    fixed_lap: Optional[int] = None,
    fixed_code: Optional[int] = None,
) -> Optional[tuple[list[tuple[int, int]], dict[str, Any]]]:
    """Phase 5 cost search for the cheapest legal two-stop plan from the published basis."""
    lap = int(basis["lap"])
    total = int(basis["total_laps"])
    min_stint = int(basis.get("min_stint_laps") or 3)
    compounds = _compound_codes(basis)
    if fixed_code is not None:
        compounds = [int(fixed_code)]
    if not compounds:
        return None
    last_stop = total - min_stint
    if last_stop <= lap:
        return None
    stop_laps = range(lap + 1, last_stop + 1)
    best: Optional[tuple[float, list[tuple[int, int]], dict[str, Any]]] = None
    for p1, p2 in itertools.combinations(stop_laps, 2):
        if p2 - p1 < min_stint or (total - p2) < min_stint:
            continue
        if fixed_lap is not None and int(fixed_lap) not in (p1, p2):
            continue
        for c1 in compounds:
            for c2 in compounds:
                stops = [(p1, c1), (p2, c2)]
                cost = cost_explicit_stops(basis, stops)
                if cost is None:
                    continue
                ms = float(cost["total_ms"])
                if best is None or ms < best[0]:
                    best = (ms, stops, cost)
    if best is None:
        return None
    return best[1], best[2]


def _evaluation_shell(ctx: RaceContext, *, requested_lap: Optional[int]) -> dict[str, Any] | tuple[dict[str, Any], float, dict[str, Any], int]:
    import time

    started = time.perf_counter()
    assumptions = [
        "The operational pit call is not changed.",
        "Both plans are costed from the end of the same published lap.",
        "Fuel is omitted because it is the same over the same remaining laps.",
        "Traffic is not subtracted from the race-time difference.",
        f"A difference smaller than {NEAR_TIE_S:.1f} seconds is treated as a near-tie because no validated uncertainty is available.",
    ]
    baseline = baseline_lap(ctx)
    window = (ctx.strategy or {}).get("pit_window") if isinstance((ctx.strategy or {}).get("pit_window"), dict) else {}
    first = _int(window.get("first_lap"))
    last = _int(window.get("last_lap"))
    result: dict[str, Any] = {
        "status": "insufficient_data",
        "requested_lap": requested_lap,
        "baseline_lap": baseline,
        "live_lap": ctx.live_lap,
        "delta_laps": None if baseline is None or requested_lap is None else requested_lap - baseline,
        "delta_s": None,
        "preferred": None,
        "inside_window": None,
        "baseline": None,
        "candidate": None,
        "reasons": [],
        "uncertainty": {"available": False, "reason": "no validated uncertainty estimate"},
        "assumptions": assumptions,
        "warnings": [],
        "missing": [],
        "advisory": [],
        "model_versions": {},
    }
    if first is not None and requested_lap is not None:
        if last is not None:
            result["inside_window"] = first <= int(requested_lap) <= last
        else:
            result["inside_window"] = int(requested_lap) == first
    if requested_lap is not None and ctx.live_lap is not None and int(requested_lap) < ctx.live_lap:
        result["status"] = "unsupported"
        result["missing"].append("the requested lap is already over")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    total = _int((ctx.strategy or {}).get("total_laps")) or ctx.total_laps
    if requested_lap is not None and total is not None and int(requested_lap) >= total:
        result["status"] = "unsupported"
        result["missing"].append("the requested lap is not before the finish")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    if baseline is None:
        result["missing"].append("baseline stop lap")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    basis = _basis(ctx)
    if basis is None:
        result["missing"].append("published cost basis")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    basis_total = _int(basis.get("total_laps"))
    live_total = ctx.total_laps
    if basis_total and live_total and basis_total != live_total:
        result["status"] = "unsupported"
        result["missing"].append(f"race distance changed from {basis_total} to {live_total}")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    if str(basis.get("pit_loss_source") or "") == "fixed_default":
        result["warnings"].append("pit loss is the fixed default, not a measured circuit value")
    if ctx.safety_car in ("sc", "vsc"):
        result["warnings"].append("safety-car pit loss is not in this comparison")
    if ctx.weather_code in (3, 4, 5):
        result["status"] = "unsupported"
        result["missing"].append("wet-weather tyre model")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    return result, started, basis, baseline


def evaluate_two_stop(
    ctx: RaceContext,
    *,
    first_lap: Optional[int] = None,
    compound: Optional[str] = None,
) -> dict[str, Any]:
    """Best legal two-stop plan vs the published one-stop plan (Phase 5 explicit costs)."""
    import time

    packed = _evaluation_shell(ctx, requested_lap=first_lap)
    if isinstance(packed, dict):
        return packed
    result, started, basis, baseline = packed
    base_code = _compound_code(basis, None)
    cand_code = _compound_code(basis, compound) if compound else None
    if base_code is None:
        result["missing"].append("replacement compound")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    base_stops = [(int(baseline), int(base_code))]
    search = _search_best_two_stops(
        basis,
        fixed_lap=first_lap,
        fixed_code=cand_code if compound else None,
    )
    if search is None:
        result["status"] = "infeasible"
        result["missing"].append("a legal two-stop plan from the stint model")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    cand_stops, cand_cost = search
    try:
        base_cost = cost_explicit_stops(basis, base_stops)
    except Exception as exc:
        result["status"] = "error"
        result["warnings"].append(type(exc).__name__)
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    if base_cost is None or cand_cost is None:
        result["status"] = "infeasible"
        result["missing"].append("a cost for one of the plans")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    delta_s = round((float(cand_cost["total_ms"]) - float(base_cost["total_ms"])) / 1000.0, 3)
    result.update(
        status="evaluated",
        delta_s=delta_s,
        two_stop=True,
        spoken_phrases=["Two-stop"],
        baseline={
            "pit_laps": [stop[0] for stop in base_stops],
            "compounds": [stop[1] for stop in base_stops],
            "predicted_remaining_time_s": round(base_cost["total_ms"] / 1000.0, 3),
        },
        candidate={
            "pit_laps": [stop[0] for stop in cand_stops],
            "compounds": [stop[1] for stop in cand_stops],
            "predicted_remaining_time_s": round(cand_cost["total_ms"] / 1000.0, 3),
        },
        model_versions={"stint": basis.get("model_version"), "sim": "phase5_sim_v4"},
    )
    result["factors"] = _factors(base_cost, cand_cost)
    result["reasons"] = [item["name"] for item in result["factors"]] or ["a small pace difference"]
    if ctx.safety_car in ("sc", "vsc"):
        result["status"] = "conditional"
        result["preferred"] = None
    elif abs(delta_s) < NEAR_TIE_S:
        result["preferred"] = "tie"
    elif delta_s < 0:
        result["preferred"] = "candidate"
    else:
        result["preferred"] = "baseline"
    result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
    return result


def evaluate_proposal(
    ctx: RaceContext,
    lap: Optional[int],
    *,
    compound: Optional[str] = None,
    two_stop: bool = False,
) -> dict[str, Any]:
    """Compare one requested stop with the published plan.

    ``delta_s`` is candidate remaining cost minus baseline remaining cost.
    Negative means the request is predicted faster. Fuel is not included.
    """
    if two_stop:
        fixed = int(lap) if lap is not None else None
        return evaluate_two_stop(ctx, first_lap=fixed, compound=compound)
    if lap is None:
        return {
            "status": "insufficient_data",
            "missing": ["lap number"],
        }
    import time

    started = time.perf_counter()
    assumptions = [
        "The operational pit call is not changed.",
        "Both plans are costed from the end of the same published lap.",
        "Fuel is omitted because it is the same over the same remaining laps.",
        "Traffic is not subtracted from the race-time difference.",
        f"A difference smaller than {NEAR_TIE_S:.1f} seconds is treated as a near-tie because no validated uncertainty is available.",
    ]
    baseline = baseline_lap(ctx)
    window = (ctx.strategy or {}).get("pit_window") if isinstance((ctx.strategy or {}).get("pit_window"), dict) else {}
    first = _int(window.get("first_lap"))
    last = _int(window.get("last_lap"))
    result: dict[str, Any] = {
        "status": "insufficient_data",
        "requested_lap": lap,
        "baseline_lap": baseline,
        "live_lap": ctx.live_lap,
        "delta_laps": None if baseline is None else lap - baseline,
        "delta_s": None,
        "preferred": None,
        "inside_window": None,
        "baseline": None,
        "candidate": None,
        "reasons": [],
        "uncertainty": {"available": False, "reason": "no validated uncertainty estimate"},
        "assumptions": assumptions,
        "warnings": [],
        "missing": [],
        "advisory": [],
        "model_versions": {},
    }
    if first is not None and last is not None:
        result["inside_window"] = first <= lap <= last
    elif first is not None:
        result["inside_window"] = lap == first
    if ctx.live_lap is not None and lap < ctx.live_lap:
        result["status"] = "unsupported"
        result["missing"].append("the requested lap is already over")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    total = _int((ctx.strategy or {}).get("total_laps")) or ctx.total_laps
    if total is not None and lap >= total:
        result["status"] = "unsupported"
        result["missing"].append("the requested lap is not before the finish")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    if baseline is None:
        result["missing"].append("baseline stop lap")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    basis = _basis(ctx)
    if basis is None:
        result["missing"].append("published cost basis")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    basis_total = _int(basis.get("total_laps"))
    live_total = ctx.total_laps
    if basis_total and live_total and basis_total != live_total:
        result["status"] = "unsupported"
        result["missing"].append(f"race distance changed from {basis_total} to {live_total}")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    if str(basis.get("pit_loss_source") or "") == "fixed_default":
        result["warnings"].append("pit loss is the fixed default, not a measured circuit value")
    if ctx.safety_car in ("sc", "vsc"):
        result["warnings"].append("safety-car pit loss is not in this comparison")
    if ctx.weather_code in (3, 4, 5):
        result["status"] = "unsupported"
        result["missing"].append("wet-weather tyre model")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    base_code = _compound_code(basis, None)
    cand_code = _compound_code(basis, compound) if compound else base_code
    if base_code is None or cand_code is None:
        result["missing"].append("replacement compound")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    current_code = _int(basis.get("current_compound"))
    explicit_same = (
        compound is not None
        and cand_code is not None
        and (cand_code == base_code or (current_code is not None and cand_code == current_code))
    )
    if (
        not two_stop
        and lap == baseline
        and cand_code == base_code
        and (
            compound is None
            or str(compound).strip().lower() in ("", "same", "current")
            or explicit_same
        )
    ):
        result.update(
            status="evaluated",
            preferred="tie",
            delta_s=0.0,
            delta_laps=0,
            baseline={
                "pit_laps": [baseline],
                "compounds": [base_code],
                "predicted_remaining_time_s": None,
            },
            candidate={
                "pit_laps": [lap],
                "compounds": [cand_code],
                "predicted_remaining_time_s": None,
            },
            reasons=["identical to the published one-stop plan"],
        )
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    base_stops = _stops_for(ctx, basis, baseline, base_code, False)
    cand_stops = _stops_for(ctx, basis, lap, cand_code, two_stop)
    if not base_stops or not cand_stops:
        result["status"] = "infeasible"
        result["missing"].append("a legal stint length for that stop")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    try:
        base_cost = cost_explicit_stops(basis, base_stops)
        cand_cost = cost_explicit_stops(basis, cand_stops)
    except Exception as exc:
        result["status"] = "error"
        result["warnings"].append(type(exc).__name__)
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    if base_cost is None or cand_cost is None:
        result["status"] = "infeasible"
        result["missing"].append("a cost for one of the plans")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result
    delta_s = round((cand_cost["total_ms"] - base_cost["total_ms"]) / 1000.0, 3)
    result["delta_s"] = delta_s
    result["baseline"] = {
        "pit_laps": [stop[0] for stop in base_stops],
        "compounds": [stop[1] for stop in base_stops],
        "predicted_remaining_time_s": round(base_cost["total_ms"] / 1000.0, 3),
    }
    result["candidate"] = {
        "pit_laps": [stop[0] for stop in cand_stops],
        "compounds": [stop[1] for stop in cand_stops],
        "predicted_remaining_time_s": round(cand_cost["total_ms"] / 1000.0, 3),
    }
    result["model_versions"] = {"stint": basis.get("model_version"), "sim": "phase5_sim_v4"}
    result["factors"] = _factors(base_cost, cand_cost)
    result["reasons"] = [item["name"] for item in result["factors"]] or ["a small pace difference"]
    if ctx.safety_car in ("sc", "vsc"):
        result["status"] = "conditional"
        result["preferred"] = None
    elif abs(delta_s) < NEAR_TIE_S:
        result["status"] = "evaluated"
        result["preferred"] = "tie"
    elif delta_s < 0:
        result["status"] = "evaluated"
        result["preferred"] = "candidate"
    else:
        result["status"] = "evaluated"
        result["preferred"] = "baseline"
    if isinstance(ctx.shadow_rejoin, dict) and ctx.shadow_rejoin.get("traffic_risk"):
        result["advisory"].append("shadow traffic risk is " + str(ctx.shadow_rejoin.get("traffic_risk")))
    result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
    return result


def _format_two_stop_text(
    facts: dict[str, Any],
    *,
    explain: bool,
    factor_name: str,
    ctx: Optional[RaceContext] = None,
    counter_proposal: bool = False,
) -> str:
    delta = float(facts["delta_s"])
    cand = facts.get("candidate") if isinstance(facts.get("candidate"), dict) else {}
    laps = [int(lap) for lap in (cand.get("pit_laps") or []) if lap is not None]
    codes = cand.get("compounds") or []
    from telemetry.driver_tyre_speech import driver_compound_name

    names = [
        driver_compound_name(int(c), style="speech") if c is not None else None for c in codes if c is not None
    ]
    laps_bit = " and ".join(str(l) for l in laps) if laps else "the proposed stops"
    compound_bit = ""
    spoken_names = [str(n) for n in names if n]
    if spoken_names:
        compound_bit = (
            f" on {spoken_names[0]}"
            if len(spoken_names) == 1
            else f" on {spoken_names[0]} then {spoken_names[1]}"
        )
    if abs(delta) < NEAR_TIE_S:
        delta_bit = "about the same as the current plan"
    elif delta > 0:
        delta_bit = f"about {delta:.1f} seconds slower than the current plan"
    else:
        delta_bit = f"about {abs(delta):.1f} seconds faster than the current plan"
    text = f"Two-stop, laps {laps_bit}{compound_bit}, {delta_bit}."
    if explain and factor_name:
        text = f"That comes from the {factor_name}. " + text
    if counter_proposal and delta > 0 and ctx is not None:
        from telemetry.engineer_v2.strategy_reasoning import counter_proposal_suffix

        extra = counter_proposal_suffix(facts, ctx)
        if extra:
            text = f"{text} {extra}"
    return text


def speak_two_stop(
    ctx: RaceContext,
    *,
    first_lap: Optional[int] = None,
    compound: Optional[str] = None,
    explain: bool = False,
    recommend: bool = False,
) -> tuple[str, dict[str, Any]]:
    facts = evaluate_two_stop(ctx, first_lap=first_lap, compound=compound)
    if facts["status"] != "evaluated" and facts["status"] != "conditional":
        reason = facts["missing"][0] if facts["missing"] else "the published plan"
        target = f"lap {first_lap}" if first_lap is not None else "a two-stop plan"
        return (
            f"I can't put a race time on {target}. Missing: {reason}. The current plan is unchanged.",
            facts,
        )
    factor = (facts.get("factors") or [{}])[0]
    factor_name = factor.get("name") or "the stint model"
    from telemetry.engineer_v2.strategy_reasoning import attach_recovery_fields

    attach_recovery_fields(facts, ctx)
    text = _format_two_stop_text(
        facts,
        explain=explain,
        factor_name=factor_name,
        ctx=ctx,
        counter_proposal=True,
    )
    if recommend and facts.get("preferred") == "candidate":
        text += " It's worth considering, but it has not been selected."
    return (text, facts)


def speak_proposal(
    ctx: RaceContext,
    lap: Optional[int] = None,
    *,
    compound: Optional[str] = None,
    two_stop: bool = False,
    explain: bool = False,
    recommend: bool = False,
) -> tuple[str, dict[str, Any]]:
    if two_stop:
        return speak_two_stop(
            ctx,
            first_lap=lap,
            compound=compound,
            explain=explain,
            recommend=recommend,
        )
    if lap is None:
        return ("Tell me the lap number to compare. The current plan stays as it is.", {"status": "insufficient_data"})
    facts = evaluate_proposal(ctx, lap, compound=compound, two_stop=False)
    if facts["status"] == "unsupported" and "already over" in " ".join(facts["missing"]):
        return (f"Lap {lap} is already behind us. We are on lap {ctx.live_lap}.", facts)
    if facts["status"] != "evaluated" and facts["status"] != "conditional":
        reason = facts["missing"][0] if facts["missing"] else "the published plan"
        return (
            f"I can't put a race time on lap {lap}. Missing: {reason}. The current plan is unchanged.",
            facts,
        )
    delta = float(facts["delta_s"])
    base = facts["baseline_lap"]
    factor = (facts.get("factors") or [{}])[0]
    factor_name = factor.get("name") or "the stint model"
    factor_delta = factor.get("delta_s")
    factor_bit = ""
    if isinstance(factor_delta, (int, float)) and abs(factor_delta) >= NEAR_TIE_S:
        factor_bit = f" The {factor_name} accounts for about {abs(factor_delta):.1f} seconds of that."
    if facts["status"] == "conditional":
        text = (
            f"On a green-flag stop cost, lap {lap} is {abs(delta):.1f} seconds "
            f"{'slower' if delta > 0 else 'faster'} than lap {base}.{factor_bit} "
            "The safety car is out, and I don't have a safety-car stop cost, so I won't call that faster."
        )
        return (text, facts)
    if facts["preferred"] == "tie" or abs(delta) < NEAR_TIE_S:
        text = f"Lap {lap} is a near-tie with the stop on lap {base}. I'd keep the current plan."
    elif delta > 0:
        text = (
            f"Lap {lap} looks slower by about {delta:.1f} seconds than the stop on lap {base}.{factor_bit} "
            "I'd stick with the current plan."
        )
    else:
        text = (
            f"Lap {lap} looks faster by about {abs(delta):.1f} seconds than the stop on lap {base}.{factor_bit} "
            f"The current plan is still lap {base}."
        )
    if facts["advisory"]:
        text += " The traffic note is separate and is not in that time."
    if explain and factor_name:
        text = f"That comes from the {factor_name}. " + text
    if recommend and facts["preferred"] == "candidate":
        text += " It's worth considering, but it has not been selected."
    return (text, facts)


def speak_plan(plan: Any, strategy: Optional[dict] = None, *, live_lap: Optional[int] = None) -> str:
    return speak_plan_line(plan, strategy, live_lap=live_lap)


def _factors(base: dict[str, Any], cand: dict[str, Any]) -> list[dict[str, Any]]:
    """Component differences large enough to mention. Each value is candidate minus baseline, in seconds."""
    rows = [
        ("current stint", "current_stint_ms"),
        ("fresh tyre stint", "new_stint_ms"),
        ("pit loss", "pit_ms"),
        ("wear cliff", "cliff_ms"),
        ("damage", "damage_ms"),
    ]
    out = []
    for name, key in rows:
        delta = round((float(cand.get(key) or 0.0) - float(base.get(key) or 0.0)) / 1000.0, 3)
        if abs(delta) >= NEAR_TIE_S:
            out.append({"name": name, "delta_s": delta})
    out.sort(key=lambda item: abs(item["delta_s"]), reverse=True)
    return out


def _int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
