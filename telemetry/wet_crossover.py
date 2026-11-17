"""Phase 5 wet crossover model (rule-based, not LLM).

Dry paths call :func:`maybe_apply_wet_crossover` only when weather evidence exists;
otherwise the window and plans are untouched.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field, replace
from typing import Any, Mapping, Optional, Sequence

from telemetry.strategy_sim import DRY_CODES, INTER_COMPOUND, WET_COMPOUND, WET_WEATHER, compound_label

SCHEMA = "wet_crossover_v1"


@dataclass(frozen=True)
class WetCrossoverConfig:
    """Assumed constants for crossover evidence (all ``assumption=True`` in trace)."""

    forecast_rain_min_pct: int = 50
    forecast_minutes_max: int = 45
    overcast_rain_min_pct: int = 50
    drying_forecast_minutes: int = 15
    drying_forecast_max_rain_pct: int = 49
    slick_drying_advantage_ms: float = 1500.0
    field_inters_share_box: float = 0.30
    field_wets_share_box: float = 0.45
    player_pace_loss_ms_per_lap: float = 800.0
    field_slick_advantage_ms: float = 1500.0  # assumption: slicks on wet vs inter field
    min_laps_remaining: int = 3
    last_laps_protected: int = 2
    last_laps_huge_delta_ms: float = 4000.0
    inters_to_slick_share: float = 0.12
    hysteresis_laps: int = 2

    def as_trace(self) -> list[dict[str, Any]]:
        return [
            {"key": "forecast_rain_min_pct", "value": self.forecast_rain_min_pct, "assumption": True},
            {"key": "forecast_minutes_max", "value": self.forecast_minutes_max, "assumption": True},
            {"key": "field_inters_share_box", "value": self.field_inters_share_box, "assumption": True},
            {"key": "field_wets_share_box", "value": self.field_wets_share_box, "assumption": True},
            {"key": "player_pace_loss_ms_per_lap", "value": self.player_pace_loss_ms_per_lap, "assumption": True},
            {"key": "field_slick_advantage_ms", "value": self.field_slick_advantage_ms, "assumption": True},
            {"key": "min_laps_remaining", "value": self.min_laps_remaining, "assumption": True},
            {"key": "last_laps_protected", "value": self.last_laps_protected, "assumption": True},
            {"key": "last_laps_huge_delta_ms", "value": self.last_laps_huge_delta_ms, "assumption": True},
            {"key": "inters_to_slick_share", "value": self.inters_to_slick_share, "assumption": True},
            {"key": "hysteresis_laps", "value": self.hysteresis_laps, "assumption": True},
            {"key": "overcast_rain_min_pct", "value": self.overcast_rain_min_pct, "assumption": True},
            {"key": "drying_forecast_minutes", "value": self.drying_forecast_minutes, "assumption": True},
            {"key": "drying_forecast_max_rain_pct", "value": self.drying_forecast_max_rain_pct, "assumption": True},
            {"key": "slick_drying_advantage_ms", "value": self.slick_drying_advantage_ms, "assumption": True},
        ]


DEFAULT_CONFIG = WetCrossoverConfig()


def _track_wet_now(
    weather: Optional[int],
    weather_snapshot: Optional[Mapping[str, Any]],
) -> bool:
    if weather in WET_WEATHER:
        return True
    if isinstance(weather_snapshot, Mapping) and weather_snapshot.get("current_wet") is True:
        return True
    return False


def _rain_now_pct(
    weather: Optional[int],
    weather_snapshot: Optional[Mapping[str, Any]],
) -> Optional[int]:
    """Game rain-likelihood byte for the current or imminent forecast slice."""
    if isinstance(weather_snapshot, Mapping):
        direct = weather_snapshot.get("current_rain_percentage")
        if isinstance(direct, int):
            return direct
        for row in weather_snapshot.get("forecast_samples") or []:
            if not isinstance(row, dict):
                continue
            try:
                ahead = int(row.get("minutes_ahead") or 99)
            except (TypeError, ValueError):
                continue
            if ahead > 1:
                continue
            pct = row.get("rain_percentage")
            if isinstance(pct, int):
                return pct
    return None


def _forecast_wet_within(
    weather_snapshot: Optional[Mapping[str, Any]],
    *,
    minutes: int,
    min_rain_pct: int,
) -> bool:
    if not isinstance(weather_snapshot, Mapping):
        return False
    for row in weather_snapshot.get("forecast_samples") or []:
        if not isinstance(row, dict):
            continue
        try:
            ahead = int(row.get("minutes_ahead") or 0)
            pct = int(row.get("rain_percentage") or 0)
        except (TypeError, ValueError):
            continue
        if ahead <= minutes and pct >= min_rain_pct and row.get("wet"):
            return True
    return False


def _slick_drying_advantage_ms(
    field_tyres: Optional[Mapping[int, tuple[int, int]]],
    field_laps: Optional[Mapping[int, Sequence[float]]],
    *,
    player_index: Optional[int],
) -> Optional[float]:
    """Positive when slick runners are faster than cars on inters."""
    if not field_tyres or not field_laps:
        return None
    slick_times: list[float] = []
    inter_times: list[float] = []
    for idx, (compound, _age) in field_tyres.items():
        if player_index is not None and int(idx) == int(player_index):
            continue
        laps = field_laps.get(int(idx))
        if not laps:
            continue
        last = float(laps[-1])
        if compound in DRY_CODES:
            slick_times.append(last)
        elif compound == INTER_COMPOUND:
            inter_times.append(last)
    if not slick_times or not inter_times:
        return None
    return statistics.median(inter_times) - statistics.median(slick_times)


def _field_shares(
    field_tyres: Optional[Mapping[int, tuple[int, int]]],
    *,
    player_index: Optional[int],
) -> dict[str, float]:
    if not field_tyres:
        return {"inters": 0.0, "wets": 0.0, "slick": 0.0, "n": 0.0}
    counts = {"inters": 0, "wets": 0, "slick": 0, "total": 0}
    for idx, (compound, _age) in field_tyres.items():
        if player_index is not None and int(idx) == int(player_index):
            continue
        counts["total"] += 1
        if compound == INTER_COMPOUND:
            counts["inters"] += 1
        elif compound == WET_COMPOUND:
            counts["wets"] += 1
        elif compound in DRY_CODES:
            counts["slick"] += 1
    total = max(1, counts["total"])
    return {
        "inters": counts["inters"] / total,
        "wets": counts["wets"] / total,
        "slick": counts["slick"] / total,
        "n": float(counts["total"]),
    }


def _best_forecast(
    snapshot: Optional[Mapping[str, Any]],
) -> tuple[Optional[int], Optional[int], Optional[bool]]:
    if not isinstance(snapshot, Mapping):
        return None, None, None
    samples = [s for s in snapshot.get("forecast_samples") or [] if isinstance(s, dict)]
    if snapshot.get("current_wet") is True:
        rain_pct = snapshot.get("current_rain_percentage")
        if not isinstance(rain_pct, int):
            rain_pct = _rain_now_pct(None, snapshot)
        if not isinstance(rain_pct, int):
            for row in samples:
                pct = row.get("rain_percentage")
                if isinstance(pct, int):
                    rain_pct = pct
                    break
        return 0, rain_pct, True
    pick = None
    for row in samples:
        if not row.get("wet"):
            continue
        pct = row.get("rain_percentage")
        if isinstance(pct, int) and pct >= DEFAULT_CONFIG.forecast_rain_min_pct:
            pick = row
            break
    if pick is None:
        return None, None, None
    return (
        int(pick.get("minutes_ahead") or 0),
        int(pick.get("rain_percentage") or 0),
        False,
    )


def _field_pace_gap_ms(
    field_tyres: Optional[Mapping[int, tuple[int, int]]],
    field_laps: Optional[Mapping[int, Sequence[float]]],
    *,
    player_index: Optional[int],
    slick_codes: Sequence[int],
    wet_code: int,
) -> Optional[float]:
    """Positive when slicks on average are slower than cars on ``wet_code`` (measured last laps)."""
    if not field_tyres or not field_laps:
        return None
    slick_times: list[float] = []
    wet_times: list[float] = []
    for idx, (compound, _age) in field_tyres.items():
        if player_index is not None and int(idx) == int(player_index):
            continue
        laps = field_laps.get(int(idx))
        if not laps:
            continue
        last = laps[-1]
        if compound in slick_codes:
            slick_times.append(float(last))
        elif compound == wet_code:
            wet_times.append(float(last))
    if not slick_times or not wet_times:
        return None
    return statistics.median(slick_times) - statistics.median(wet_times)


def _pace_trend_ms(
    history: Sequence[Any],
    *,
    baseline_ms: Optional[float],
    live_lap: int,
    lookback: int = 3,
) -> Optional[float]:
    laps = [
        s
        for s in history
        if getattr(s, "lap_time_ms", None) is not None and int(getattr(s, "lap_number", 0)) <= live_lap
    ]
    if len(laps) < lookback or baseline_ms is None:
        return None
    recent = laps[-lookback:]
    try:
        avg = sum(int(s.lap_time_ms) for s in recent) / len(recent)
    except (TypeError, ValueError):
        return None
    return avg - float(baseline_ms)


def _has_wet_sets(pit_context: Any, compound: int) -> bool:
    if pit_context is None or not getattr(pit_context, "has_tyre_sets", False):
        return True
    spare = pit_context.spare_sets((compound,))
    return bool(spare.get(compound))


def assess(
    *,
    live_lap: int,
    total_laps: int,
    current_compound: Optional[int],
    weather: Optional[int],
    weather_snapshot: Optional[Mapping[str, Any]],
    field_tyres: Optional[Mapping[int, tuple[int, int]]],
    field_laps: Optional[Mapping[int, Sequence[float]]] = None,
    player_index: Optional[int] = None,
    pace_trend_ms: Optional[float],
    pit_context: Any,
    previous: Optional[Mapping[str, Any]] = None,
    config: WetCrossoverConfig = DEFAULT_CONFIG,
) -> dict[str, Any]:
    """Return trace. ``decision`` is None when dry path must stay unchanged."""
    shares = _field_shares(field_tyres, player_index=player_index)
    eta_min, rain_pct, current_wet = _best_forecast(weather_snapshot)
    laps_left = int(total_laps) - int(live_lap)
    prev_armed = str((previous or {}).get("armed_compound") or "")
    prev_lap = (previous or {}).get("armed_lap")
    evidence: list[str] = []
    inputs = {
        "live_lap": live_lap,
        "total_laps": total_laps,
        "laps_remaining": laps_left,
        "current_compound": current_compound,
        "weather_code": weather,
        "forecast_eta_min": eta_min,
        "forecast_rain_pct": rain_pct,
        "current_wet": current_wet,
        "track_wet_now": _track_wet_now(weather, weather_snapshot),
        "rain_now_pct": _rain_now_pct(weather, weather_snapshot),
        "field_shares": shares,
        "slick_drying_advantage_ms": _slick_drying_advantage_ms(
            field_tyres,
            field_laps,
            player_index=player_index,
        ),
        "pace_trend_ms": pace_trend_ms,
        "field_pace_gap_ms": _field_pace_gap_ms(
            field_tyres,
            field_laps,
            player_index=player_index,
            slick_codes=DRY_CODES,
            wet_code=INTER_COMPOUND,
        ),
        "previous_armed_compound": prev_armed or None,
        "previous_armed_lap": prev_lap,
    }
    trace: dict[str, Any] = {
        "schema_version": SCHEMA,
        "assumption": True,
        "config": config.as_trace(),
        "inputs": inputs,
        "rule": None,
        "thresholds_hit": [],
        "predicted_outcome": None,
        "decision": None,
        "insufficient_evidence": [],
    }
    if weather is None and weather_snapshot is None:
        trace["insufficient_evidence"].append("no_weather_inputs")
        return trace
    if (
        weather_snapshot is None
        and weather not in WET_WEATHER
        and eta_min is None
        and shares["inters"] < 0.05
        and shares["wets"] < 0.05
    ):
        trace["insufficient_evidence"].append("dry_session")
        return trace

    on_slick = current_compound in DRY_CODES if current_compound is not None else True
    on_inter = current_compound == INTER_COMPOUND
    on_wet = current_compound == WET_COMPOUND

    target: Optional[int] = None
    rule: Optional[str] = None

    def protect_last_laps() -> bool:
        if laps_left > config.last_laps_protected:
            return False
        if pace_trend_ms is not None and pace_trend_ms >= config.last_laps_huge_delta_ms:
            return False
        trace["insufficient_evidence"].append("last_laps_protected")
        return True

    if protect_last_laps():
        return trace

    track_wet = _track_wet_now(weather, weather_snapshot)
    rain_now = _rain_now_pct(weather, weather_snapshot)
    pace_gap = inputs.get("field_pace_gap_ms")
    field_pace_trigger = isinstance(pace_gap, (int, float)) and float(pace_gap) >= config.field_slick_advantage_ms
    pace_loss = pace_trend_ms is not None and pace_trend_ms >= config.player_pace_loss_ms_per_lap
    overcast_ready = (
        int(weather or -1) == 2
        and isinstance(rain_now, int)
        and rain_now >= config.overcast_rain_min_pct
        and field_pace_trigger
    )
    play_inters = (track_wet and (field_pace_trigger or pace_loss)) or overcast_ready
    if on_slick:
        if track_wet and shares["wets"] >= config.field_wets_share_box:
            target = WET_COMPOUND
            rule = "slick_to_wets"
            evidence.extend(["track_wet", "field_wets"])
        elif play_inters:
            target = INTER_COMPOUND
            rule = "slick_to_inters"
            if field_pace_trigger:
                evidence.append("field_pace_advantage")
            if pace_loss:
                evidence.append("player_pace_loss")
            if overcast_ready:
                evidence.append("overcast_rain_now")
            if track_wet:
                evidence.append("track_wet")
    elif on_inter and not track_wet:
        drying_adv = inputs.get("slick_drying_advantage_ms")
        drying_adv_ok = isinstance(drying_adv, (int, float)) and float(drying_adv) >= config.slick_drying_advantage_ms
        wet_forecast_soon = _forecast_wet_within(
            weather_snapshot,
            minutes=config.drying_forecast_minutes,
            min_rain_pct=config.forecast_rain_min_pct,
        )
        if (
            not wet_forecast_soon
            and laps_left >= config.min_laps_remaining
            and (drying_adv_ok or (on_inter and pace_loss))
        ):
            spare = pit_context.spare_sets(DRY_CODES) if pit_context is not None else {}
            target = min(spare) if spare else DRY_CODES[1]
            rule = "inters_to_slick"
            if drying_adv_ok:
                evidence.append("slick_field_pace_advantage")
            if pace_loss:
                evidence.append("player_inter_pace_loss")
            evidence.append("drying_track")
    elif on_inter and shares["wets"] >= config.field_wets_share_box:
        target = WET_COMPOUND
        rule = "inters_to_wets"
        evidence.append("heavier_rain")

    if target is None:
        trace["insufficient_evidence"].append("no_crossover_rule")
        return trace

    if laps_left < config.min_laps_remaining:
        trace["insufficient_evidence"].append("too_few_laps_remaining")
        return trace

    if not _has_wet_sets(pit_context, target):
        trace["insufficient_evidence"].append("no_spare_set")
        return trace

    if prev_armed and prev_lap is not None:
        try:
            if (
                str(target) != prev_armed
                and int(live_lap) - int(prev_lap) < config.hysteresis_laps
            ):
                trace["insufficient_evidence"].append("hysteresis")
                trace["predicted_outcome"] = f"hold_{prev_armed}"
                return trace
        except (TypeError, ValueError):
            pass

    trace["rule"] = rule
    trace["thresholds_hit"] = evidence
    trace["predicted_outcome"] = f"BOX_lap_{live_lap + 1}_{compound_label(target)}"
    trace["decision"] = {
        "call": "BOX",
        "reason": "wet_crossover",
        "target_compound": target,
        "target_compound_name": compound_label(target),
        "box_this_lap": True,
    }
    return trace


def maybe_apply_wet_crossover(
    *,
    window: dict[str, Any],
    best: Any,
    live_lap: int,
    total_laps: int,
    current_compound: Optional[int],
    weather: Optional[int],
    weather_snapshot: Optional[Mapping[str, Any]],
    field_tyres: Optional[Mapping[int, tuple[int, int]]],
    field_laps: Optional[Mapping[int, Sequence[float]]] = None,
    player_index: Optional[int] = None,
    history: Sequence[Any],
    baseline_ms: Optional[float],
    pit_context: Any,
    previous_state: Optional[Mapping[str, Any]] = None,
    config: WetCrossoverConfig = DEFAULT_CONFIG,
) -> tuple[dict[str, Any], Any, Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    """Mutate window/plan only when assess returns a decision."""
    pace_trend = _pace_trend_ms(history, baseline_ms=baseline_ms, live_lap=live_lap)
    trace = assess(
        live_lap=live_lap,
        total_laps=total_laps,
        current_compound=current_compound,
        weather=weather,
        weather_snapshot=weather_snapshot,
        field_tyres=field_tyres,
        field_laps=field_laps,
        player_index=player_index,
        pace_trend_ms=pace_trend,
        pit_context=pit_context,
        previous=previous_state,
        config=config,
    )
    decision = trace.get("decision")
    if not isinstance(decision, dict):
        return window, best, None, trace
    target = int(decision["target_compound"])
    box_lap = live_lap + 1
    window = {
        **window,
        "call": "BOX",
        "reason": "wet_crossover",
        "mandatory_stop": False,
        "target_lap": box_lap,
    }
    inner = window.get("window")
    if isinstance(inner, dict):
        window["window"] = {**inner, "first_lap": box_lap, "last_lap": box_lap, "laps": [box_lap]}
    stops = [{"lap": box_lap, "compound": target, "compound_name": compound_label(target)}]
    best = replace(best, stops=[(box_lap, target)])
    memory = {
        "armed_compound": str(target),
        "armed_lap": live_lap,
        "rule": trace.get("rule"),
    }
    return window, best, memory, trace


def wet_candidates_active(
    weather: Optional[int],
    weather_snapshot: Optional[Mapping[str, Any]],
    field_tyres: Optional[Mapping[int, tuple[int, int]]],
    *,
    current_compound: Optional[int] = None,
) -> bool:
    """True when tyre_choice may consider inter/wet spare sets.

    Session weather bytes alone do not arm crossover (keeps dry replays stable).
    """
    if current_compound in (INTER_COMPOUND, WET_COMPOUND):
        return True
    shares = _field_shares(field_tyres, player_index=None)
    if (
        shares["inters"] >= DEFAULT_CONFIG.field_inters_share_box
        or shares["wets"] >= DEFAULT_CONFIG.field_wets_share_box
    ):
        return True
    if not isinstance(weather_snapshot, Mapping):
        return False
    for row in weather_snapshot.get("forecast_samples") or []:
        if not isinstance(row, dict) or not row.get("wet"):
            continue
        pct = row.get("rain_percentage")
        if isinstance(pct, int) and pct >= DEFAULT_CONFIG.forecast_rain_min_pct:
            return True
    return bool(weather_snapshot.get("current_wet")) and (
        shares["inters"] >= 0.10 or shares["wets"] >= 0.08
    )