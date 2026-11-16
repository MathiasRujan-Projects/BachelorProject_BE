"""Coverage check and grounded deterministic composer for multi-part answers."""
from __future__ import annotations

import re
from typing import Any, Mapping, Optional, Sequence

from telemetry.engineer_v2.conversation import speak_quantity, speak_seconds

_COVERAGE: dict[str, re.Pattern[str]] = {
    "gap_ahead": re.compile(
        r"\b(ahead|front|davanti)\b.*\b(second|seconds|punto|gap|distacco|distanza)\b"
        r"|\b(gap|distacco|distanza)\b.*\b(ahead|front|davanti)\b",
        re.I,
    ),
    "gap_behind": re.compile(
        r"\b(behind|dietro)\b.*\b(second|seconds|punto|gap|distacco|distanza)\b"
        r"|\b(gap|distacco|distanza)\b.*\b(behind|dietro)\b",
        re.I,
    ),
    "tyre_wear": re.compile(r"\b(wear|percent|tyre|tire|gomm|usura)\b", re.I),
    "opponent_compound_ahead": re.compile(
        r"\b(compound|soft|medium|hard|inter|wet|c\d|gomm|morbid|medi|dur)\b",
        re.I,
    ),
    "opponent_compound_behind": re.compile(
        r"\b(compound|soft|medium|hard|inter|wet|c\d|gomm|morbid|medi|dur)\b",
        re.I,
    ),
    "fuel_margin": re.compile(r"\b(fuel|lap|margin|benzin)\b", re.I),
    "pit_window": re.compile(r"\b(pit|window|box|lap)\b", re.I),
}

_UNAVAILABLE_EN = {
    "gap_ahead": "Gap ahead is not available.",
    "gap_behind": "Gap behind is not available.",
    "tyre_wear": "Tyre wear is not available.",
    "opponent_compound_ahead": "Opponent compound ahead is not available.",
    "opponent_compound_behind": "Opponent compound behind is not available.",
    "fuel_margin": "Fuel margin is not available.",
    "pit_window": "Pit window is not available.",
}

_UNAVAILABLE_IT = {
    "gap_ahead": "Distanza davanti non disponibile.",
    "gap_behind": "Distanza dietro non disponibile.",
    "tyre_wear": "Usura gomme non disponibile.",
    "opponent_compound_ahead": "Gomme davanti non disponibili.",
    "opponent_compound_behind": "Gomme dietro non disponibili.",
    "fuel_margin": "Margine benzina non disponibile.",
    "pit_window": "Finestra pit non disponibile.",
}


def _slot_covered(text: str, slot: str) -> bool:
    pattern = _COVERAGE.get(slot)
    if pattern is not None:
        return bool(pattern.search(text))
    return False


def uncovered_slots(spoken: str, slots: Sequence[str]) -> list[str]:
    text = " ".join(str(spoken or "").split())
    missing: list[str] = []
    for slot in slots:
        if not _slot_covered(text, slot):
            missing.append(slot)
    return missing


def _row_by_name(tool_rows: Sequence[Mapping[str, Any]], name: str) -> Optional[dict[str, Any]]:
    for row in tool_rows:
        if str(row.get("name") or "") == name:
            return dict(row)
    return None


