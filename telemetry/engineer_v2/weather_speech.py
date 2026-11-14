"""Grounded weather lines for Engineer V2 from the live UDP session snapshot.

Values come from ``weather_snapshot.snapshot_from_telemetry`` (via
``voice_talkback.context``). Nothing here invents numbers or calls a model.
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Optional

def _speak_int(number: int) -> str:
    from telemetry.engineer_v2.conversation import speak_int

    return speak_int(number)


def _speak_quantity(value: float) -> str:
    from telemetry.engineer_v2.conversation import speak_quantity

    return speak_quantity(value)

_FORECAST_Q = re.compile(
    r"\b("
    r"forecast|previsione|previsioni|previsione meteo|"
    r"going to rain|is it going to rain|"
    r"when will it rain|when is the rain|when is the rain coming|"
    r"chance of rain|rain probability|how likely is rain|"
    r"quando piove|arriva pioggia|cadra pioggia"
    r")\b",
    re.I,
)
_RAIN_ETA_Q = re.compile(
    r"\b(when will it rain|when is the rain|when is the rain coming|quando piove)\b",
    re.I,
)
_TRACK_TREND_Q = re.compile(
    r"\b("
    r"track temp(?:erature)? trend|track temp trend|"
    r"trend(?:ing)? track temp|"
    r"temperatura pista|andamento temperatura pista|"
    r"track temperature trend"
    r")\b",
    re.I,
)
_TRACK_TEMP_Q = re.compile(r"\b(track temp(?:erature)?|temperatura pista)\b", re.I)
_AIR_TEMP_Q = re.compile(r"\b(air temp(?:erature)?|temperatura aria)\b", re.I)


def forecast_question(question: str) -> bool:
    return _FORECAST_Q.search(question or "") is not None


def snap_from_value(value: Any) -> Optional[dict[str, Any]]:
    if not isinstance(value, dict):
        return None
    if value.get("freshness_status") == "stale":
        return None
    samples = value.get("forecast_samples")
    if not isinstance(samples, list):
        samples = []
    return {
        "current_weather": value.get("condition") or value.get("current_weather"),
        "current_weather_code": value.get("code") or value.get("current_weather_code"),
        "track_temperature_c": value.get("track_temperature_c"),
        "air_temperature_c": value.get("air_temperature_c"),
        "forecast_samples": samples,
        "forecast_accuracy": value.get("forecast_accuracy"),
        "freshness_status": value.get("freshness_status") or "fresh",
    }


def _first_sample(samples: list) -> Optional[dict[str, Any]]:
    for item in samples:
        if isinstance(item, dict):
            return item
    return None


def _wet_sample(samples: list) -> Optional[dict[str, Any]]:
    for item in samples:
        if isinstance(item, dict) and item.get("wet"):
            return item
    return None


def _as_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _samples_show_no_rain(samples: list) -> bool:
    """True only when every sample is dry and rain percentage is known as zero."""
    if not samples:
        return False
    for item in samples:
        if not isinstance(item, dict):
            return False
        if item.get("wet"):
            return False
        rain = item.get("rain_percentage")
        if rain is None:
            return False
        if _as_int(rain) != 0:
            return False
    return True


def is_specific_weather_question(question: str) -> bool:
    """Questions that must not fall back to the current-conditions sentence."""
    text = question or ""
    if _RAIN_ETA_Q.search(text):
        return True
    if _TRACK_TREND_Q.search(text):
        return True
    if _TRACK_TEMP_Q.search(text) and not _TRACK_TREND_Q.search(text):
        return True
    if _AIR_TEMP_Q.search(text):
        return True
    return forecast_question(text)


def weather_unavailable_phrase(question: str) -> Optional[str]:
    text = question or ""
    if _AIR_TEMP_Q.search(text):
        return "Air temperature not available."
    if _TRACK_TREND_Q.search(text):
        return "Track temperature trend not available."
    if _TRACK_TEMP_Q.search(text) and not _TRACK_TREND_Q.search(text):
        return "Track temperature not available."
    if _RAIN_ETA_Q.search(text):
        return "Rain timing not available."
    if forecast_question(text):
        return None
    return None


def speak_forecast(snap: Mapping[str, Any]) -> Optional[str]:
    """Forecast headline from session forecast samples (V1 ``_forecast`` logic)."""
    if snap.get("freshness_status") in ("stale", "unclocked"):
        return None
    samples = snap.get("forecast_samples") or []
    if not samples:
        return None
    sample = _first_sample(samples)
    if sample is None:
        return None
    wet = _wet_sample(samples)
    target = wet or sample
    minutes = _as_int(target.get("minutes_ahead"))
    condition = target.get("weather_condition")
    rain = _as_int(target.get("rain_percentage"))
    if minutes is None or not isinstance(condition, str):
        return None
    if wet is None and _samples_show_no_rain(samples):
        return "No rain in the available forecast."
    bits = [f"{condition} forecast around {_speak_int(minutes)} minutes."]
    if rain is not None:
        bits.append(f"{_speak_int(rain)} percent rain.")
    if snap.get("forecast_accuracy") == "game_marks_approximate":
        bits.append("The game marks the forecast as approximate.")
    return " ".join(bits)


def speak_rain_eta(snap: Mapping[str, Any]) -> Optional[str]:
    wet = _wet_sample(snap.get("forecast_samples") or [])
    if wet is None:
        return None
    minutes = _as_int(wet.get("minutes_ahead"))
    condition = wet.get("weather_condition")
    if minutes is None or not isinstance(condition, str):
        return None
    return (
        f"{condition} around {_speak_int(minutes)} minutes. "
        "That is the forecast offset, not a measured start time."
    )


def speak_track_trend(snap: Mapping[str, Any]) -> Optional[str]:
    sample = _first_sample(snap.get("forecast_samples") or [])
    if sample is None:
        return None
    change = sample.get("track_temperature_change")
    if not isinstance(change, str) or not change:
        return None
    return f"Next forecast sample has track temperature {change}."


def speak_current(snap: Mapping[str, Any]) -> Optional[str]:
    name = snap.get("current_weather")
    track = snap.get("track_temperature_c")
    if not name and track is None:
        code = snap.get("current_weather_code")
        if isinstance(code, int) and 0 <= code <= 5:
            names = (
                "Clear",
                "Light cloud",
                "Overcast",
                "Light rain",
                "Heavy rain",
                "Storm",
            )
            name = names[code]
        else:
            return None
    bits: list[str] = []
    if name:
        bits.append(f"{name}.")
    if track is not None:
        bits.append(f"Track {_speak_quantity(float(track))} degrees.")
    return " ".join(bits) if bits else None


def speak_weather_answer(question: str, snap: Mapping[str, Any]) -> Optional[str]:
    """Pick a grounded forecast or current-weather line from the question shape."""
    if _RAIN_ETA_Q.search(question or ""):
        return speak_rain_eta(snap)
    if _TRACK_TREND_Q.search(question or ""):
        return speak_track_trend(snap)
    if _TRACK_TEMP_Q.search(question or "") and not _TRACK_TREND_Q.search(question or ""):
        track = _as_int(snap.get("track_temperature_c"))
        if track is None:
            return None
        return f"Track temperature is {_speak_int(track)} degrees."
    if _AIR_TEMP_Q.search(question or ""):
        air = _as_int(snap.get("air_temperature_c"))
        if air is None:
            return None
        return f"Air temperature is {_speak_int(air)} degrees."
    if forecast_question(question):
        return speak_forecast(snap)
    return speak_current(snap)


__all__ = [
    "forecast_question",
    "is_specific_weather_question",
    "snap_from_value",
    "speak_current",
    "speak_forecast",
    "speak_rain_eta",
    "speak_track_trend",
    "speak_weather_answer",
    "weather_unavailable_phrase",
]