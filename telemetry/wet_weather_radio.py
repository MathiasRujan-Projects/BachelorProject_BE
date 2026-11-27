"""Proactive wet-weather radio lines (one topic at a time via radio memory)."""
from __future__ import annotations

from typing import Any, Mapping, Optional

from telemetry.strategy_sim import DRY_CODES, INTER_COMPOUND, WET_COMPOUND, compound_label
from telemetry.wet_crossover import DEFAULT_CONFIG, _field_shares, _track_wet_now

# During an active Phase 5 wet crossover BOX, these must not win the mic.
_WET_BOX_DROP_CODES = frozenset(
    {
        "tyres_limit",
        "box",
        "position_lead",
        "defend",
        "attack",
        "push",
        "manage_tyres",
        "manage_fuel",
        "pace_hold",
        "pace_drop",
        "ahead_close",
        "behind_close",
        "behind_gain",
        "manage_watch",
        "pace_noise",
        "window",
    }
)


def _fingerprint_forecast(snapshot: Mapping[str, Any]) -> str:
    rows = snapshot.get("forecast_samples") or []
    bits: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        bits.append(
            f"{row.get('minutes_ahead')}:{row.get('weather_code')}:{row.get('rain_percentage')}:{row.get('wet')}"
        )
    return "|".join(bits)


def crossover_reminder_lap(*, armed_lap: int, live_lap: int) -> bool:
    """AiMotor-calm cadence: full line at armed_lap, once on armed_lap+1, then every 2 laps."""
    if live_lap < armed_lap:
        return False
    if live_lap == armed_lap or live_lap == armed_lap + 1:
        return True
    cursor = armed_lap + 1
    while cursor + 2 <= live_lap:
        cursor += 2
        if live_lap == cursor:
            return True
    return False


def _spoken_compound(name: Optional[str], *, rule: Optional[str] = None) -> str:
    if rule == "inters_to_slick":
        return "slicks"
    if not name:
        return "wet tyres"
    from telemetry.driver_tyre_speech import actual_from_c_label, driver_compound_name

    actual = actual_from_c_label(str(name))
    if actual is not None:
        spoken = driver_compound_name(actual, style="radio_short")
        if spoken:
            return spoken + "s" if spoken in ("soft", "medium", "hard") else spoken
    low = str(name).lower()
    if low in ("inter", "intermediate", "inters"):
        return "inters"
    if "wet" in low:
        return "wets"
    if low in ("soft", "medium", "hard", "slick", "slicks"):
        return "slicks"
    from telemetry.driver_tyre_speech import is_driver_c_token

    if is_driver_c_token(name):
        return "wet tyres"
    return low if low and not is_driver_c_token(low) else "wet tyres"


def _forecast_ready_suffix(
    *,
    track_wet: bool,
    current_compound: Optional[int],
    box_call_lap: bool = False,
) -> str:
    if track_wet:
        return ""
    if box_call_lap and current_compound == INTER_COMPOUND:
        return " Keep inters at the stop."
    if box_call_lap and current_compound == WET_COMPOUND:
        return " Keep wets at the stop."
    if current_compound == INTER_COMPOUND:
        return " Stay on the inters."
    if current_compound == WET_COMPOUND:
        return " Stay on the wets."
    return " Inters ready; we'll call it when it starts."


def wet_crossover_box_active(strategy: Optional[Mapping[str, Any]]) -> bool:
    if not isinstance(strategy, Mapping):
        return False
    return str(strategy.get("call_reason") or "") == "wet_crossover" and str(strategy.get("call") or "").upper() == "BOX"


