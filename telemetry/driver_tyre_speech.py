"""Per-session tyre names for driver-facing radio and talkback.

Internal strategy, models and storage keep F1 actual C-codes (16=C5 … 22=C6).
Drivers hear softs / mediums / hards / inters / wets (lowercase) for this session only.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping, Optional, Sequence

from telemetry.feature_validator import COMPOUND_NAMES
from telemetry.pit_window_radio import tyre_label
DRY_CODES: tuple[int, ...] = (16, 17, 18, 19, 20, 21, 22)
INTER_COMPOUND = 7
WET_COMPOUND = 8

_C_SPOKEN = re.compile(r"\bC([0-6])\b", re.I)
_C_TOKEN_RE = re.compile(r"^c[0-6]$", re.I)
_UNMAPPED_COMPOUND_PHRASE = "the planned tyre"
_LAP_PLAN = re.compile(r"\blap\s+(\d{1,3})\b", re.I)

_WET_ACTUAL = frozenset({INTER_COMPOUND, WET_COMPOUND})

_SPEECH = {
    "softs": "softs",
    "mediums": "mediums",
    "hards": "hards",
    "inters": "inters",
    "wets": "wets",
}
_PLAN_WORD = {
    "softs": "soft",
    "mediums": "medium",
    "hards": "hard",
    "inters": "inter",
    "wets": "wet",
}
_RADIO_SHORT = {
    "softs": "soft",
    "mediums": "medium",
    "hards": "hard",
    "inters": "inter",
    "wets": "wet",
}

# Name tokens → softs / mediums / …
_SPOKEN_TO_SLOT = {
    "soft": "softs",
    "softs": "softs",
    "morbida": "softs",
    "morbide": "softs",
    "medium": "mediums",
    "mediums": "mediums",
    "media": "mediums",
    "medie": "mediums",
    "hard": "hards",
    "hards": "hards",
    "dura": "hards",
    "dure": "hards",
    "inter": "inters",
    "inters": "inters",
    "intermediate": "inters",
    "intermediates": "inters",
    "intermedia": "inters",
    "intermedie": "inters",
    "wet": "wets",
    "wets": "wets",
    "bagnata": "wets",
    "bagnato": "wets",
    "bagnate": "wets",
}

_C_TOKEN_TO_ACTUAL = {
    "c0": 21,
    "c1": 20,
    "c2": 19,
    "c3": 18,
    "c4": 17,
    "c5": 16,
    "c6": 22,
}

_REGISTRY_LOCK = threading.Lock()
_REGISTRY: dict[str, SessionTyreMap] = {}


def _int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _c_suffix(actual: int) -> Optional[int]:
    name = COMPOUND_NAMES.get(int(actual))
    if not name or not str(name).upper().startswith("C"):
        return None
    try:
        return int(str(name)[1:])
    except ValueError:
        return None


def is_driver_c_token(text: Any) -> bool:
    raw = str(text or "").strip()
    if not raw:
        return False
    if _C_TOKEN_RE.match(raw):
        return True
    return actual_from_c_label(raw) is not None


def unmapped_compound_phrase() -> str:
    """Driver-facing wording when this session has no name for a compound yet."""
    return _UNMAPPED_COMPOUND_PHRASE


def actual_from_c_label(label: str) -> Optional[int]:
    raw = str(label or "").strip().upper()
    if not raw.startswith("C") or len(raw) != 2:
        return None
    return _C_TOKEN_TO_ACTUAL.get(raw.lower())


def label_from_visual(visual: Optional[int]) -> Optional[str]:
    if visual is None:
        return None
    return tyre_label(int(visual))


@dataclass
class SessionTyreMap:
    """Maps actual compound code → session slot (softs, mediums, …)."""

    actual_to_slot: dict[int, str] = field(default_factory=dict)
    dry_actuals: set[int] = field(default_factory=set)

    def observe_pair(self, actual: int, visual: int) -> None:
        actual_i = int(actual)
        visual_i = int(visual)
        if actual_i <= 0:
            return
        if actual_i in _WET_ACTUAL:
            slot = tyre_label(actual_i) or label_from_visual(visual_i)
            if slot:
                self.actual_to_slot[actual_i] = slot
            return
        slot = label_from_visual(visual_i)
        if slot:
            self.actual_to_slot[actual_i] = slot
            if actual_i in DRY_CODES:
                self.dry_actuals.add(actual_i)

    def ingest_labels(self, labels: Optional[Mapping[Any, Any]]) -> None:
        if not isinstance(labels, Mapping):
            return
        for key, value in labels.items():
            code = _int(key)
            if code is None:
                continue
            slot = str(value or "").strip().lower()
            if not slot:
                continue
            self.actual_to_slot[code] = slot
            if code in DRY_CODES:
                self.dry_actuals.add(code)

    def slot_for_actual(self, actual: Optional[int], *, visual: Optional[int] = None) -> Optional[str]:
        if actual is None:
            return label_from_visual(visual)
        code = int(actual)
        if code in self.actual_to_slot:
            return self.actual_to_slot[code]
        if visual is not None:
            slot = label_from_visual(visual)
            if slot:
                return slot
        if code in _WET_ACTUAL:
            return tyre_label(code)
        return self._fallback_slot(code)

    def _fallback_slot(self, actual: int) -> Optional[str]:
        if actual in _WET_ACTUAL:
            return tyre_label(actual)
        pool = sorted(self.dry_actuals)
        if not pool or actual not in pool:
            return None
        ranked = sorted(pool, key=lambda c: (_c_suffix(c) if _c_suffix(c) is not None else 99))
        if len(ranked) == 1:
            return "mediums"
        if len(ranked) == 2:
            return "softs" if actual == ranked[-1] else "hards"
        index = ranked.index(actual) if actual in ranked else None
        if index is None:
            return None
        if len(ranked) == 3:
            return ("hards", "mediums", "softs")[index]
        # More than three dry compounds: keep soft/hard ends, bucket the middle.
        if index == 0:
            return "hards"
        if index == len(ranked) - 1:
            return "softs"
        return "mediums"

    def to_label_dict(self) -> dict[str, str]:
        return {str(k): v for k, v in sorted(self.actual_to_slot.items())}

    def actual_for_spoken(self, token: Any) -> Optional[int]:
        if token is None:
            return None
        raw = str(token).strip().lower().replace(" tyres", "").replace("tyre", "").replace("tyres", "").strip()
        if raw in _C_TOKEN_TO_ACTUAL:
            return _C_TOKEN_TO_ACTUAL[raw]
        slot = _SPOKEN_TO_SLOT.get(raw)
        if slot:
            for code, name in self.actual_to_slot.items():
                if name == slot:
                    return code
        return None


def get_session_map(session_uid: Any = None) -> SessionTyreMap:
    key = str(session_uid if session_uid not in (None, "", 0) else "__default__")
    with _REGISTRY_LOCK:
        if key not in _REGISTRY:
            _REGISTRY[key] = SessionTyreMap()
        return _REGISTRY[key]


def clear_session_map(session_uid: Any) -> None:
    with _REGISTRY_LOCK:
        _REGISTRY.pop(str(session_uid), None)


def clear_all_session_maps() -> None:
    with _REGISTRY_LOCK:
        _REGISTRY.clear()


def map_from_labels(labels: Optional[Mapping[Any, Any]]) -> SessionTyreMap:
    out = SessionTyreMap()
    out.ingest_labels(labels)
    return out


def resolve_map(
    *,
    session_uid: Any = None,
    strategy: Optional[Mapping[str, Any]] = None,
    telemetry: Optional[Mapping[str, Any]] = None,
    labels: Optional[Mapping[Any, Any]] = None,
) -> SessionTyreMap:
    merged = SessionTyreMap()
    if labels:
        merged.ingest_labels(labels)
    if session_uid is not None:
        merged.actual_to_slot.update(get_session_map(session_uid).actual_to_slot)
        merged.dry_actuals.update(get_session_map(session_uid).dry_actuals)
        for code, slot in get_session_map(session_uid).actual_to_slot.items():
            merged.actual_to_slot.setdefault(code, slot)
    if isinstance(strategy, Mapping):
        basis = strategy.get("cost_basis") if isinstance(strategy.get("cost_basis"), Mapping) else {}
        merged.ingest_labels(basis.get("tyre_labels"))
    if isinstance(telemetry, Mapping):
        learn_from_telemetry(telemetry, session_uid=session_uid, into=merged)
    return merged


def learn_from_telemetry(
    telemetry: Mapping[str, Any],
    *,
    session_uid: Any = None,
    into: Optional[SessionTyreMap] = None,
) -> SessionTyreMap:
    target = into or get_session_map(session_uid)
    tyres = telemetry.get("tyre_data") if isinstance(telemetry.get("tyre_data"), Mapping) else {}
    actual = _int(tyres.get("tyre_compound_actual"))
    visual = _int(tyres.get("tyre_compound_visual"))
    if actual and visual:
        target.observe_pair(actual, visual)
    rows = telemetry.get("cars_compounds")
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            a = _int(row.get("tyre_compound_actual"))
            v = _int(row.get("tyre_compound_visual"))
            if a and v:
                target.observe_pair(a, v)
    if session_uid is not None and into is None:
        with _REGISTRY_LOCK:
            _REGISTRY[str(session_uid)] = target
    return target


def learn_from_pit_sets(tyre_sets: Sequence[Any], *, session_uid: Any = None) -> None:
    target = get_session_map(session_uid)
    for row in tyre_sets:
        compound = getattr(row, "compound", None)
        visual = getattr(row, "visual_compound", None)
        if compound is None and isinstance(row, Mapping):
            compound = row.get("compound") or row.get("actual_compound")
            visual = row.get("visual_compound") or row.get("visual")
        a = _int(compound)
        v = _int(visual)
        if a and v:
            target.observe_pair(a, v)


Style = Literal["speech", "plan", "radio_short", "radio_plural", "title"]


def driver_compound_name(
    actual: Optional[int],
    *,
    visual: Optional[int] = None,
    labels: Optional[Mapping[Any, Any]] = None,
    session_uid: Any = None,
    strategy: Optional[Mapping[str, Any]] = None,
    style: Style = "speech",
) -> Optional[str]:
    tyre_map = resolve_map(session_uid=session_uid, strategy=strategy, labels=labels)
    slot = tyre_map.slot_for_actual(_int(actual), visual=_int(visual))
    if not slot:
        return None
    if style in ("speech", "title", "radio_plural"):
        return _SPEECH.get(slot, slot)
    if style == "plan":
        return _PLAN_WORD.get(slot, slot)
    if style == "radio_short":
        return _RADIO_SHORT.get(slot, slot)
    return slot


def session_compound_slot(
    strategy: Optional[Mapping[str, Any]],
    *,
    actual: Optional[int] = None,
    c_label: Optional[str] = None,
) -> Optional[str]:
    """Resolve operational softs/mediums/hards for pit-window stability."""
    if actual is None and c_label:
        actual = actual_from_c_label(str(c_label))
    if actual is None:
        return None
    basis = strategy.get("cost_basis") if isinstance(strategy, Mapping) else {}
    labels: dict[str, str] = {}
    if isinstance(basis, Mapping):
        raw = basis.get("tyre_labels")
        if isinstance(raw, Mapping):
            labels.update({str(k): str(v) for k, v in raw.items()})
        from telemetry.strategy_sim import _ordinal_tyre_labels

        models = basis.get("models") if isinstance(basis.get("models"), Mapping) else {}
        codes: list[int] = []
        for key in models:
            try:
                codes.append(int(key))
            except (TypeError, ValueError):
                continue
        if codes:
            labels = {**_ordinal_tyre_labels(codes), **labels}
    tyre_map = map_from_labels(labels)
    slot = tyre_map.slot_for_actual(int(actual))
    return slot if slot in {"softs", "mediums", "hards", "inters", "wets"} else None


def replace_c_codes_in_text(
    text: Any,
    *,
    session_uid: Any = None,
    strategy: Optional[Mapping[str, Any]] = None,
    labels: Optional[Mapping[Any, Any]] = None,
) -> str:
    raw = str(text or "")
    if not raw or not _C_SPOKEN.search(raw):
        return raw
    tyre_map = resolve_map(session_uid=session_uid, strategy=strategy, labels=labels)

    def _sub(match: re.Match[str]) -> str:
        actual = actual_from_c_label(f"C{match.group(1)}")
        if actual is None:
            return match.group(0)
        word = driver_compound_name(
            actual, session_uid=session_uid, strategy=strategy, labels=labels, style="plan"
        )
        return word or match.group(0)

    return _C_SPOKEN.sub(_sub, raw)


def driver_plan_text(
    plan: Optional[Mapping[str, Any]],
    *,
    session_uid: Any = None,
    strategy: Optional[Mapping[str, Any]] = None,
    labels: Optional[Mapping[Any, Any]] = None,
) -> Optional[str]:
    if not plan or not plan.get("stops"):
        return "no stop" if plan is not None else None
    tyre_map = resolve_map(session_uid=session_uid, strategy=strategy, labels=labels)
    bits: list[str] = []
    for stop in plan["stops"]:
        if not isinstance(stop, dict):
            continue
        lap = stop.get("lap")
        actual = _int(stop.get("compound"))
        if actual is None:
            actual = actual_from_c_label(str(stop.get("compound_name") or ""))
        word = (
            driver_compound_name(
                actual, session_uid=session_uid, strategy=strategy, labels=labels, style="plan"
            )
            if actual is not None
            else None
        )
        if word is None:
            word = str(stop.get("compound_name") or stop.get("compound") or "").strip()
            word = replace_c_codes_in_text(word, session_uid=session_uid, strategy=strategy)
        if lap is None:
            continue
        bits.append(f"lap {lap} {word}")
    text = ", ".join(bits)
    if plan.get("repair_front_wing"):
        text += ", new wing"
    return text or None


def driver_facing_plan_line(
    plan: Any,
    *,
    session_uid: Any = None,
    strategy: Optional[Mapping[str, Any]] = None,
    labels: Optional[Mapping[Any, Any]] = None,
) -> str:
    if not plan:
        return ""
    if isinstance(plan, Mapping):
        spoken = driver_plan_text(plan, session_uid=session_uid, strategy=strategy, labels=labels)
        return spoken or ""
    return replace_c_codes_in_text(plan, session_uid=session_uid, strategy=strategy, labels=labels)


def speak_plan_line(
    plan: Any,
    strategy: Optional[Mapping[str, Any]] = None,
    *,
    live_lap: Optional[int] = None,
) -> str:
    text = str(plan or "").strip()
    if not text or text == "no stop":
        return text
    labels = None
    if isinstance(strategy, Mapping):
        basis = strategy.get("cost_basis") if isinstance(strategy.get("cost_basis"), Mapping) else {}
        labels = basis.get("tyre_labels")
    if live_lap is not None and isinstance(strategy, Mapping):
        from telemetry.strategy_stops import upcoming_stops

        upcoming = upcoming_stops(strategy.get("stops"), int(live_lap))
        if upcoming:
            line = driver_plan_text({"stops": upcoming}, strategy=strategy, labels=labels)
            if line and line != "no stop":
                first = upcoming[0]
                try:
                    lap_n = int(first.get("lap"))
                except (KeyError, TypeError, ValueError):
                    lap_n = None
                slot = None
                actual = first.get("compound")
                try:
                    actual = int(actual) if actual is not None else None
                except (TypeError, ValueError):
                    actual = None
                if actual is not None:
                    slot = driver_compound_name(actual, strategy=strategy, labels=labels, style="plan")
                elif isinstance(first.get("compound_name"), str):
                    slot = str(first["compound_name"]).strip().lower()
                tyre_phrase = None
                if slot in _SPEECH:
                    tyre_phrase = {
                        "softs": "soft tyres",
                        "mediums": "medium tyres",
                        "hards": "hard tyres",
                        "inters": "intermediates",
                        "wets": "wets",
                    }.get(slot, f"{_SPEECH[slot]} tyres")
                lap_bit = f" on lap {lap_n}" if lap_n is not None else ""
                if tyre_phrase:
                    return f"The plan stops{lap_bit} for {tyre_phrase}."
                return f"The plan is {line}."
    if not _C_SPOKEN.search(text) and not _LAP_PLAN.search(text):
        return text
    spoken = driver_facing_plan_line(text, strategy=strategy, labels=labels)
    lap = _LAP_PLAN.search(text)
    lap_bit = f" on lap {lap.group(1)}" if lap else ""
  # Prefer explicit recommended tyre when the whole plan names one compound.
    slot = None
    if isinstance(strategy, Mapping):
        slot = str(strategy.get("recommended_tyre") or "").strip().lower() or None
    if slot in _SPEECH:
        tyre_phrase = {
            "softs": "soft tyres",
            "mediums": "medium tyres",
            "hards": "hard tyres",
            "inters": "intermediates",
            "wets": "wets",
        }.get(slot, f"{_SPEECH[slot]} tyres")
        return f"The plan stops{lap_bit} for {tyre_phrase}."
    if spoken and not _C_SPOKEN.search(spoken):
        return f"The plan is {spoken}."
    return "The plan is set. This session has no soft, medium, or hard name for the next compound yet."


__all__ = [
    "SessionTyreMap",
    "actual_from_c_label",
    "clear_session_map",
    "driver_compound_name",
    "session_compound_slot",
    "driver_facing_plan_line",
    "driver_plan_text",
    "get_session_map",
    "learn_from_pit_sets",
    "learn_from_telemetry",
    "map_from_labels",
    "is_driver_c_token",
    "replace_c_codes_in_text",
    "resolve_map",
    "speak_plan_line",
    "unmapped_compound_phrase",
]