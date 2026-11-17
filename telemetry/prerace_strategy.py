"""Pre-race strategy search.

The live Phase 5 simulator still chooses the operational BOX call. This module
scores zero- to four-stop plans with the same stint, pit-loss and cliff costs,
so the pre-race page and the live trace can be compared with that call.

A plan is a prediction. It is not a measured race time, and it is not promoted
into a pit instruction here.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from telemetry.lap_builder import find_backend_dir
from telemetry.strategy_model import LiveState, StrategyPrior, softness
from telemetry.strategy_sim import (
    CLIFF_PENALTY_MS_PER_LAP,
    COMPOUND_CHANGE_NOT_REQUIRED,
    COMPOUND_RULE_UNKNOWN,
    Damage,
    FUEL_EFFECT_MS_PER_KG,
    PIT_LOSS_MS,
    Plan,
    StintModel,
    _max_stint_wear_pct,
    _rule_ok,
    _select_plans_wear_cliff,
    _wear_above_cap_penalty_ms,
    compound_label,
    current_stint_cost,
    default_compounds,
    fuel_mid_ahead,
    new_stint_cost,
    new_stint_model,
    resolve_compound_rule,
    stint_lap_count,
)

MAX_SEARCH_STOPS = 4
TIE_MS = 1000.0
REVISION_MS = 1500.0
_LOCK = threading.Lock()

_STATE = tuple  # end lap, committed stops, spare-usage tuple


def snapshot_path() -> Path:
    return find_backend_dir() / "models" / "phase10" / "prerace_snapshot.json"


def trace_path() -> Path:
    return find_backend_dir() / "logs" / "phase10" / "strategy.jsonl"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _usage(compounds: Sequence[int]) -> tuple[int, ...]:
    return tuple(0 for _ in compounds)


def search_plans(
    state: LiveState,
    prior: StrategyPrior,
    *,
    total_laps: int,
    compounds: Sequence[int],
    used_compounds: set[int],
    max_stops: int = MAX_SEARCH_STOPS,
    pit_loss_ms: float = PIT_LOSS_MS,
    stint_models: Optional[dict[int, StintModel]] = None,
    set_wear: Optional[dict[int, list[float]]] = None,
    set_life: Optional[dict[int, list[Optional[int]]]] = None,
    compound_rule: str = COMPOUND_CHANGE_NOT_REQUIRED,
    min_stint_laps: int = 3,
    damage: Optional[Damage] = None,
) -> list[Plan]:
    """Best plan for each stop-count and compound order.

    Pit entry is the end of a stint. The final stint is not charged a pit loss.
    Fuel is the same additive term for every plan that covers the same laps.
    """
    start = int(state.lap_number)
    total = int(total_laps)
    if total <= start or max_stops < 0:
        return []
    codes = [int(code) for code in compounds]
    if not codes and max_stops > 0:
        return []
    index = {code: pos for pos, code in enumerate(codes)}
    models = {code: (stint_models or {}).get(code) or new_stint_model(state, prior, code) for code in codes}
    remaining = total - start
    fuel_ms = sum(FUEL_EFFECT_MS_PER_KG * fuel_mid_ahead(state, j) for j in range(1, remaining + 1))
    dmg = damage or Damage()
    damage_ms = dmg.lap_delta_ms(False) * remaining
    used = set(used_compounds)
    zero = _usage(codes)
    # laps, pit, cliff laps, path, wear, flags
    nodes: dict[tuple, tuple] = {(start, 0, zero): (0.0, 0.0, 0, [], [], [])}
    best: dict[tuple, tuple] = {}

    def offer(path: list[tuple[int, int]], laps: float, pit: float, cliff: int, wears: list, flags: list[str]) -> None:
        if not _rule_ok(used, [code for _lap, code in path], compound_rule=compound_rule):
            return
        total_ms = laps + fuel_ms + pit + damage_ms + cliff * CLIFF_PENALTY_MS_PER_LAP
        key = (len(path), tuple(code for _lap, code in path))
        previous = best.get(key)
        if previous is None or total_ms < previous[0]:
            best[key] = (total_ms, path, laps, pit, cliff, wears, flags)

    def keep(end: int, stops: int, usage: tuple[int, ...], laps: float, pit: float, cliff: int, path: list, wears: list, flags: list) -> None:
        key = (end, stops, usage)
        previous = nodes.get(key)
        score = laps + pit + cliff * CLIFF_PENALTY_MS_PER_LAP
        if previous is None or score < previous[0] + previous[1] + previous[2] * CLIFF_PENALTY_MS_PER_LAP:
            nodes[key] = (laps, pit, cliff, path, wears, flags)

    for stops in range(0, int(max_stops) + 1):
        layer = [item for item in nodes.items() if item[0][1] == stops]
        for (end, _stops, usage), (laps, pit, cliff, path, wears, flags) in layer:
            if end >= total:
                continue
            if stops == 0:
                if end != start:
                    continue
                for nxt in range(start + 1, total + 1):
                    stint_laps, wear_end, cliff_n = current_stint_cost(state, stint_lap_count(start, nxt))
                    if nxt == total:
                        offer([], laps + stint_laps, pit, cliff + cliff_n, [wear_end], list(flags))
                    elif 1 <= max_stops:
                        keep(nxt, 1, usage, laps + stint_laps, pit + pit_loss_ms, cliff + cliff_n, [], [wear_end], list(flags))
                continue
            for code in codes:
                nth = int(usage[index[code]])
                wear_start = 0.0
                spare: list[float] = []
                if set_wear is not None:
                    spare = list(set_wear.get(code) or [])
                    if nth >= len(spare):
                        continue
                    wear_start = float(spare[nth])
                bumped = list(usage)
                bumped[index[code]] = nth + 1
                usage_next = tuple(bumped)
                lower = end + int(min_stint_laps)
                if lower > total:
                    continue
                for nxt in range(lower, total + 1):
                    length = stint_lap_count(end, nxt)
                    beyond = False
                    if set_life is not None:
                        life = list(set_life.get(code) or [])
                        if nth < len(life) and life[nth] is not None and length > int(life[nth]):
                            beyond = True
                    stint_laps, wear_end, cliff_n = new_stint_cost(models[code], length, wear_start)
                    new_path = list(path) + [(end, code)]
                    new_flags = list(flags)
                    if beyond and "beyond_game_set_life" not in new_flags:
                        new_flags.append("beyond_game_set_life")
                    new_wears = list(wears) + [wear_end]
                    if nxt == total:
                        offer(new_path, laps + stint_laps, pit, cliff + cliff_n, new_wears, new_flags)
                    elif stops < max_stops:
                        keep(
                            nxt,
                            stops + 1,
                            usage_next,
                            laps + stint_laps,
                            pit + pit_loss_ms,
                            cliff + cliff_n,
                            new_path,
                            new_wears,
                            new_flags,
                        )

    plans: list[Plan] = []
    for total_ms, path, laps, pit, cliff, wears, flags in best.values():
        cliff_ms = cliff * CLIFF_PENALTY_MS_PER_LAP
        if cliff and "wear_above_cliff" not in flags:
            flags = list(flags) + ["wear_above_cliff"]
        if dmg.front_wing_pct > 0 and "damage_not_repaired" not in flags:
            flags = list(flags) + ["damage_not_repaired"]
        cap_penalty = sum(_wear_above_cap_penalty_ms(w) for w in wears)
        if cap_penalty > 0 and "wear_above_cap" not in flags:
            flags = list(flags) + ["wear_above_cap"]
        plans.append(
            Plan(
                stops=list(path),
                total_ms=total_ms + cap_penalty,
                laps_ms=laps + fuel_ms,
                pit_ms=pit,
                damage_ms=damage_ms,
                cliff_ms=cliff_ms,
                cap_penalty_ms=cap_penalty,
                stint_wear_end=list(wears),
                flags=list(flags),
            )
        )
    plans = _select_plans_wear_cliff(plans, start)
    if plans and any("cliff_exceeded" in p.flags for p in plans):
        box_lap = start + 1
        plans.sort(
            key=lambda p: (
                _max_stint_wear_pct(p),
                0 if (p.stops and int(p.stops[0][0]) == box_lap) else 1,
                p.total_ms,
            )
        )
    else:
        plans.sort(key=lambda p: p.total_ms)
    return plans


def describe_stints(
    completed_lap: int,
    total_laps: int,
    start_compound: Optional[int],
    stops: Sequence[tuple[int, int]],
) -> list[dict[str, Any]]:
    """Lap ranges. A stop on lap P is pit entry at the end of P."""
    from telemetry.strategy_sim import stint_lap_count

    bounds = [int(completed_lap)] + [int(lap) for lap, _code in stops] + [int(total_laps)]
    compounds = [start_compound] + [int(code) for _lap, code in stops]
    stints = []
    for index, code in enumerate(compounds):
        first = bounds[index] + 1
        last = bounds[index + 1]
        stints.append(
            {
                "index": index + 1,
                "compound": code,
                "compound_name": compound_label(code),
                "start_lap": first,
                "end_lap": last,
                "laps": stint_lap_count(bounds[index], bounds[index + 1]),
                "pit_after": index < len(stops),
                "pit_lap": bounds[index + 1] if index < len(stops) else None,
            }
        )
    return stints


def _state_for(spec: dict[str, Any], prior: StrategyPrior) -> tuple[Optional[LiveState], str, list[str]]:
    warnings: list[str] = []
    try:
        compound = int(spec["start_compound"])
        total = int(spec["total_laps"])
    except (KeyError, TypeError, ValueError):
        return None, "relative", ["total laps and starting compound are required"]
    soft = softness(compound)
    temp = spec.get("track_temperature")
    try:
        temp_f = None if temp in (None, "") else float(temp)
    except (TypeError, ValueError):
        temp_f = None
    if spec.get("slope_ms") not in (None, ""):
        slope = float(spec["slope_ms"])
        slope_source = "explicit"
    else:
        slope = float(prior.slope_ms(soft, temp_f))
        slope_source = "prior" if prior.slope_model is not None else "prior_fallback"
        if slope_source == "prior_fallback":
            warnings.append("Degradation slope is the prior fallback, not a fitted model.")
    if spec.get("wear_rate_pct") not in (None, ""):
        wear = float(spec["wear_rate_pct"])
    else:
        wear = float(prior.wear_rate_pct(soft, temp_f, 0.0))
    base = spec.get("base_lap_ms")
    if base in (None, ""):
        anchor = 0.0
        basis = "relative"
        warnings.append("No measured base lap. Costs rank the plans and are not a race clock.")
    else:
        anchor = float(base)
        basis = "anchor"
    state = LiveState(
        session_uid=int(spec.get("session_uid") or 0),
        lap_number=0,
        softness=soft,
        track_temperature=temp_f,
        tyre_age_at_start=float(spec.get("tyre_age") or 0.0),
        anchor_ms=anchor,
        anchor_age=0.0,
        anchor_fuel_mid_kg=0.0,
        slope_ms_per_lap=slope,
        slope_prior_ms=slope,
        slope_observed_ms=None,
        n_slope_laps=0,
        wear_end_pct=0.0,
        wear_rate_pct=max(0.0, wear),
        wear_prior_pct=max(0.0, wear),
        n_wear_laps=int(prior.n_wear_laps),
        fuel_end_kg=None,
        fuel_rate_kg=None,
    )
    warnings.append(f"Opening-stint slope source: {slope_source}.")
    return state, basis, warnings


def _public_plan(plan: Plan, *, completed: int, total: int, start: int, best_ms: float, basis: str) -> dict[str, Any]:
    delta = plan.total_ms - best_ms
    return {
        "stops": len(plan.stops),
        "pit_laps": [int(lap) for lap, _code in plan.stops],
        "compound_codes": [int(code) for _lap, code in plan.stops],
        "compounds": [compound_label(code) for _lap, code in plan.stops],
        "sequence_codes": [int(start)] + [int(code) for _lap, code in plan.stops],
        "sequence": [compound_label(start)] + [compound_label(code) for _lap, code in plan.stops],
        "stints": describe_stints(completed, total, start, plan.stops),
        "total_ms": None if basis == "relative" else round(plan.total_ms, 1),
        "relative_ms": round(delta, 1),
        "pit_ms": round(plan.pit_ms, 1),
        "cliff_ms": round(plan.cliff_ms, 1),
        "laps_ms": None if basis == "relative" else round(plan.laps_ms, 1),
        "flags": list(plan.flags),
        "feasible": True,
        "time_basis": basis,
    }


def build_prerace(spec: dict[str, Any], prior: Optional[StrategyPrior] = None) -> dict[str, Any]:
    """Score a pre-race plan. Missing critical inputs stay unavailable."""
    warnings: list[str] = []
    try:
        total = int(spec.get("total_laps"))
        start = int(spec.get("start_compound"))
    except (TypeError, ValueError):
        return {
            "status": "unavailable",
            "reason": "Race distance or starting compound is missing.",
            "operational_promoted": False,
            "generated_utc": _now(),
        }
    if total < 2 or start <= 0:
        return {
            "status": "unavailable",
            "reason": "Race distance or starting compound is not usable.",
            "operational_promoted": False,
            "generated_utc": _now(),
        }
    model = prior or StrategyPrior(None, 0.0, None, 0.0, None, [], [], 0, 0)
    if prior is None and spec.get("slope_ms") in (None, ""):
        return {
            "status": "unavailable",
            "reason": "No degradation model is loaded, so a strategy was not invented.",
            "operational_promoted": False,
            "generated_utc": _now(),
        }
    state, basis, state_warnings = _state_for(spec, model)
    warnings.extend(state_warnings)
    if state is None:
        return {"status": "unavailable", "reason": "The pre-race state could not be built.", "operational_promoted": False}
    compounds = [int(code) for code in (spec.get("compounds") or default_compounds(start))]
    allocation = spec.get("set_wear")
    set_wear = None
    if isinstance(allocation, dict):
        set_wear = {int(code): [float(value) for value in wears] for code, wears in allocation.items()}
    else:
        warnings.append("Tyre allocation is unknown. New stints assume a fresh set is available.")
    rule = resolve_compound_rule(
        total_laps=total,
        session_type=spec.get("session_type"),
        track_id=spec.get("track_id"),
        weather=spec.get("weather"),
        current_compound=start,
        override=spec.get("compound_rule"),
    )
    if spec.get("session_type") in (None, "") and spec.get("compound_rule") in (None, ""):
        rule = {"status": COMPOUND_RULE_UNKNOWN, "source": "session_type_missing", "min_stint_laps": 3, "min_stint_role": "planner_heuristic"}
        warnings.append("Session type is missing, so a mandatory two-compound stop was not assumed.")
    pit_loss = float(spec.get("pit_loss_ms") if spec.get("pit_loss_ms") not in (None, "") else PIT_LOSS_MS)
    if spec.get("pit_loss_ms") in (None, ""):
        warnings.append("Pit loss is the fixed default, not a circuit measurement.")
    started = time.perf_counter()
    used: set[int] = {start}
    extra = spec.get("used_compounds")
    if isinstance(extra, (list, set, tuple)):
        for code in extra:
            try:
                used.add(int(code))
            except (TypeError, ValueError):
                continue
    plans = search_plans(
        state,
        model,
        total_laps=total,
        compounds=compounds,
        used_compounds=used,
        max_stops=int(spec.get("max_stops") or MAX_SEARCH_STOPS),
        pit_loss_ms=pit_loss,
        set_wear=set_wear,
        set_life=spec.get("set_life") if isinstance(spec.get("set_life"), dict) else None,
        compound_rule=str(rule["status"]),
        min_stint_laps=int(spec.get("min_stint_laps") or rule["min_stint_laps"]),
    )
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    counted = {str(count): "infeasible" for count in range(0, int(spec.get("max_stops") or MAX_SEARCH_STOPS) + 1)}
    for plan in plans:
        counted[str(len(plan.stops))] = "scored"
    min_fit = int(spec.get("min_stint_laps") or rule["min_stint_laps"])
    reasons = {}
    for count_s, state_name in counted.items():
        count = int(count_s)
        if state_name == "scored":
            reasons[count_s] = None
        elif (count + 1) * min_fit > total:
            reasons[count_s] = (
                f"{count} stops need {count + 1} stints of at least {min_fit} laps, "
                f"which does not fit {total} laps."
            )
        else:
            reasons[count_s] = "No legal compound sequence fit the available tyre sets."
    if not plans:
        return {
            "status": "unavailable",
            "reason": "No feasible plan under the tyre rule and the available sets.",
            "stop_counts": counted,
            "stop_count_reasons": reasons,
            "warnings": warnings,
            "operational_promoted": False,
            "generated_utc": _now(),
            "search_ms": round(elapsed_ms, 1),
        }
    best = plans[0]
    public = [
        _public_plan(plan, completed=0, total=total, start=start, best_ms=best.total_ms, basis=basis)
        for plan in plans
    ]
    by_stops: dict[int, dict[str, Any]] = {}
    for row in public:
        by_stops.setdefault(int(row["stops"]), row)
    alternatives = [row for count, row in sorted(by_stops.items()) if count != len(best.stops)]
    margin = None if len(plans) < 2 else plans[1].total_ms - best.total_ms
    tied = margin is not None and margin <= TIE_MS
    reason = (
        f"{len(best.stops)} stops is the lowest predicted cost"
        if not tied
        else "The leading plans are within one second. That is not a decisive advantage."
    )
    provisional = basis == "relative" or set_wear is None or any("fallback" in item for item in warnings)
    models = {
        str(code): {
            "fresh_ms": (new_stint_model(state, model, code).fresh_ms),
            "slope_ms": (new_stint_model(state, model, code).slope_ms),
            "wear_rate_pct": (new_stint_model(state, model, code).wear_rate_pct),
        }
        for code in compounds
    }
    return {
        "status": "provisional" if provisional else "ready",
        "reason": reason,
        "generated_utc": _now(),
        "version": "phase10_prerace_v1",
        "time_basis": basis,
        "operational_promoted": False,
        "operational_note": (
            "Phase 5 remains the live BOX authority. This search is not allowed to issue a pit call."
        ),
        "session": {
            "session_uid": spec.get("session_uid"),
            "track_id": spec.get("track_id"),
            "track_name": spec.get("track_name"),
            "session_type": spec.get("session_type"),
            "total_laps": total,
            "weather": spec.get("weather"),
            "track_temperature": spec.get("track_temperature"),
            "start_compound": start,
            "start_compound_name": compound_label(start),
            "start_position": spec.get("start_position"),
            "tyre_allocation": "known" if set_wear is not None else "unknown",
            "allocation_source": spec.get("allocation_source") or ("specified" if set_wear is not None else "unlimited_assumption"),
        },
        "recommended": public[0],
        "alternatives": alternatives,
        "plans": public[:8],
        "stop_counts": counted,
        "stop_count_reasons": reasons,
        "margin_to_next_ms": None if margin is None else round(margin, 1),
        "tied": tied,
        "warnings": warnings,
        "assumptions": {
            "compound_rule": rule["status"],
            "compound_rule_source": rule["source"],
            "min_stint_laps": int(spec.get("min_stint_laps") or rule["min_stint_laps"]),
            "pit_loss_ms": pit_loss,
            "pit_loss_source": spec.get("pit_loss_source") or ("fixed_default" if spec.get("pit_loss_ms") in (None, "") else "supplied"),
            "max_stops_searched": int(spec.get("max_stops") or MAX_SEARCH_STOPS),
            "initial_strategies_recorded": False,
        },
        "historical": {
            "initial_strategies": "unavailable",
            "note": "Stored races do not include the strategy that was chosen before the start. They are evidence for degradation, not a plan to copy.",
            "sessions": len(model.train_session_uids),
            "stints": int(model.n_stints),
            "wear_laps": int(model.n_wear_laps),
            "tracks": list(model.train_tracks),
            "model_version": model.model_version,
            "selected_track_in_prior": spec.get("track_name") in set(model.train_tracks) if spec.get("track_name") else None,
            "initial_strategy_was_stored": False,
        },
        "game_telemetry": {
            "full_strategy": "unavailable",
            "reason": "The F1 26 session packet exposes a pit window and rejoin estimate, not the full suggested stop list.",
            "pit_window_ideal_lap": spec.get("pit_window_ideal_lap"),
            "pit_window_latest_lap": spec.get("pit_window_latest_lap"),
        },
        "search_ms": round(elapsed_ms, 1),
        "cost_basis": {
            "lap": 0,
            "total_laps": total,
            "anchor_ms": state.anchor_ms,
            "anchor_age": state.anchor_age,
            "tyre_age_at_start": state.tyre_age_at_start,
            "slope_ms_per_lap": state.slope_ms_per_lap,
            "wear_end_pct": state.wear_end_pct,
            "wear_rate_pct": state.wear_rate_pct,
            "pit_loss_ms": pit_loss,
            "min_stint_laps": int(spec.get("min_stint_laps") or rule["min_stint_laps"]),
            "current_compound": start,
            "models": models,
            "fuel_ms_omitted": True,
            "spare_sets": None if set_wear is None else {str(code): wears for code, wears in set_wear.items()},
            "compound_rule": str(rule["status"]),
        },
    }


def _read_snapshot(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _known_text_uid(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    text = str(value).strip()
    if text in ("0", "None", "none"):
        return None
    return text


def _known_positive(value: Any) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if number < 1:
        return None
    return number


def store_provisional_plan(document: dict[str, Any], *, path: Optional[Path] = None) -> dict[str, Any]:
    """Keep an explicitly built pre-race plan.

    A snapshot that already belongs to a known session_uid is left in place.
    The new plan is stored beside it and is not labelled as that session.
    """
    target = path or snapshot_path()
    with _LOCK:
        payload = _read_snapshot(target)
        current = payload.get("current") if isinstance(payload.get("current"), dict) else {}
        session = current.get("session") if isinstance(current.get("session"), dict) else {}
        if _known_text_uid(session.get("session_uid")):
            payload["provisional_plan"] = document
            payload["provisional_plan_note"] = (
                "Kept beside the stored session plan. That plan was not overwritten."
            )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            return {"ok": True, "stored": "provisional_plan", "overwrote_current": False}
    saved = save_snapshot(document, path=target)
    return {"ok": True, "stored": "current", "overwrote_current": True, "snapshot": saved}


def save_snapshot(document: dict[str, Any], *, path: Optional[Path] = None) -> dict[str, Any]:
    """Keep the first plan for a session. Later calculations do not replace it."""
    target = path or snapshot_path()
    with _LOCK:
        current = _read_snapshot(target)
        uid = str((document.get("session") or {}).get("session_uid") or "")
        same = str((current.get("original") or {}).get("session", {}).get("session_uid") or "") == uid and uid not in ("", "None")
        original = current.get("original") if same else document
        evolution = list(current.get("evolution") or []) if same else []
        if not any(item.get("kind") == "initial_plan" for item in evolution):
            evolution.append({"kind": "initial_plan", "utc": document.get("generated_utc") or _now(), "stops": (document.get("recommended") or {}).get("stops")})
        payload = {
            "original": original,
            "current": document,
            "game_plans": list(current.get("game_plans") or []) if same else [],
            "evolution": evolution[-40:],
        }
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return payload


def _snapshot_from_bytes(raw: bytes) -> Optional[dict[str, Any]]:
    """Parse one read of the snapshot file.

    ``None`` means the bytes are not valid UTF-8 JSON. A JSON value that is
    not an object is an empty snapshot, same as ``_read_snapshot``.
    """
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else {}


def load_snapshot(*, path: Optional[Path] = None) -> dict[str, Any]:
    """Read the pre-race snapshot.

    A missing file, a non-object, and unreadable text (including a torn
    replace) return {}. A stable valid file returns the same object as before.
    """
    target = path or snapshot_path()
    with _LOCK:
        try:
            first = target.read_bytes()
        except OSError:
            return {}
        parsed = _snapshot_from_bytes(first)
        if parsed is None:
            return {}
        try:
            second = target.read_bytes()
        except OSError:
            return {}
        if second != first:
            return {}
        return parsed


def validate_game_plan(plan: dict[str, Any], document: dict[str, Any]) -> dict[str, Any]:
    """Check a manually entered game strategy. It is never labelled as telemetry."""
    session = (document or {}).get("session") or {}
    try:
        total = int(session.get("total_laps"))
        start = int(session.get("start_compound"))
    except (TypeError, ValueError):
        return {"ok": False, "errors": ["A calculated race is required before a game plan can be checked."]}
    try:
        pits = [int(lap) for lap in plan.get("pit_laps") or []]
    except (TypeError, ValueError):
        return {"ok": False, "errors": ["Pit laps must be whole lap numbers."]}
    compounds = plan.get("compounds") or []
    errors = []
    if pits != sorted(pits) or len(pits) != len(set(pits)):
        errors.append("Pit laps must be strictly increasing.")
    if any(lap <= 0 or lap >= total for lap in pits):
        errors.append("A pit lap has to be during the race, not on the final lap.")
    if len(compounds) != len(pits):
        errors.append("Each pit stop needs the compound fitted at that stop.")
    basis = document.get("cost_basis") if isinstance(document.get("cost_basis"), dict) else None
    coded: list[tuple[int, int]] = []
    if basis and not errors:
        labels = {str(compound_label(int(code)) or "").upper(): int(code) for code in (basis.get("models") or {})}
        labels.update({str(code): int(code) for code in basis.get("models") or {}})
        for lap, name in zip(pits, compounds):
            key = str(name).strip().upper()
            code = labels.get(key)
            if code is None:
                errors.append(f"{name} is not in the modelled compounds.")
                break
            coded.append((int(lap), int(code)))
    result: dict[str, Any] = {
        "ok": not errors,
        "errors": errors,
        "source": "manual",
        "name": str(plan.get("name") or "Game strategy"),
        "notes": str(plan.get("notes") or ""),
        "pit_laps": pits,
        "compounds": [str(item) for item in compounds],
        "label": "Entered by hand. Not read from F1 26.",
    }
    if errors or basis is None or not coded:
        if basis is None and not errors:
            result["cost"] = None
            result["cost_note"] = "The plan shape is valid. It was not costed because the snapshot has no cost basis."
        return result
    from telemetry.strategy_sim import cost_explicit_stops

    cost = cost_explicit_stops(basis, coded)
    if cost is None:
        result["ok"] = False
        result["errors"] = ["The stop spacing is shorter than the planner allows, or a compound model is missing."]
        return result
    recommended = document.get("recommended") or {}
    ours = recommended.get("relative_ms")
    result["cost_ms"] = round(float(cost["total_ms"]), 1)
    result["stints"] = describe_stints(0, total, start, coded)
    if isinstance(ours, (int, float)) and document.get("time_basis") != "relative":
        result["delta_ms"] = round(float(cost["total_ms"]) - float((document.get("plans") or [{}])[0].get("total_ms") or cost["total_ms"]), 1)
    else:
        result["delta_note"] = "Compared on stint, pit and cliff cost. Fuel is omitted because it is the same for every full-race plan."
        best_cost = None
        if document.get("plans"):
            # relative plans do not store total_ms. Recompute is not available here.
            best_cost = None
        result["recommended_stops"] = recommended.get("stops")
        result["best_cost_reference"] = best_cost
    return result


def add_game_plan(plan: dict[str, Any], *, path: Optional[Path] = None) -> dict[str, Any]:
    target = path or snapshot_path()
    with _LOCK:
        payload = _read_snapshot(target)
        current = payload.get("current") if isinstance(payload.get("current"), dict) else {}
        checked = validate_game_plan(plan, current)
        if not checked.get("ok"):
            return checked
        rows = [row for row in payload.get("game_plans") or [] if isinstance(row, dict)]
        rows.append(checked)
        payload["game_plans"] = rows[-8:]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return checked


def handoff(
    document: dict[str, Any],
    live: Optional[dict[str, Any]],
    *,
    lifecycle: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Reject a stored plan when the race that actually started disagrees with it.

    A missing UDP identity (no session_uid, lap count 0, track id -1) is not a
    different session. Agreement on those empty fields is not a live match.
    A provisional circuit match is labelled and is not bound to a session_uid.
    """
    if not isinstance(document, dict) or not document.get("recommended"):
        return {"status": "unavailable", "reasons": ["No pre-race plan is stored."], "operational_promoted": False}
    if not isinstance(live, dict):
        return {
            "status": document.get("status") or "ready",
            "reasons": ["Live session has not been compared yet."],
            "operational_promoted": False,
            "bound_to_session": False,
        }
    from telemetry.session_lifecycle import known_circuit

    session = document.get("session") or {}
    reasons: list[str] = []
    live_uid = _known_text_uid(live.get("session_uid"))
    plan_uid = _known_text_uid(session.get("session_uid"))
    if live_uid and plan_uid and live_uid != plan_uid:
        reasons.append("session_changed")
    live_laps = _known_positive(live.get("total_laps"))
    plan_laps = _known_positive(session.get("total_laps"))
    if live.get("total_laps") not in (None, "") and live_laps is None and plan_laps is not None:
        try:
            int(live.get("total_laps"))
        except (TypeError, ValueError):
            reasons.append("race_distance_unreadable")
    elif live_laps is not None and plan_laps is not None and live_laps != plan_laps:
        reasons.append("race_distance_changed")
    live_compound = _known_positive(live.get("start_compound"))
    plan_compound = _known_positive(session.get("start_compound"))
    if live.get("start_compound") not in (None, "") and live_compound is None and plan_compound is not None:
        try:
            int(live.get("start_compound"))
        except (TypeError, ValueError):
            reasons.append("starting_compound_unreadable")
    elif live_compound is not None and plan_compound is not None and live_compound != plan_compound:
        reasons.append("starting_compound_changed")
    live_track = known_circuit(live.get("track_id"))
    plan_track = known_circuit(session.get("track_id"))
    if live_track and plan_track and live_track[0] != plan_track[0]:
        reasons.append("circuit_mismatch")
    if reasons:
        return {
            "status": "stale",
            "reasons": reasons,
            "bound_to_session": False,
            "operational_promoted": False,
            "identity": "stale",
        }
    life = lifecycle if isinstance(lifecycle, dict) else {}
    phase = str(life.get("phase") or "")
    user = life.get("user_choice") if isinstance(life.get("user_choice"), dict) else {}
    user_track = known_circuit(user.get("track_id"))
    if not live_uid:
        if (
            phase == "pre_race_provisional"
            and user_track is not None
            and plan_track is not None
            and user_track[0] == plan_track[0]
        ):
            return {
                "status": "provisional",
                "reasons": ["provisional_track_match"],
                "identity": "provisional_track_match",
                "bound_to_session": False,
                "operational_promoted": False,
            }
        if phase == "pre_race_provisional" and user_track is not None and plan_track is not None:
            return {
                "status": "stale",
                "reasons": ["provisional_circuit_differs"],
                "identity": "mismatch",
                "bound_to_session": False,
                "operational_promoted": False,
            }
        return {
            "status": "not_identified",
            "reasons": ["live_session_not_identified"],
            "identity": "unverified",
            "bound_to_session": False,
            "operational_promoted": False,
        }
    return {
        "status": document.get("status") or "ready",
        "reasons": ["matches_live_session"],
        "identity": "session_match",
        "bound_to_session": bool(life.get("bound_to_session")),
        "operational_promoted": False,
    }