def filter_hits_for_wet_box(hits: list[dict[str, Any]], *, strategy: Optional[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Drop wear, generic box, and driving-mode lines that contradict a wet crossover BOX."""
    if not wet_crossover_box_active(strategy):
        return hits
    kept: list[dict[str, Any]] = []
    for hit in hits:
        code = str(hit.get("code") or "")
        if code in _WET_BOX_DROP_CODES:
            continue
        if code.startswith("pit_window:"):
            continue
        kept.append(hit)
    return kept


def merge_fuel_critical_into_wet_crossover(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fuel must be heard; fold into the box line when both are present."""
    cross = next((h for h in hits if str(h.get("code")) == "weather:crossover_box"), None)
    fuel = next((h for h in hits if str(h.get("code")) == "fuel_critical"), None)
    if cross is None or fuel is None:
        return hits
    line = str(cross.get("line") or "").rstrip(".")
    cross["line"] = f"{line}. {fuel.get('line')}"
    return [h for h in hits if str(h.get("code")) != "fuel_critical"]


def merge_fuel_critical_into_repair(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Repair beats fuel on priority; fold so the fuel fact is still heard."""
    repair = next((h for h in hits if str(h.get("code") or "").startswith("repair:")), None)
    fuel = next((h for h in hits if str(h.get("code")) == "fuel_critical"), None)
    if repair is None or fuel is None:
        return hits
    line = str(repair.get("line") or "").rstrip(".")
    repair["line"] = f"{line}. {fuel.get('line')}"
    return [h for h in hits if str(h.get("code")) != "fuel_critical"]


def merge_fuel_critical_hits(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fold fuel into the line that wins selection: repair, then wet crossover."""
    fuel = next((h for h in hits if str(h.get("code")) == "fuel_critical"), None)
    if fuel is None:
        return hits
    repair = next((h for h in hits if str(h.get("code") or "").startswith("repair:")), None)
    cross = next((h for h in hits if str(h.get("code")) == "weather:crossover_box"), None)
    target = repair if repair is not None else cross
    if target is None:
        return hits
    line = str(target.get("line") or "").rstrip(".")
    target["line"] = f"{line}. {fuel.get('line')}"
    return [h for h in hits if str(h.get("code")) != "fuel_critical"]


def append_wet_weather_hits(
    hits: list[dict[str, Any]],
    memory: dict[str, Any],
    *,
    weather_snapshot: Optional[Mapping[str, Any]],
    crossover_trace: Optional[Mapping[str, Any]],
    field_tyres: Optional[Mapping[int, tuple[int, int]]],
    player_index: Optional[int],
    live_lap: int,
    schedule_lap: int,
    pitted: bool,
    strategy: Optional[Mapping[str, Any]],
    session_weather: Optional[int] = None,
    current_compound: Optional[int] = None,
    box_call_lap: bool = False,
) -> list[dict[str, Any]]:
    if pitted:
        return hits
    topics = memory.setdefault("topics", {})
    shares = _field_shares(field_tyres, player_index=player_index)
    track_wet = _track_wet_now(session_weather, weather_snapshot)
    crossover_active = wet_crossover_box_active(strategy)
    decision = (crossover_trace or {}).get("decision") if isinstance(crossover_trace, Mapping) else None
    rule = str((crossover_trace or {}).get("rule") or "crossover") if isinstance(crossover_trace, Mapping) else "crossover"
    if current_compound is None and isinstance(strategy, Mapping):
        basis = strategy.get("cost_basis") if isinstance(strategy.get("cost_basis"), dict) else {}
        try:
            current_compound = int(basis.get("current_compound")) if basis.get("current_compound") is not None else None
        except (TypeError, ValueError):
            current_compound = None

    if crossover_active and isinstance(decision, dict):
        target = _spoken_compound(
            decision.get("target_compound_name") or compound_label(int(decision.get("target_compound") or INTER_COMPOUND)),
            rule=rule,
        )
        token = f"{rule}:{target}"
        topic = topics.get("weather_crossover_box") if isinstance(topics.get("weather_crossover_box"), dict) else {}
        try:
            armed_lap = int(topic.get("armed_lap") or 0)
        except (TypeError, ValueError):
            armed_lap = 0
        first_cross = token != topic.get("token")
        if first_cross:
            armed_lap = schedule_lap
        on_schedule = crossover_reminder_lap(armed_lap=armed_lap, live_lap=schedule_lap)
        next_lap_repeat = not first_cross and token == topic.get("token") and schedule_lap == armed_lap + 1
        cadence_remind = (
            not first_cross
            and token == topic.get("token")
            and on_schedule
            and schedule_lap > armed_lap + 1
        )
        if first_cross or on_schedule:
            parts = [f"Box this lap for {target}."]
            memory_commit: dict[str, Any] = {
                "weather_crossover_box": {
                    "token": token,
                    "armed_lap": armed_lap,
                    "last_queued_lap": schedule_lap,
                    "armed": True,
                },
            }
            include_weather_fold = first_cross
            if isinstance(weather_snapshot, Mapping) and include_weather_fold and weather_snapshot.get("freshness_status") not in (
                "stale",
                "unclocked",
            ):
                fp = _fingerprint_forecast(weather_snapshot)
                ftopic = topics.get("weather_forecast") if isinstance(topics.get("weather_forecast"), dict) else {}
                if fp and fp != ftopic.get("fingerprint"):
                    wet = next(
                        (r for r in weather_snapshot.get("forecast_samples") or [] if isinstance(r, dict) and r.get("wet")),
                        None,
                    )
                    if wet is not None:
                        try:
                            eta = int(wet.get("minutes_ahead"))
                            pct = int(wet.get("rain_percentage") or 0)
                        except (TypeError, ValueError):
                            eta, pct = None, None
                        if eta is not None and pct >= DEFAULT_CONFIG.forecast_rain_min_pct:
                            ready = _forecast_ready_suffix(
                                track_wet=track_wet,
                                current_compound=current_compound,
                                box_call_lap=True,
                            )
                            parts.append(f"Rain expected in about {eta} minutes, {pct} percent.{ready}".strip())
                            memory_commit["weather_forecast"] = {"fingerprint": fp, "armed_lap": live_lap}
                fshare_topic = topics.get("weather_field_tyres") if isinstance(topics.get("weather_field_tyres"), dict) else {}
                share_token = f"{shares['inters']:.2f}:{shares['wets']:.2f}"
                if share_token != fshare_topic.get("token"):
                    if shares["wets"] >= DEFAULT_CONFIG.field_wets_share_box and shares["inters"] < DEFAULT_CONFIG.field_inters_share_box:
                        parts.append("Cars around you are on full wets.")
                    elif shares["inters"] >= DEFAULT_CONFIG.field_inters_share_box:
                        parts.append("Cars around you are going to inters.")
                    memory_commit["weather_field_tyres"] = {"token": share_token, "armed_lap": live_lap}
            line = " ".join(parts)
            reminder: Optional[str] = None
            if next_lap_repeat:
                reminder = "wet_crossover_next"
            elif cadence_remind:
                reminder = "wet_crossover_cadence"
            hits.append(
                {
                    "score": 5,
                    "code": "weather:crossover_box",
                    "priority_code": "box",
                    "line": line,
                    "token": token,
                    "memory_commit": memory_commit,
                    "reminder": reminder,
                }
            )
        return hits

    if isinstance(weather_snapshot, Mapping) and weather_snapshot.get("freshness_status") not in ("stale", "unclocked"):
        fp = _fingerprint_forecast(weather_snapshot)
        topic = topics.get("weather_forecast") if isinstance(topics.get("weather_forecast"), dict) else {}
        if fp and fp != topic.get("fingerprint"):
            wet = next((r for r in weather_snapshot.get("forecast_samples") or [] if isinstance(r, dict) and r.get("wet")), None)
            if wet is not None:
                try:
                    eta = int(wet.get("minutes_ahead"))
                    pct = int(wet.get("rain_percentage") or 0)
                except (TypeError, ValueError):
                    eta, pct = None, None
                if eta is not None and pct >= DEFAULT_CONFIG.forecast_rain_min_pct:
                    ready = _forecast_ready_suffix(
                        track_wet=track_wet,
                        current_compound=current_compound,
                        box_call_lap=box_call_lap,
                    )
                    line = f"Rain expected in about {eta} minutes, {pct} percent.{ready}"
                    hits.append(
                        {
                            "score": 5,
                            "code": "weather:forecast_rain",
                            "priority_code": "weather",
                            "line": line.strip(),
                            "token": fp,
                            "memory_commit": {"weather_forecast": {"fingerprint": fp, "armed_lap": live_lap}},
                        }
                    )

    if shares["inters"] >= DEFAULT_CONFIG.field_inters_share_box or shares["wets"] >= DEFAULT_CONFIG.field_wets_share_box:
        topic = topics.get("weather_field_tyres") if isinstance(topics.get("weather_field_tyres"), dict) else {}
        token = f"{shares['inters']:.2f}:{shares['wets']:.2f}"
        if token != topic.get("token"):
            line = "Cars around you are going to inters."
            if shares["wets"] >= DEFAULT_CONFIG.field_wets_share_box and shares["inters"] < DEFAULT_CONFIG.field_inters_share_box:
                line = "Cars around you are on full wets."
            hits.append(
                {
                    "score": 5,
                    "code": "weather:field_crossover",
                    "priority_code": "weather",
                    "line": line,
                    "token": token,
                    "memory_commit": {"weather_field_tyres": {"token": token, "armed_lap": live_lap}},
                }
            )
    return hits


def commit_wet_weather_memory(
    memory: dict[str, Any],
    *,
    chosen_code: str,
    hits: list[dict[str, Any]],
    spoke: bool,
) -> None:
    """Arm dedupe topics only when a wet line was actually queued."""
    if not spoke:
        return
    topics = memory.setdefault("topics", {})
    for hit in hits:
        if str(hit.get("code") or "") != chosen_code:
            continue
        commit = hit.get("memory_commit")
        if isinstance(commit, dict):
            topics.update(commit)
        break