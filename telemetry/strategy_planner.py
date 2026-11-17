"""Offline and live strategy planning on top of the Phase 10 search.

This module does not score laps itself. Optimization goes through
``build_prerace`` / ``search_plans``. A custom plan is priced with
``cost_explicit_stops``, the same stint and pit-loss functions.

The resulting totals are a strategy cost. They are a race clock only when a
pace anchor was supplied, and even then they are a model estimate, not a
measured Grand Prix time.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from telemetry.lap_builder import find_backend_dir
from telemetry.parser import TRACK_ID_TO_NAME
from telemetry.prerace_strategy import TIE_MS, _now, build_prerace
from telemetry.strategy_model import StrategyPrior
from telemetry.strategy_sim import (
    FULL_RACE_LAPS,
    PIT_LOSS_MS,
    WET_WEATHER,
    _rule_ok,
    compound_label,
    cost_explicit_stops,
)

# C5 / C4 / C3. Shown as soft / medium / hard only with this explicit assumption.
ASSUMED_WEEKEND = {"soft": 16, "medium": 17, "hard": 18}
ASSUMED_SOURCE = "assumed_c5_c4_c3"
DRY_GREEN = "dry_green_flag"
STALE_PACKET_S = 20.0
_LOCK = threading.Lock()


def library_path() -> Path:
    return find_backend_dir() / "models" / "phase10" / "saved_strategies.json"


def preset_laps(track_id: int, label: str) -> Optional[dict[str, Any]]:
    """Lap count for a distance preset.

    100% is the table used to recognise a full race. 25% and 50% use the same
    ``round`` the project's race-distance tests treat as the standard preset
    (Mexico 18, 36 and 71). When truncation differs, both integers are reported.
    A circuit missing from the table has no preset.
    """
    full = FULL_RACE_LAPS.get(int(track_id))
    if full is None:
        return None
    fraction = {"25%": 0.25, "50%": 0.50, "100%": 1.0}.get(label)
    if fraction is None:
        return None
    if fraction == 1.0:
        return {"laps": full, "also_accepted": [full], "source": "full_race_table"}
    target = full * fraction
    chosen = int(round(target))
    other = int(target)
    accepted = sorted({chosen, other})
    return {
        "laps": chosen,
        "also_accepted": accepted,
        "source": "phase5_round",
        "note": None
        if accepted == [chosen]
        else f"The race-distance recogniser also accepts {other} laps for this preset.",
    }


def circuit_catalog(prior: Optional[StrategyPrior] = None) -> list[dict[str, Any]]:
    known = set(prior.train_tracks) if prior is not None else set()
    rows = []
    for track_id, name in TRACK_ID_TO_NAME.items():
        full = FULL_RACE_LAPS.get(int(track_id))
        presets = {}
        for label in ("25%", "50%", "100%"):
            preset = preset_laps(int(track_id), label)
            if preset:
                presets[label] = preset
        rows.append(
            {
                "track_id": int(track_id),
                "name": name,
                "full_laps": full,
                "distance_known": full is not None,
                "in_prior": name in known,
                "presets": presets,
            }
        )
    rows.sort(key=lambda row: row["name"])
    return rows


def _counts(payload: dict[str, Any], start: int) -> tuple[dict[int, int], str]:
    raw = payload.get("set_counts")
    if isinstance(raw, dict) and raw:
        counts = {}
        for key, value in raw.items():
            counts[int(key)] = max(0, int(value))
        return counts, str(payload.get("allocation_source") or "specified")
    counts = {code: 1 for code in ASSUMED_WEEKEND.values()}
    if start not in counts:
        counts[start] = 1
    return counts, ASSUMED_SOURCE


def _spares(counts: dict[int, int], start: int) -> dict[int, list[float]]:
    """Counts include the fitted starting set. Spares are what a later stint may use."""
    spares: dict[int, list[float]] = {}
    for code, count in counts.items():
        fitted = 1 if int(code) == int(start) else 0
        extra = int(count) - fitted
        if extra > 0:
            spares[int(code)] = [0.0] * extra
    return spares


def offline_spec(payload: dict[str, Any]) -> dict[str, Any]:
    """Build an optimizer spec from a manual race. Telemetry is not read."""
    try:
        track_id = int(payload.get("track_id"))
        start = int(payload.get("start_compound"))
    except (TypeError, ValueError):
        return {"error": "Choose a circuit and a starting compound."}
    if start in (7, 8):
        return {"error": "Intermediate and wet tyres are not in the dry degradation model."}
    weather = payload.get("weather", 0)
    try:
        weather_i = 0 if weather in (None, "") else int(weather)
    except (TypeError, ValueError):
        return {"error": "Weather is not a number this model can use."}
    if weather_i in WET_WEATHER:
        return {"error": "Wet and safety-car pace are not in this cost model. Dry green-flag only."}
    name = TRACK_ID_TO_NAME.get(track_id)
    if not name:
        return {"error": "That track id is not in the F1 26 circuit list."}
    distance = str(payload.get("distance") or "100%")
    note = None
    if distance == "custom":
        try:
            total = int(payload.get("total_laps"))
        except (TypeError, ValueError):
            return {"error": "Enter a custom lap count."}
        source = "custom"
    else:
        preset = preset_laps(track_id, distance)
        if preset is None:
            return {"error": f"{name} has no stored full-race distance. Enter a custom lap count."}
        total = int(preset["laps"])
        source = str(preset["source"])
        note = preset.get("note")
    if total < 2:
        return {"error": "The race needs at least two laps."}
    counts, allocation = _counts(payload, start)
    if counts.get(start, 0) < 1:
        return {"error": "The starting compound needs at least the fitted set."}
    compounds = sorted(code for code, count in counts.items() if count > 0)
    spec: dict[str, Any] = {
        "mode": "offline",
        "track_id": track_id,
        "track_name": name,
        "total_laps": total,
        "distance": distance,
        "distance_source": source,
        "distance_note": note,
        "session_type": 15,
        "start_compound": start,
        "compounds": compounds,
        "set_wear": _spares(counts, start),
        "set_counts": {str(code): count for code, count in counts.items()},
        "allocation_source": allocation,
        "weather": 0,
        "weather_scenario": DRY_GREEN,
        "pit_loss_ms": payload.get("pit_loss_ms") if payload.get("pit_loss_ms") not in (None, "") else None,
    }
    return spec


def fresh_live_spec(telemetry: Optional[dict[str, Any]], packet_age_s: Optional[float]) -> dict[str, Any]:
    """Ignore a packet that is missing, empty, or older than the freshness window."""
    from telemetry.prerace_strategy import live_spec

    if packet_age_s is None or packet_age_s > STALE_PACKET_S:
        return {"stale": True, "reason": "No current UDP session. The last packet is not being reused."}
    spec = live_spec(telemetry)
    uid = spec.get("session_uid")
    try:
        total = int(spec.get("total_laps"))
    except (TypeError, ValueError):
        total = 0
    try:
        start = int(spec.get("start_compound"))
    except (TypeError, ValueError):
        start = 0
    if uid in (None, "", 0, "0") or total < 2 or start <= 0:
        return {"stale": True, "reason": "The live session has no race distance or starting compound.", "session": spec}
    spec["stale"] = False
    spec["mode"] = "live"
    session = (telemetry or {}).get("session") if isinstance((telemetry or {}).get("session"), dict) else {}
    forecast = spec.get("weather_forecast") or session.get("weather_forecast")
    if forecast is not None:
        spec["weather_forecast"] = forecast
    if spec.get("weather") in WET_WEATHER:
        spec["weather_scenario"] = "wet"
        start = int(spec.get("start_compound") or 0)
        if start in (7, 8):  # inter / wet compounds
            spec["wet_modelled"] = True
        else:
            spec["wet_modelled"] = False
            spec["wet_note"] = "Wet race on a dry compound; crossover rule applies but full wet stint wear is provisional."
    else:
        spec["weather_scenario"] = DRY_GREEN
    return spec


def evaluate_plan(
    document: dict[str, Any],
    stops: list[tuple[int, int]],
    *,
    reference: Optional[list[tuple[int, int]]] = None,
) -> dict[str, Any]:
    """Price one plan on the document's cost basis. The basis is not modified."""
    basis = document.get("cost_basis") if isinstance(document.get("cost_basis"), dict) else None
    if basis is None:
        return {"ok": False, "errors": ["Optimize a strategy before editing one."]}
    start = int(basis.get("current_compound") or 0)
    errors = _validate_stops(basis, start, stops)
    if errors:
        return {"ok": False, "errors": errors}
    custom = cost_explicit_stops(basis, stops)
    if custom is None:
        return {"ok": False, "errors": ["The stop spacing is shorter than the planner allows."]}
    ref_stops = reference
    if ref_stops is None:
        recommended = document.get("recommended") or {}
        laps = recommended.get("pit_laps") or []
        codes = recommended.get("compound_codes") or []
        if len(laps) == len(codes):
            ref_stops = [(int(lap), int(code)) for lap, code in zip(laps, codes)]
    ref_cost = cost_explicit_stops(basis, ref_stops) if ref_stops is not None else None
    if ref_cost is None:
        return {"ok": False, "errors": ["The optimized reference could not be priced on this basis."]}
    delta = float(custom["total_ms"]) - float(ref_cost["total_ms"])
    parts = {
        "stint_ms": float(custom["laps_ms"]) - float(ref_cost["laps_ms"]),
        "pit_ms": float(custom["pit_ms"]) - float(ref_cost["pit_ms"]),
        "cliff_ms": float(custom["cliff_ms"]) - float(ref_cost["cliff_ms"]),
        "damage_ms": float(custom["damage_ms"]) - float(ref_cost["damage_ms"]),
    }
    residual = delta - sum(parts.values())
    if abs(delta) < 1:
        verdict = "same"
    elif abs(delta) <= TIE_MS:
        verdict = "effectively_tied"
    elif delta > 0:
        verdict = "slower"
    else:
        verdict = "faster"
    anchor = float(basis.get("anchor_ms") or 0)
    clock = anchor > 0 and document.get("time_basis") == "anchor"
    reference_profile = _profile(basis, start, ref_stops or [])
    custom_profile = _profile(basis, start, stops)
    return {
        "ok": True,
        "time_basis": "model_estimate" if clock else "relative",
        "clock_note": (
            "Model estimate from the supplied pace anchor. Not a measured Grand Prix time."
            if clock
            else "Predicted strategy cost difference. The model has no calibrated race clock."
        ),
        "weather_scenario": DRY_GREEN,
        "delta_ms": round(delta, 1),
        "verdict": verdict,
        "custom_ms": round(float(custom["total_ms"]), 1) if clock else None,
        "reference_ms": round(float(ref_cost["total_ms"]), 1) if clock else None,
        "components_ms": {key: round(value, 1) for key, value in parts.items()},
        "residual_ms": round(residual, 3),
        "stints": _stints(int(basis["total_laps"]), start, stops),
        "reference_profile": reference_profile,
        "custom_profile": custom_profile,
        "penalty_scale_ms": _penalty_scale(reference_profile, custom_profile),
        "profile_note": (
            "Tyre life is 100 minus the model's wear percent. "
            "The line is the degradation slope for that stint, not a full lap time and not a race clock."
        ),
        "reference_unchanged": True,
    }


