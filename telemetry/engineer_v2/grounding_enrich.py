"""Derive spoken-form aliases so tool-backed answers pass numeric grounding."""
from __future__ import annotations

from typing import Any, Mapping


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def enrich_gap_ms(ms: int) -> dict[str, Any]:
    seconds = round(ms / 1000.0, 3)
    tenths = round(ms / 100.0, 2)
    return {
        "ms": ms,
        "s": seconds,
        "gap_s": seconds,
        "gap_tenths": tenths,
        "spoken_gap_decimal": f"{seconds:.1f}".rstrip("0").rstrip(".") if seconds < 60 else f"{seconds:.3f}",
    }


def format_lap_clock_ms(ms: int) -> str:
    """Driver-facing colon lap time, e.g. 73994 -> 1:13.994."""
    minute = ms // 60000
    rem = ms % 60000
    sec_whole = rem // 1000
    milli = rem % 1000
    if minute:
        return f"{minute}:{sec_whole:02d}.{milli:03d}"
    return f"{sec_whole}.{milli:03d}"


def display_lap_time(ms: int) -> str:
    """Card and talkback display text: m:ss.mmm when the lap is at least one minute."""
    if ms >= 60_000:
        return format_lap_clock_ms(ms)
    return f"{ms / 1000.0:.3f}".rstrip("0").rstrip(".")


def parse_lap_clock_ms(lap_clock: str) -> int | None:
    """Parse driver-facing colon lap time back to milliseconds."""
    text = str(lap_clock or "").strip()
    if ":" not in text or "." not in text:
        return None
    head, tail = text.split(":", 1)
    try:
        minute = int(head)
        sec_whole = int(tail.split(".", 1)[0])
        frac = tail.split(".", 1)[1]
    except (ValueError, IndexError):
        return None
    if minute < 0 or sec_whole < 0 or sec_whole > 59:
        return None
    milli = int(frac.ljust(3, "0")[:3])
    return minute * 60_000 + sec_whole * 1000 + milli


def lap_clock_aliases(lap_clock: str) -> list[str]:
    forms = [lap_clock]
    if "." in lap_clock:
        short_ms = lap_clock.rstrip("0").rstrip(".")
        if short_ms and short_ms not in forms:
            forms.append(short_ms)
        if ":" in lap_clock:
            head, tail = lap_clock.split(":", 1)
            if tail.endswith("000"):
                coarse = f"{head}:{tail[:-3].rstrip('.') or '0'}"
                if coarse not in forms:
                    forms.append(coarse)
    return list(dict.fromkeys(forms))


def enrich_lap_ms(ms: int) -> dict[str, Any]:
    from telemetry.voice_talkback.query import speak_lap_time

    seconds = round(ms / 1000.0, 3)
    spoken = speak_lap_time(ms)
    minute = ms // 60000
    rem = ms % 60000
    sec_whole = rem // 1000
    milli = rem % 1000
    lap_clock = format_lap_clock_ms(ms)
    phrases = list(dict.fromkeys([*lap_clock_aliases(lap_clock), spoken, lap_clock]))
    return {
        "ms": ms,
        "s": seconds,
        "lap_time_s": seconds,
        "lap_time_total_s": seconds,
        "lap_clock": lap_clock,
        "lap_time_colon": lap_clock,
        "spoken_lap_time": spoken,
        "spoken_phrases": phrases,
    }


def enrich_seconds_value(seconds: float) -> dict[str, Any]:
    s = round(float(seconds), 3)
    return {
        "s": s,
        "delta_s": s,
        "spoken_delta_decimal": f"{abs(s):.1f}",
        "spoken_delta_exact": f"{abs(s):.3f}".rstrip("0").rstrip("."),
    }


def patch_counterfactual_fields(container: dict[str, Any]) -> None:
    candidate = container.get("candidate")
    if isinstance(candidate, dict) and isinstance(candidate.get("pit_laps"), list):
        laps = [int(lap) for lap in candidate["pit_laps"] if lap is not None]
        container["pit_laps"] = laps
    recovery = container.get("recovery_per_lap_s")
    if isinstance(recovery, (int, float)):
        container["recovery_per_lap_spoken"] = container.get("recovery_per_lap_spoken") or ""
    recovery_spoken = container.get("recovery_per_lap_spoken")
    existing = container.get("spoken_phrases")
    phrases = list(existing) if isinstance(existing, list) else []
    if isinstance(recovery_spoken, str) and recovery_spoken.strip():
        phrases.append(recovery_spoken.strip())
    if container.get("two_stop") is True:
        phrases.extend(["Two-stop", "One-stop"])
    if phrases:
        container["spoken_phrases"] = list(dict.fromkeys(phrases))


