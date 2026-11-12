"""Shadow reading of the forecast against the Phase 5 pit window.

Nothing here chooses BOX or STAY_OUT. A wet forecast sample is not evidence
that intermediates are already faster than slicks.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional

SCHEMA = "weather_aware_strategy_v1"


def _int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _float(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number <= 0:
        return None
    return number


def evaluate(
    weather: Optional[Mapping[str, Any]],
    *,
    live_lap: Optional[int] = None,
    pit_lap: Optional[int] = None,
    lap_time_s: Optional[float] = None,
    phase5_action: Optional[str] = None,
) -> dict[str, Any]:
    snap = weather or {}
    out: dict[str, Any] = {
        "schema_version": SCHEMA,
        "mode": "shadow",
        "phase5_action": phase5_action,
        "forecast_rain_eta_min": None,
        "forecast_rain_percentage": None,
        "forecast_confidence": snap.get("forecast_accuracy") or "not_set",
        "recommended_scenario_shadow": "insufficient_evidence",
        "dry_to_wet_crossover_status": "not_measured",
        "pit_window_weather_risk": "unknown",
        "compound_scenario": None,
        "insufficient_evidence_reasons": [],
        "assumptions": [
            "m_timeOffset is spoken as the game's minute field, not a measured onset",
            "m_rainPercentage is the game's forecast byte, not a calibrated probability",
            "a wet forecast does not prove intermediates are faster than the fitted slick",
            "this result does not change the Phase 5 pit call",
        ],
    }
    reasons = out["insufficient_evidence_reasons"]
    if snap.get("freshness_status") == "stale":
        reasons.append("weather packet is stale")
        return out
    if snap.get("freshness_status") == "unclocked":
        reasons.append("weather packet has no session clock")
        return out
    samples = [row for row in snap.get("forecast_samples") or [] if isinstance(row, dict)]
    if not samples and snap.get("current_weather") is None:
        reasons.append("no current weather and no forecast samples")
        return out
    wet = next((row for row in samples if row.get("wet")), None)
    hinted = next((row for row in samples if isinstance(row.get("rain_percentage"), int) and row["rain_percentage"] > 0), None)
    if wet is not None:
        out["forecast_rain_eta_min"] = wet.get("minutes_ahead")
        out["forecast_rain_percentage"] = wet.get("rain_percentage")
    elif hinted is not None:
        out["forecast_rain_eta_min"] = hinted.get("minutes_ahead")
        out["forecast_rain_percentage"] = hinted.get("rain_percentage")
    lap_s = _float(lap_time_s)
    pit = _int(pit_lap)
    live = _int(live_lap)
    minutes_to_pit = None
    if pit is not None and live is not None and lap_s is not None:
        laps = pit - live
        if laps < 0:
            reasons.append("planned pit lap is already behind the live lap")
            return out
        minutes_to_pit = laps * lap_s / 60.0
    if snap.get("current_wet") is True:
        out["recommended_scenario_shadow"] = "monitor_weather"
        out["dry_to_wet_crossover_status"] = "uncertain"
        out["pit_window_weather_risk"] = "already_wet"
        out["compound_scenario"] = "current_conditions_are_wet_crossover_not_measured"
        reasons.append("current conditions are already wet; grip crossover is not measured")
        return out
    if wet is None and hinted is None:
        out["recommended_scenario_shadow"] = "continue_dry_strategy"
        out["pit_window_weather_risk"] = "no_rain_in_forecast"
        reasons.clear()
        return out
    if wet is None:
        out["recommended_scenario_shadow"] = "monitor_weather"
        out["dry_to_wet_crossover_status"] = "uncertain"
        out["pit_window_weather_risk"] = "rain_percentage_without_wet_condition"
        reasons.append("a rain percentage is set while the forecast condition is still dry")
        return out
    eta = _int(wet.get("minutes_ahead"))
    if minutes_to_pit is None or eta is None:
        out["recommended_scenario_shadow"] = "monitor_weather"
        out["pit_window_weather_risk"] = "pit_time_unknown"
        reasons.append("pit window cannot be placed on the forecast clock")
        return out
    if eta + 5 < minutes_to_pit:
        out["recommended_scenario_shadow"] = "extend_stint_for_weather"
        out["pit_window_weather_risk"] = "wet_sample_before_planned_stop"
        out["dry_to_wet_crossover_status"] = "uncertain"
        reasons.append("the wet sample is before the planned stop; crossover grip is not measured")
        return out
    if eta > minutes_to_pit + 5:
        out["recommended_scenario_shadow"] = "continue_dry_strategy"
        out["pit_window_weather_risk"] = "wet_sample_after_planned_stop"
        reasons.clear()
        return out
    out["recommended_scenario_shadow"] = "monitor_weather"
    out["pit_window_weather_risk"] = "wet_sample_overlaps_planned_stop"
    out["dry_to_wet_crossover_status"] = "uncertain"
    reasons.append("the wet sample is inside five minutes of the planned stop")
    return out