def _profile(basis: dict[str, Any], start: int, stops: list[tuple[int, int]]) -> list[dict[str, Any]]:
    """Per-lap wear and slope taken from the same terms as the stint cost.

    Life is 100 minus modelled wear. The penalty is only the age term
    ``slope × age``. The pace anchor is left out so this is not drawn as a lap time.
    """
    total = int(basis["total_laps"])
    models = basis.get("models") if isinstance(basis.get("models"), dict) else {}
    bounds = [0] + [int(lap) for lap, _code in stops] + [total]
    compounds = [int(start)] + [int(code) for _lap, code in stops]
    points: list[dict[str, Any]] = []
    for index, code in enumerate(compounds):
        first = bounds[index] + 1
        last = bounds[index + 1]
        if last < first:
            continue
        if index == 0:
            slope = float(basis.get("slope_ms_per_lap") or 0)
            wear_rate = float(basis.get("wear_rate_pct") or 0)
            wear0 = float(basis.get("wear_end_pct") or 0)
            age0 = float(basis.get("tyre_age_at_start") or 0)
            anchor_age = float(basis.get("anchor_age") or 0)
            for lap in range(first, last + 1):
                step = lap - bounds[index]
                wear = wear0 + step * wear_rate
                points.append(_point(lap, code, index + 1, wear, slope * (age0 + step - anchor_age), True))
            continue
        raw = models.get(str(code)) or models.get(code) or {}
        slope = float(raw.get("slope_ms") or 0)
        wear_rate = float(raw.get("wear_rate_pct") or 0)
        for lap in range(first, last + 1):
            step = lap - first
            wear = (step + 1) * wear_rate
            points.append(_point(lap, code, index + 1, wear, slope * step, False))
    return points


