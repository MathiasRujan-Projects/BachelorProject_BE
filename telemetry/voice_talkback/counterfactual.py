"""Compare a requested pit lap with the published Phase 5 plan.

Nothing here calls the decision engine or writes a new call. A race-time
advantage is included only when both plans can be costed from the published
pit-loss and tyre-life figures. Otherwise the answer says the number is not
available.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from telemetry.strategy_sim import cost_explicit_stops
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


def evaluate_proposal(ctx: RaceContext, lap: int, *, compound: Optional[str] = None, two_stop: bool = False) -> dict[str, Any]:
    """Compare one requested stop with the published plan.

    ``delta_s`` is candidate remaining cost minus baseline remaining cost.
    Negative means the request is predicted faster. Fuel is not included.
    """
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


def speak_proposal(
    ctx: RaceContext,
    lap: int,
    *,
    compound: Optional[str] = None,
    two_stop: bool = False,
    explain: bool = False,
    recommend: bool = False,
) -> tuple[str, dict[str, Any]]:
    facts = evaluate_proposal(ctx, lap, compound=compound, two_stop=two_stop)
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
    if two_stop:
        from telemetry.strategy_sim import compound_label

        cand = facts.get("candidate") if isinstance(facts.get("candidate"), dict) else {}
        laps = [int(lap) for lap in (cand.get("pit_laps") or []) if lap is not None]
        codes = cand.get("compounds") or []
        names = [compound_label(c) for c in codes if c is not None]
        laps_bit = " and ".join(str(l) for l in laps) if laps else f"lap {lap} and a second stop"
        compound_bit = ""
        spoken_names = [str(n) for n in names if n and not re.match(r"^C\d+$", str(n).strip(), re.I)]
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


def speak_plan(plan: Any, strategy: Optional[dict] = None) -> str:
    text = str(plan or "").strip()
    if not text or text == "no stop":
        return text
    if not _CODE.search(text):
        return text
    from telemetry.pit_instruction import visual_tyre_name

    name = visual_tyre_name(strategy)
    lap = _LAP.search(text)
    lap_bit = f" on lap {lap.group(1)}" if lap else ""
    if name:
        spoken = {"softs": "soft tyres", "mediums": "medium tyres", "hards": "hard tyres", "inters": "intermediates", "wets": "wets"}.get(
            str(strategy.get("recommended_tyre") or "").strip().lower(), name.lower()
        )
        return f"The plan stops{lap_bit} for {spoken}."
    return f"The plan stops{lap_bit}. This session has no soft, medium, or hard name for the next compound."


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