def live_spec(telemetry: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Read the current session packet. Missing fields stay missing."""
    tel = telemetry if isinstance(telemetry, dict) else {}
    session = tel.get("session") if isinstance(tel.get("session"), dict) else {}
    tyres = tel.get("tyre_data") if isinstance(tel.get("tyre_data"), dict) else {}
    race = tel.get("race_state") if isinstance(tel.get("race_state"), dict) else {}
    compound = tyres.get("tyre_compound_actual", tyres.get("tyre_compound"))
    return {
        "session_uid": tel.get("session_uid"),
        "total_laps": session.get("total_laps"),
        "session_type": session.get("session_type"),
        "track_id": session.get("track_id"),
        "track_name": session.get("track_name"),
        "weather": session.get("weather"),
        "track_temperature": session.get("track_temperature"),
        "start_compound": compound,
        "start_position": race.get("position"),
        "pit_window_ideal_lap": session.get("pit_window_ideal_lap"),
        "pit_window_latest_lap": session.get("pit_window_latest_lap"),
    }


def append_trace(record: dict[str, Any], *, path: Optional[Path] = None) -> None:
    target = path or trace_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        with target.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, default=str) + "\n")


def trace_live(
    current: Any,
    history: Sequence[Any],
    prior: StrategyPrior,
    total_laps: Optional[int],
    pit_loss_ms: Optional[float],
    brief: Optional[dict[str, Any]],
    telemetry: Optional[dict[str, Any]] = None,
    *,
    log_path: Optional[Path] = None,
    snapshot: Optional[Path] = None,
) -> Optional[dict[str, Any]]:
    """Score extra stop counts beside the operational plan. Does not change it."""
    if prior is None or total_laps is None or current is None:
        return None
    from telemetry.strategy_model import build_state

    state = build_state(current, history, prior)
    if state is None:
        return None
    code = getattr(current, "compound_at_start", None)
    compounds = default_compounds(code)
    if not compounds:
        return None
    plans = search_plans(
        state,
        prior,
        total_laps=int(total_laps),
        compounds=compounds,
        used_compounds={int(code)} if code is not None else set(),
        max_stops=MAX_SEARCH_STOPS,
        pit_loss_ms=float(pit_loss_ms or PIT_LOSS_MS),
        compound_rule=str((brief or {}).get("compound_rule") or COMPOUND_RULE_UNKNOWN),
        min_stint_laps=int((brief or {}).get("min_stint_laps") or 3),
    )
    operational = (brief or {}).get("stops") if isinstance(brief, dict) else None
    op_stops = len(operational) if isinstance(operational, list) else None
    best = plans[0] if plans else None
    by_count: dict[int, float] = {}
    for plan in plans:
        by_count.setdefault(len(plan.stops), plan.total_ms)
    record = {
        "utc": _now(),
        "session_uid": str(getattr(current, "session_uid", "") or ""),
        "track": getattr(current, "track", None),
        "total_laps": int(total_laps),
        "completed_lap": int(getattr(current, "lap_number", 0) or 0),
        "compound": code,
        "tyre_age": getattr(current, "tyre_age_at_start", None),
        "model_version": prior.model_version,
        "cost_model": "phase5_stint_plus_phase10_search",
        "pit_loss_ms": pit_loss_ms,
        "operational_stops": op_stops,
        "operational_plan": (brief or {}).get("plan") if isinstance(brief, dict) else None,
        "operational_promoted": False,
        "shadow_stops": None if best is None else len(best.stops),
        "shadow_pit_laps": None if best is None else [lap for lap, _code in best.stops],
        "candidates": [
            {"stops": count, "total_ms": round(cost, 1)} for count, cost in sorted(by_count.items())
        ],
        "coverage_stints": prior.n_stints,
        "coverage_wear_laps": prior.n_wear_laps,
    }
    if best is not None and op_stops is not None and len(best.stops) != op_stops:
        op_cost = by_count.get(op_stops)
        gap = None if op_cost is None else op_cost - best.total_ms
        record["shadow_advantage_ms"] = None if gap is None else round(gap, 1)
        record["revision"] = bool(gap is not None and gap >= REVISION_MS)
        record["revision_reason"] = (
            "shadow_cost_lower_than_operational_stop_count"
            if record["revision"]
            else "within_hysteresis_or_not_comparable"
        )
    else:
        record["revision"] = False
        record["revision_reason"] = "same_stop_count_or_not_comparable"
    append_trace(record, path=log_path)
    if record.get("revision"):
        _append_evolution(
            {
                "kind": "shadow_revision",
                "utc": record["utc"],
                "completed_lap": record["completed_lap"],
                "from_stops": op_stops,
                "to_stops": record["shadow_stops"],
                "advantage_ms": record.get("shadow_advantage_ms"),
                "promoted": False,
            },
            path=snapshot,
        )
    return record


def _append_evolution(event: dict[str, Any], *, path: Optional[Path] = None) -> None:
    target = path or snapshot_path()
    if not target.is_file():
        return
    with _LOCK:
        payload = _read_snapshot(target)
        rows = [row for row in payload.get("evolution") or [] if isinstance(row, dict)]
        rows.append(event)
        payload["evolution"] = rows[-40:]
        target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