def _result(row: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    if not row or not row.get("available"):
        return {}
    result = row.get("result")
    return dict(result) if isinstance(result, dict) else {}


def _num(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return number


def _compound_label(raw: Any) -> str:
    label = str(raw or "").strip()
    if re.fullmatch(r"\d+", label):
        return f"C{label}"
    if re.fullmatch(r"c\d", label, re.I):
        return label.upper()
    return label or "compound"


def _ahead_car(cars: Sequence[Mapping[str, Any]], player_position: Optional[int]) -> Optional[dict[str, Any]]:
    if player_position is None:
        return None
    best: Optional[dict[str, Any]] = None
    best_pos = player_position
    for car in cars:
        if not isinstance(car, dict):
            continue
        pos = car.get("position")
        try:
            pos_i = int(pos)
        except (TypeError, ValueError):
            continue
        if pos_i < best_pos and (best is None or pos_i > int(best.get("position") or 0)):
            best = car
            best_pos = pos_i
    return best


def _behind_car(cars: Sequence[Mapping[str, Any]], player_position: Optional[int]) -> Optional[dict[str, Any]]:
    if player_position is None:
        return None
    best: Optional[dict[str, Any]] = None
    best_pos = player_position
    for car in cars:
        if not isinstance(car, dict):
            continue
        pos = car.get("position")
        try:
            pos_i = int(pos)
        except (TypeError, ValueError):
            continue
        if pos_i > best_pos and (best is None or pos_i < int(best.get("position") or 999)):
            best = car
            best_pos = pos_i
    return best


def _player_position(tool_rows: Sequence[Mapping[str, Any]]) -> Optional[int]:
    state = _result(_row_by_name(tool_rows, "current_race_state"))
    pos = state.get("position")
    try:
        return int(pos)
    except (TypeError, ValueError):
        return None


def _phrase_slot(slot: str, tool_rows: Sequence[Mapping[str, Any]], *, language: str) -> str:
    unavailable = _UNAVAILABLE_IT if language == "it" else _UNAVAILABLE_EN
    telemetry = _result(_row_by_name(tool_rows, "relevant_telemetry"))
    tyres = _result(_row_by_name(tool_rows, "tyre_state"))
    opponents = _result(_row_by_name(tool_rows, "opponent_recent_laps"))
    cars = opponents.get("cars") if isinstance(opponents.get("cars"), list) else []
    player_pos = _player_position(tool_rows)

    if slot == "gap_ahead":
        ms = _num(telemetry.get("gap_ahead_ms"))
        if ms is None:
            return unavailable[slot]
        spoken = speak_seconds(ms / 1000.0)
        if language == "it":
            return f"Distanza davanti {spoken}."
        return f"Gap ahead is {spoken}."

    if slot == "gap_behind":
        ms = _num(telemetry.get("gap_behind_ms"))
        if ms is None:
            return unavailable[slot]
        spoken = speak_seconds(ms / 1000.0)
        if language == "it":
            return f"Distanza dietro {spoken}."
        return f"Gap behind is {spoken}."

    if slot == "tyre_wear":
        wear = _num(tyres.get("tyre_wear"))
        if wear is None:
            return unavailable[slot]
        spoken = speak_quantity(wear)
        if language == "it":
            return f"Usura {spoken} percento."
        return f"Tyre wear is {spoken} percent."

    if slot == "opponent_compound_ahead":
        car = _ahead_car(cars, player_pos)
        compound = car.get("compound_actual") if isinstance(car, dict) else None
        if compound is None:
            return unavailable[slot]
        label = _compound_label(compound)
        if language == "it":
            return f"Gomme davanti {label}."
        return f"Car ahead on {label}."

    if slot == "opponent_compound_behind":
        car = _behind_car(cars, player_pos)
        compound = car.get("compound_actual") if isinstance(car, dict) else None
        if compound is None:
            return unavailable[slot]
        label = _compound_label(compound)
        if language == "it":
            return f"Gomme dietro {label}."
        return f"Car behind on {label}."

    if slot == "fuel_margin":
        laps = _num(telemetry.get("fuel_margin"))
        if laps is None:
            laps = _num(telemetry.get("fuel_surplus_laps"))
        if laps is None:
            return unavailable[slot]
        spoken = speak_quantity(abs(laps))
        if laps < 0:
            if language == "it":
                return f"Carburante: manca {spoken} giri sulla distanza."
            return f"Fuel short by {spoken} laps on the distance."
        if language == "it":
            return f"Carburante: più {spoken} giri sulla distanza."
        return f"Plus {spoken} laps over the distance."

    if slot == "pit_window":
        pit = _result(_row_by_name(tool_rows, "pit_window"))
        first = pit.get("first_lap")
        last = pit.get("last_lap")
        if first is None or last is None:
            return unavailable[slot]
        if language == "it":
            return f"Finestra pit giri {first}–{last}."
        return f"Pit window laps {first} to {last}."

    return unavailable.get(slot, "Not available.")


def compose_multipart_answer(
    slots: Sequence[str],
    tool_rows: Sequence[Mapping[str, Any]],
    *,
    language: str = "en",
) -> str:
    parts = [_phrase_slot(slot, tool_rows, language=language) for slot in slots]
    return " ".join(part for part in parts if part).strip()