def patch_ms_fields(container: dict[str, Any]) -> None:
    patch_counterfactual_fields(container)
    from telemetry.voice_talkback.query import speak_lap_time

    phrases: list[str] = []
    for key, value in list(container.items()):
        if isinstance(value, dict):
            patch_ms_fields(value)
            continue
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    patch_ms_fields(item)
            continue
        key_l = str(key).lower()
        if key_l == "delta_s" and isinstance(value, (int, float)):
            container.update(enrich_seconds_value(float(value)))
            continue
        if not key_l.endswith("_ms"):
            continue
        ms = _int(value)
        if ms is None:
            continue
        if ms < 0:
            if "delta" in key_l and str(key).lower().endswith("_ms"):
                seconds = round(ms / 1000.0, 3)
                container["delta_s"] = seconds
                container.update(enrich_seconds_value(seconds))
                abs_ms = abs(ms)
                container["delta_abs_ms"] = abs_ms
                container["delta_abs_s"] = round(abs_ms / 1000.0, 3)
            continue
        base = str(key)[:-3]
        is_lap_key = key_l.endswith("lap_time_ms") or (
            "lap_time" in key_l and "gap" not in key_l
        )
        if is_lap_key and 55_000 <= ms <= 125_000:
            extra = enrich_lap_ms(ms)
            container[f"{base}_s"] = extra["s"]
            container[f"{base}_lap_clock"] = extra["lap_clock"]
            container[f"{base}_spoken"] = extra["spoken_lap_time"]
            phrases.extend(lap_clock_aliases(extra["lap_clock"]))
            phrases.append(extra["spoken_lap_time"])
            if key_l == "last_lap_time_ms":
                container["spoken_lap_time"] = extra["lap_clock"]
        else:
            extra = enrich_gap_ms(ms)
            container[f"{base}_s"] = extra["s"]
            container[f"{base}_gap_s"] = extra["gap_s"]
            container[f"{base}_spoken_decimal"] = extra["spoken_gap_decimal"]
    if phrases:
        existing = container.get("spoken_phrases")
        if isinstance(existing, list):
            container["spoken_phrases"] = list(dict.fromkeys([*existing, *phrases]))
        else:
            container["spoken_phrases"] = list(dict.fromkeys(phrases))


def _enrich_weather_phrases(container: dict[str, Any]) -> None:
    rain = container.get("rain_percentage")
    if isinstance(rain, int) and 0 <= rain <= 100:
        phrases = [
            f"{rain} percent",
            f"{rain}%",
            f"Rain chance {rain} percent.",
        ]
        existing = container.get("spoken_phrases")
        if isinstance(existing, list):
            container["spoken_phrases"] = list(dict.fromkeys([*existing, *phrases]))
        else:
            container["spoken_phrases"] = list(dict.fromkeys(phrases))
        container["spoken_rain_percent"] = f"{rain} percent"


def _attach_grounding_label(copy: dict[str, Any]) -> None:
    """Human/tool-visible binding so GPT and grounding cannot mix cars."""
    name = str(copy.get("name") or "")
    result = copy.get("result") if isinstance(copy.get("result"), dict) else {}
    if name == "get_gap":
        to = str(result.get("to") or "")
        target = result.get("target_name")
        if to == "leader" or (target is None and to == "leader"):
            copy["grounding_label"] = "gap_to_leader"
            gs = result.get("gap_s")
            if gs is not None:
                result["grounding_phrase"] = f"Gap to the leader: {gs} s"
        elif target:
            label = f"gap_to_{target}"
            copy["grounding_label"] = label
            gs = result.get("gap_s")
            if gs is not None:
                result["grounding_phrase"] = f"Gap to {target}: {gs} s"
        elif to == "ahead":
            copy["grounding_label"] = "gap_to_car_ahead"
        elif to == "behind":
            copy["grounding_label"] = "gap_to_car_behind"
    elif name == "get_driver":
        driver = result.get("driver") if isinstance(result.get("driver"), dict) else {}
        dname = driver.get("name") or result.get("name")
        if dname:
            copy["grounding_label"] = f"driver_{dname}"
    elif name == "opponent_recent_laps":
        dname = result.get("driver_name") or result.get("name")
        if dname:
            copy["grounding_label"] = f"laps_{dname}"
    elif name == "get_player_lap_history":
        copy["grounding_label"] = "player_laps"
    elif name == "compare_lap_times":
        copy["grounding_label"] = "compare_laps"
        result = copy.get("result") if isinstance(copy.get("result"), dict) else {}
        dname = (result.get("rival") or {}).get("name") if isinstance(result.get("rival"), dict) else None
        if dname:
            copy["grounding_label"] = f"compare_laps_{dname}"
    elif name == "get_gap_trend":
        target = str(result.get("target") or "ahead")
        copy["grounding_label"] = f"gap_trend_{target}"


def enrich_tool_row_for_grounding(row: Mapping[str, Any]) -> dict[str, Any]:
    copy = dict(row)
    for part_key in ("result", "basis"):
        part = copy.get(part_key)
        if isinstance(part, dict):
            enriched = dict(part)
            patch_ms_fields(enriched)
            _enrich_weather_phrases(enriched)
            copy[part_key] = enriched
    _attach_grounding_label(copy)
    return copy