def _point(lap: int, code: int, stint: int, wear: float, penalty: float, opening: bool) -> dict[str, Any]:
    life = max(0.0, min(100.0, 100.0 - wear))
    return {
        "lap": lap,
        "compound": code,
        "compound_name": compound_label(code),
        "stint": stint,
        "wear_pct": round(wear, 2),
        "life_pct": round(life, 2),
        "penalty_ms": round(penalty, 2),
        "opening_stint": opening,
    }


def _penalty_scale(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> float:
    values = [float(point["penalty_ms"]) for point in left + right]
    peak = max(values) if values else 1.0
    return round(max(1.0, peak), 2)


def _stints(total: int, start: int, stops: list[tuple[int, int]]) -> list[dict[str, Any]]:
    from telemetry.prerace_strategy import describe_stints

    return describe_stints(0, total, start, stops)


def _validate_stops(basis: dict[str, Any], start: int, stops: list[tuple[int, int]]) -> list[str]:
    total = int(basis["total_laps"])
    errors = []
    laps = [lap for lap, _code in stops]
    if laps != sorted(laps) or len(laps) != len(set(laps)):
        errors.append("Pit laps must be strictly increasing.")
    if any(lap <= 0 or lap >= total for lap in laps):
        errors.append("A pit lap has to be during the race, not on the final lap.")
    models = basis.get("models") if isinstance(basis.get("models"), dict) else {}
    for _lap, code in stops:
        if str(int(code)) not in models and int(code) not in models:
            errors.append(f"{compound_label(code) or code} is not in this cost basis.")
    spares = basis.get("spare_sets")
    if isinstance(spares, dict):
        used: dict[int, int] = {}
        for _lap, code in stops:
            used[int(code)] = used.get(int(code), 0) + 1
        for code, count in used.items():
            available = spares.get(str(code), spares.get(code, []))
            if count > len(available or []):
                errors.append(
                    f"{compound_label(code) or code} is used {count} times after the start, "
                    f"and only {len(available or [])} spare sets were supplied."
                )
    rule = str(basis.get("compound_rule") or "")
    used: set[int] = {start}
    history = basis.get("used_compounds")
    if isinstance(history, (list, set, tuple)):
        for code in history:
            try:
                used.add(int(code))
            except (TypeError, ValueError):
                continue
    if rule and not _rule_ok(used, [code for _lap, code in stops], compound_rule=rule):
        errors.append("This plan does not use two different dry compounds, and this race requires that.")
    return errors


def _provisional_compatibility(saved: dict[str, Any], provisional: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Compare a saved plan with an explicit pre-UDP circuit. Never a live match."""
    if not isinstance(provisional, dict) or provisional.get("phase") != "pre_race_provisional":
        return None
    user = provisional.get("user_choice") if isinstance(provisional.get("user_choice"), dict) else {}
    from telemetry.session_lifecycle import known_circuit

    chosen = known_circuit(user.get("track_id"))
    if chosen is None:
        return None
    config = saved.get("config") if isinstance(saved.get("config"), dict) else saved
    plan = known_circuit(config.get("track_id"))
    match = plan is not None and plan[0] == chosen[0]
    return {
        "status": "provisional_track_match" if match else "provisional_track_differs",
        "reasons": ["provisional_track_match" if match else "circuit"],
        "bound_to_session": False,
        "operational_promoted": False,
        "identity": "provisional",
        "note": "Compared with the circuit selected before UDP. This is not a live session.",
    }


def compatibility(
    saved: dict[str, Any],
    live: dict[str, Any],
    *,
    provisional: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Compare a saved offline plan with a live session. It does not adopt the plan."""
    if not isinstance(live, dict) or live.get("stale") or not live.get("total_laps"):
        compared = _provisional_compatibility(saved, provisional)
        if compared is not None:
            return compared
        return {
            "status": "no_live_session",
            "reasons": [str((live or {}).get("reason") or "No current session.")],
            "operational_promoted": False,
        }
    config = saved.get("config") if isinstance(saved.get("config"), dict) else saved
    reasons = []
    try:
        if int(live.get("track_id")) != int(config.get("track_id")):
            reasons.append("circuit")
    except (TypeError, ValueError):
        reasons.append("circuit")
    try:
        if int(live.get("total_laps")) != int(config.get("total_laps")):
            reasons.append("distance")
    except (TypeError, ValueError):
        reasons.append("distance")
    try:
        if int(live.get("start_compound")) != int(config.get("start_compound")):
            reasons.append("starting_compound")
    except (TypeError, ValueError):
        reasons.append("starting_compound")
    saved_version = ((saved.get("original") or saved.get("optimized") or {}).get("historical") or {}).get("model_version")
    if saved_version and saved.get("model_version") and saved_version != saved.get("model_version"):
        reasons.append("model_version")
    return {
        "status": "compatible" if not reasons else "different",
        "reasons": reasons or ["matches_circuit_distance_and_starting_compound"],
        "operational_promoted": False,
        "note": "Phase 5 remains the pit authority. This comparison does not change the live call.",
    }


def _read_library(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"strategies": []}
    if not isinstance(data, dict) or not isinstance(data.get("strategies"), list):
        return {"strategies": []}
    return data


def _write_library(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def list_strategies(*, path: Optional[Path] = None) -> list[dict[str, Any]]:
    library = _read_library(path or library_path())
    rows = []
    for item in library["strategies"]:
        if not isinstance(item, dict):
            continue
        recommended = (item.get("optimized") or {}).get("recommended") if isinstance(item.get("optimized"), dict) else {}
        recommended = recommended if isinstance(recommended, dict) else {}
        rows.append(
            {
                "id": item.get("id"),
                "name": item.get("name"),
                "created_utc": item.get("created_utc"),
                "track_name": (item.get("config") or {}).get("track_name"),
                "total_laps": (item.get("config") or {}).get("total_laps"),
                "stops": recommended.get("stops"),
                "pit_laps": recommended.get("pit_laps"),
                "sequence": recommended.get("sequence"),
                "model_version": item.get("model_version"),
                "versions": len(item.get("versions") or []),
            }
        )
    return rows


def get_strategy(strategy_id: str, *, path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    library = _read_library(path or library_path())
    return next((item for item in library["strategies"] if item.get("id") == strategy_id), None)


def save_strategy(record: dict[str, Any], *, path: Optional[Path] = None) -> dict[str, Any]:
    target = path or library_path()
    optimized = record.get("optimized")
    config = record.get("config")
    if not isinstance(optimized, dict) or not isinstance(config, dict):
        return {"ok": False, "error": "A saved strategy needs its configuration and the optimized result."}
    item = {
        "id": uuid.uuid4().hex,
        "name": str(record.get("name") or "Untitled strategy"),
        "created_utc": _now(),
        "config": config,
        "optimized": optimized,
        "custom": record.get("custom"),
        "versions": [{"utc": optimized.get("generated_utc") or _now(), "optimized": optimized}],
        "model_version": (optimized.get("historical") or {}).get("model_version"),
        "limitations": optimized.get("warnings") or [],
    }
    with _LOCK:
        library = _read_library(target)
        library["strategies"].append(item)
        _write_library(target, library)
    return {"ok": True, "strategy": item}


def rename_strategy(strategy_id: str, name: str, *, path: Optional[Path] = None) -> dict[str, Any]:
    target = path or library_path()
    with _LOCK:
        library = _read_library(target)
        item = next((row for row in library["strategies"] if row.get("id") == strategy_id), None)
        if item is None:
            return {"ok": False, "error": "Strategy not found."}
        item["name"] = str(name or item.get("name") or "Untitled strategy")
        _write_library(target, library)
        return {"ok": True, "strategy": item}


def delete_strategy(strategy_id: str, *, path: Optional[Path] = None) -> dict[str, Any]:
    target = path or library_path()
    with _LOCK:
        library = _read_library(target)
        kept = [row for row in library["strategies"] if row.get("id") != strategy_id]
        if len(kept) == len(library["strategies"]):
            return {"ok": False, "error": "Strategy not found."}
        library["strategies"] = kept
        _write_library(target, library)
        return {"ok": True}


def copy_strategy(strategy_id: str, *, path: Optional[Path] = None) -> dict[str, Any]:
    target = path or library_path()
    with _LOCK:
        library = _read_library(target)
        item = next((row for row in library["strategies"] if row.get("id") == strategy_id), None)
        if item is None:
            return {"ok": False, "error": "Strategy not found."}
        clone = json.loads(json.dumps(item))
        clone["id"] = uuid.uuid4().hex
        clone["name"] = f"Copy of {item.get('name') or 'strategy'}"
        clone["created_utc"] = _now()
        library["strategies"].append(clone)
        _write_library(target, library)
        return {"ok": True, "strategy": clone}


def recalculate_strategy(strategy_id: str, prior: Optional[StrategyPrior], *, path: Optional[Path] = None) -> dict[str, Any]:
    """Append a new calculation. The first optimized snapshot stays in versions[0]."""
    target = path or library_path()
    started = time.perf_counter()
    with _LOCK:
        library = _read_library(target)
        item = next((row for row in library["strategies"] if row.get("id") == strategy_id), None)
        if item is None:
            return {"ok": False, "error": "Strategy not found."}
        spec = dict(item.get("config") or {})
        document = build_prerace(spec, prior)
        versions = list(item.get("versions") or [])
        versions.append({"utc": document.get("generated_utc") or _now(), "optimized": document, "search_ms": document.get("search_ms")})
        item["versions"] = versions
        item["optimized"] = document
        item["model_version"] = (document.get("historical") or {}).get("model_version")
        _write_library(target, library)
    document["recalculate_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
    document["original_preserved"] = True
    return {"ok": True, "strategy": item, "optimized": document}
