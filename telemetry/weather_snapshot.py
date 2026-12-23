"""Normalise the weather already decoded from PacketSessionData.

The parser owns the byte layout. This module only names the values, drops
samples that are not for this session, and refuses numbers the packet did not
carry. ``rain_percentage`` is the game's forecast byte. It is not a measured
probability that rain starts at that minute.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional

WEATHER_NAMES = {
    0: "Clear",
    1: "Light cloud",
    2: "Overcast",
    3: "Light rain",
    4: "Heavy rain",
    5: "Storm",
}
WET_CODES = frozenset({3, 4, 5})
TEMP_CHANGE = {0: "rising", 1: "falling", 2: "steady"}
FRESH_SECONDS = 30.0


def _int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _temp(value: Any) -> Optional[int]:
    number = _int(value)
    if number is None or number < -20 or number > 80:
        return None
    return number


def _sample(raw: Mapping[str, Any], session_type: Optional[int]) -> Optional[dict[str, Any]]:
    kind = _int(raw.get("session_type"))
    if session_type is not None and kind not in (None, 0, session_type):
        return None
    offset = _int(raw.get("time_offset_min"))
    if offset is None or offset < 0 or offset > 120:
        return None
    weather = _int(raw.get("weather"))
    if weather not in WEATHER_NAMES:
        return None
    rain = _int(raw.get("rain_percentage"))
    if rain is None or rain < 0 or rain > 100:
        rain = None
    return {
        "session_type": kind,
        "minutes_ahead": offset,
        "weather_condition": WEATHER_NAMES[weather],
        "weather_code": weather,
        "wet": weather in WET_CODES,
        "rain_percentage": rain,
        "air_temperature_c": _temp(raw.get("air_temperature")),
        "track_temperature_c": _temp(raw.get("track_temperature")),
        "air_temperature_change": TEMP_CHANGE.get(_int(raw.get("air_temperature_change")) or -1),
        "track_temperature_change": TEMP_CHANGE.get(_int(raw.get("track_temperature_change")) or -1),
    }


def snapshot_from_telemetry(telemetry: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    tel = telemetry or {}
    session = tel.get("session") if isinstance(tel.get("session"), dict) else {}
    stored = tel.get("session_data") if isinstance(tel.get("session_data"), dict) else {}
    session_type = _int(session.get("session_type") if session.get("session_type") is not None else stored.get("session_type"))
    weather = _int(session.get("weather") if session.get("weather") is not None else stored.get("weather"))
    samples_in = session.get("weather_forecast") if isinstance(session.get("weather_forecast"), list) else []
    samples = [row for row in (_sample(item, session_type) for item in samples_in if isinstance(item, dict)) if row]
    samples.sort(key=lambda row: int(row["minutes_ahead"]))
    now = tel.get("session_time")
    stamp = tel.get("weather_session_time")
    try:
        age = None if now is None or stamp is None else float(now) - float(stamp)
    except (TypeError, ValueError):
        age = None
    if age is None:
        freshness = "unclocked"
    elif age < 0 or age > FRESH_SECONDS:
        freshness = "stale"
    else:
        freshness = "fresh"
    accuracy = _int(session.get("forecast_accuracy"))
    if accuracy == 0:
        accuracy_label = "game_marks_exact"
    elif accuracy == 1:
        accuracy_label = "game_marks_approximate"
    else:
        accuracy_label = "not_set"
    uid = tel.get("session_uid")
    rain_now = None
    for row in samples:
        try:
            ahead = int(row["minutes_ahead"])
        except (KeyError, TypeError, ValueError):
            continue
        if ahead > 1:
            continue
        pct = row.get("rain_percentage")
        if isinstance(pct, int):
            rain_now = pct
            break
    return {
        "session_uid": None if uid in (None, "", 0, "0") else uid,
        "session_type": session_type,
        "current_weather": WEATHER_NAMES.get(weather) if weather in WEATHER_NAMES else None,
        "current_weather_code": weather if weather in WEATHER_NAMES else None,
        "current_wet": weather in WET_CODES if weather in WEATHER_NAMES else None,
        "current_rain_percentage": rain_now,
        "air_temperature_c": _temp(session.get("air_temperature") if session.get("air_temperature") is not None else stored.get("air_temperature")),
        "track_temperature_c": _temp(
            session.get("track_temperature") if session.get("track_temperature") is not None else stored.get("track_temperature")
        ),
        "forecast_samples": samples,
        "forecast_accuracy": accuracy_label,
        "source": "packet_session_data",
        "freshness_status": freshness,
        "session_time": now,
        "weather_session_time": stamp,
    }


def earliest_wet(snapshot: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    for sample in snapshot.get("forecast_samples") or []:
        if sample.get("wet"):
            return sample
    return None


def earliest_rain_percentage(snapshot: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    for sample in snapshot.get("forecast_samples") or []:
        rain = sample.get("rain_percentage")
        if isinstance(rain, int) and rain > 0:
            return sample
    return None
