"""Answer a driver question from RaceFacts.

The sentence is a template. Every number in it is a fresh fact or a calculation
named below. A missing fact is said as "I don't have ... right now". Phase 5
is quoted only when ``decision_fresh`` is true, and only as ``action`` and
``reason``, spoken in natural radio wording, never as raw codes such as
``BOX`` or ``STAY_OUT``. This module does not call a planner and does not
use the network.

Pace direction uses the two last-lap facts when both exist: the shorter lap is
faster. A lone ``pace_delta_per_lap_ms`` is read as his lap minus our lap, so
a negative stamp means he is faster. Gap trend is current minus previous, so
a negative ``gap_*_trend_s`` means the gap got smaller.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from telemetry.engineer_v2.contract import (
    AUDIO_DYNAMIC,
    PRIORITY_CONVERSATION,
    REFERENT_CAR_AHEAD,
    REFERENT_CAR_BEHIND,
    REFERENT_PIT,
    REFERENT_TYRES,
    CarRef,
    Dialogue,
    Fact,
    RaceFacts,
    SpokenFact,
    Utterance,
    make_logical_key,
)
from telemetry.engineer_v2.llm import (
    CAR_AHEAD,
    CAR_BEHIND,
    ERS,
    EXTEND_STINT,
    FUEL,
    FULL_UPDATE,
    GAP_AHEAD,
    GAP_BEHIND,
    LAPS_REMAINING,
    PACE,
    PACE_AHEAD,
    PACE_BEHIND,
    POSITION,
    RACE_CONTROL,
    REPEAT,
    SHOULD_BOX,
    TYRE_STATUS,
    UNKNOWN,
    WEATHER,
    FakeLlm,
    LlmProvider,
    phrasing_grounded,
    provider_from_config,
)
from telemetry.spoken_text import speak_phase5_action
from telemetry.engineer_v2.weather_speech import (
    forecast_question,
    is_specific_weather_question,
    snap_from_value,
    speak_weather_answer,
    weather_unavailable_phrase,
)

# A negative pace_delta_per_lap_ms means the other car is faster.
FASTER_IF_NEGATIVE = True

_HELD = "The call isn't current. I have not changed the plan."
_STALE = "The call isn't current."
_UNQUOTED = frozenset(
    {"", "missing", "stale", "estimated_from_distance", "different_lap", "unclocked", "unknown"}
)
_ONES = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
_TEENS = (
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
)
_TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_WEATHER = {
    0: "Clear.",
    1: "Light cloud.",
    2: "Overcast.",
    3: "Light rain.",
    4: "Heavy rain.",
    5: "Storm.",
}
_SAFETY = {
    0: "No safety car.",
    "none": "No safety car.",
    "green": "Green flag.",
    "sc": "Safety car.",
    "safety car": "Safety car.",
    "safety_car": "Safety car.",
    1: "Safety car.",
    "vsc": "Virtual safety car.",
    "virtual safety car": "Virtual safety car.",
    2: "Virtual safety car.",
    "red": "Red flag.",
    "red flag": "Red flag.",
    "yellow": "Yellow flag.",
    "formation": "Formation lap.",
    3: "Formation lap.",
}
_ADVICE = re.compile(r"\b(box|boxing|pit|pitting|stay out)\b", re.I)
_ACTION_TOKEN = re.compile(r"\b(BOX|STAY_OUT)\b")
_PIT_INFORMATIONAL = re.compile(
    r"\bpit (?:window|stop|lane|entry|exit|strategy|crew|loss)\b",
    re.I,
)
_PIT_IMPERATIVE_RESIDUAL = re.compile(
    r"\b(?:pit(?:ting|s)?|come in|rientra|rientrare)\b",
    re.I,
)
_PREDICTION_Q = re.compile(r"\b(predict(?:ion|ed|ions|s)?|ridge|model)\b", re.I)
# Live tyre wear is quoted only when its packet stamp is inside this window.
TYRE_MAX_AGE_S = 5.0


@dataclass(frozen=True)
class _Draft:
    text: str
    facts_used: tuple[str, ...] = ()
    say_unknown: tuple[str, ...] = ()
    topic: str = ""
    referent: Optional[str] = None
    spoken: tuple[tuple[str, Any], ...] = ()

    def with_text(self, text: str) -> _Draft:
        return _Draft(text, self.facts_used, self.say_unknown, self.topic, self.referent, self.spoken)


def _round_half_up(value: float) -> int:
    if value >= 0:
        return int(math.floor(value + 0.5))
    return int(math.ceil(value - 0.5))


def speak_int(number: int) -> str:
    value = int(number)
    if value < 0:
        return "minus " + speak_int(-value)
    if value < 10:
        return _ONES[value]
    if value < 20:
        return _TEENS[value - 10]
    if value < 100:
        ten, unit = divmod(value, 10)
        if unit == 0:
            return _TENS[ten]
        return f"{_TENS[ten]}-{_ONES[unit]}"
    if value == 100:
        return "one hundred"
    return str(value)


def speak_seconds(seconds: float) -> str:
    """Natural gap. 1.8 is 'one point eight seconds'. Under a second is tenths."""
    tenths = _round_half_up(abs(float(seconds)) * 10.0)
    if tenths < 10:
        if tenths <= 0:
            return "less than a tenth"
        unit = "tenth" if tenths == 1 else "tenths"
        return f"{speak_int(tenths)} {unit}"
    whole, frac = divmod(tenths, 10)
    if whole < 10:
        if frac == 0:
            unit = "second" if whole == 1 else "seconds"
            return f"{speak_int(whole)} {unit}"
        return f"{speak_int(whole)} point {speak_int(frac)} seconds"
    return f"{speak_int(_round_half_up(abs(float(seconds))))} seconds"


def speak_quantity(value: float) -> str:
    signed = float(value)
    tenths = _round_half_up(abs(signed) * 10.0)
    prefix = "minus " if signed < 0 else ""
    whole, frac = divmod(tenths, 10)
    if frac == 0:
        return prefix + speak_int(whole)
    return prefix + f"{speak_int(whole)} point {speak_int(frac)}"


def _finish(text: str) -> str:
    cleaned = " ".join(text.split())
    if not cleaned:
        return cleaned
    if cleaned[0].isalpha():
        cleaned = cleaned[0].upper() + cleaned[1:]
    if cleaned[-1] not in ".!?":
        cleaned += "."
    return cleaned


def _uniq(items: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    seen: list[str] = []
    for item in items:
        if item not in seen:
            seen.append(item)
    return tuple(seen)


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _source_quotable(source: Any) -> bool:
    text = str(source or "")
    if text in _UNQUOTED or "estimated" in text:
        return False
    return True


def _usable(facts: RaceFacts, name: str) -> Optional[Fact]:
    if name in set(facts.unknown or []):
        return None
    item = facts.fact(name)
    if item is None or not item.fresh or item.value is None:
        return None
    if not _source_quotable(item.source):
        return None
    return item


def _detail(facts: RaceFacts, car_name: str, detail: str) -> Optional[Fact]:
    dotted = f"{car_name}.{detail}"
    if dotted in set(facts.unknown or []):
        return None
    car = getattr(facts, car_name, None)
    if not isinstance(car, CarRef):
        return None
    item = getattr(car, detail, None)
    if not isinstance(item, Fact) or not item.fresh or item.value is None:
        return None
    if not _source_quotable(item.source):
        return None
    return item


def _seconds(fact: Fact) -> Optional[float]:
    number = _finite(fact.value)
    if number is None:
        return None
    if fact.unit == "ms":
        return number / 1000.0
    return number


def _millis(fact: Fact) -> Optional[int]:
    number = _finite(fact.value)
    if number is None:
        return None
    if fact.unit == "s":
        return _round_half_up(number * 1000.0)
    return _round_half_up(number)


def _lap_ms(fact: Optional[Fact]) -> Optional[int]:
    if fact is None:
        return None
    value = _millis(fact)
    if value is None or value < 40000 or value > 180000:
        return None
    return value


def _missing(
    noun: str,
    name: str,
    *,
    topic: str,
    referent: Optional[str] = None,
    also: tuple[str, ...] = (),
) -> _Draft:
    names = _uniq((name, *also))
    return _Draft(
        _finish(f"I don't have {noun} right now."),
        (),
        names,
        topic,
        referent,
        tuple(("missing", item) for item in names),
    )


def _car(facts: RaceFacts, side: str) -> Optional[CarRef]:
    item = getattr(facts, "car_behind" if side == "behind" else "car_ahead", None)
    return item if isinstance(item, CarRef) else None


def _referent(side: str) -> str:
    return REFERENT_CAR_BEHIND if side == "behind" else REFERENT_CAR_AHEAD


def _known_empty(facts: RaceFacts, side: str) -> Optional[_Draft]:
    car = _car(facts, side)
    topic = f"gap_{side}"
    referent = _referent(side)
    car_name = "car_behind" if side == "behind" else "car_ahead"
    if car is None:
        return None
    if side == "ahead" and car.source == "leading":
        return _Draft("You're leading. No car ahead.", (car_name,), (), topic, referent, ((car_name, "leading"),))
    if side == "behind" and car.source == "none":
        return _Draft("No car behind.", (car_name,), (), topic, referent, ((car_name, "none"),))
    if car.source == "different_lap":
        return _Draft(
            f"The car {side} is not on the same lap. I don't have a gap right now.",
            (car_name,),
            (f"gap_{side}_s",),
            topic,
            referent,
            ((car_name, "different_lap"),),
        )
    return None


def _trend_clause(seconds: float, *, behind: bool) -> Optional[str]:
    tenths = _round_half_up(abs(seconds) * 10.0)
    if tenths <= 0:
        return None
    closing = seconds < 0
    if behind:
        verb = "gaining" if closing else "dropping back"
    else:
        verb = "closing" if closing else "pulling away"
    if tenths < 10:
        unit = "tenth" if tenths == 1 else "tenths"
        amount = f"{speak_int(tenths)} {unit}"
    else:
        amount = speak_seconds(abs(seconds))
    return f"He's {verb} about {amount} a lap."


def _gap_text(facts: RaceFacts, side: str, *, person: bool) -> _Draft:
    empty = _known_empty(facts, side)
    if empty is not None:
        return empty
    name = f"gap_{side}_s"
    trend_name = f"gap_{side}_trend_s"
    topic = f"gap_{side}"
    referent = _referent(side)
    fact = _usable(facts, name)
    if fact is None:
        return _missing(f"the gap {side}", name, topic=topic, referent=referent)
    seconds = _seconds(fact)
    if seconds is None or seconds < 0:
        return _missing(f"the gap {side}", name, topic=topic, referent=referent)
    spoken = speak_seconds(seconds)
    if person:
        text = f"He's {spoken} back." if side == "behind" else f"He's {spoken} ahead."
    else:
        text = spoken
    used = [name]
    pairs: list[tuple[str, Any]] = [(name, fact.value)]
    trend = _usable(facts, trend_name)
    if trend is not None:
        trend_s = _seconds(trend)
        clause = None if trend_s is None else _trend_clause(trend_s, behind=side == "behind")
        if clause:
            text = f"{text}. {clause}"
            used.append(trend_name)
            pairs.append((trend_name, trend.value))
    car = _car(facts, side)
    car_name = "car_behind" if side == "behind" else "car_ahead"
    generic = {"car behind", "car ahead", "the car behind", "the car ahead"}
    if person and car is not None and car.fresh and isinstance(car.name, str) and car.name.strip():
        who = car.name.strip()
        if who.lower() not in generic:
            text = text.replace("He's", who + " is", 1).replace("he's", who + " is", 1)
        if car_name not in used:
            used.append(car_name)
        pairs.append((f"{car_name}.name", who))
    return _Draft(_finish(text), _uniq(used), (), topic if not person else car_name, referent, tuple(pairs))


def _pace_sentence(delta_ms: int, *, faster: bool) -> str:
    mag = abs(int(delta_ms))
    if mag < 50:
        return "He's matching us on the last lap."
    direction = "faster" if faster else "slower"
    tenths = _round_half_up(mag / 100.0)
    if tenths <= 0:
        return "He's matching us on the last lap."
    if tenths < 10:
        unit = "tenth" if tenths == 1 else "tenths"
        return f"About {speak_int(tenths)} {unit} a lap {direction}."
    return f"About {speak_seconds(mag / 1000.0)} a lap {direction}."


def format_car_behind_gain_per_lap(delta_ms: int) -> Optional[str]:
    """Spoken line when the car behind is faster by *delta_ms* on the last lap."""
    try:
        mag = int(delta_ms)
    except (TypeError, ValueError):
        return None
    if mag <= 0:
        return None
    if mag > 5000:
        return None
    if mag < 50:
        return None
    tenths = _round_half_up(mag / 100.0)
    if tenths < 10:
        unit = "tenth" if tenths == 1 else "tenths"
        return f"Car behind is gaining about {speak_int(tenths)} {unit} a lap."
    return f"Car behind is gaining about {speak_seconds(mag / 1000.0)} a lap."


def _pace(facts: RaceFacts, side: str) -> _Draft:
    empty = _known_empty(facts, side)
    if empty is not None:
        return empty
    car_name = "car_behind" if side == "behind" else "car_ahead"
    topic = f"pace_{side}"
    referent = _referent(side)
    his_fact = _detail(facts, car_name, "last_lap_ms")
    our_fact = _usable(facts, "player_last_lap_ms")
    delta_fact = _detail(facts, car_name, "pace_delta_per_lap_ms")
    his = _lap_ms(his_fact)
    ours = _lap_ms(our_fact)
    if his is not None and ours is not None:
        faster = his < ours
        mag = abs(his - ours)
        used = [f"{car_name}.last_lap_ms", "player_last_lap_ms"]
        pairs: list[tuple[str, Any]] = [
            (f"{car_name}.last_lap_ms", his_fact.value if his_fact is not None else his),
            ("player_last_lap_ms", our_fact.value if our_fact is not None else ours),
        ]
        stamped = None if delta_fact is None else _millis(delta_fact)
        if stamped is not None and abs(abs(stamped) - mag) <= 1:
            used.append(f"{car_name}.pace_delta_per_lap_ms")
            pairs.append((f"{car_name}.pace_delta_per_lap_ms", delta_fact.value if delta_fact else stamped))
        return _Draft(_pace_sentence(mag, faster=faster), _uniq(used), (), topic, referent, tuple(pairs))
    if delta_fact is not None:
        stamped = _millis(delta_fact)
        if stamped is not None:
            faster = stamped < 0 if FASTER_IF_NEGATIVE else stamped > 0
            return _Draft(
                _pace_sentence(stamped, faster=faster),
                (f"{car_name}.pace_delta_per_lap_ms",),
                (),
                topic,
                referent,
                ((f"{car_name}.pace_delta_per_lap_ms", delta_fact.value),),
            )
    return _missing(
        "his pace",
        f"{car_name}.last_lap_ms",
        topic=topic,
        referent=referent,
        also=(f"{car_name}.pace_delta_per_lap_ms", "player_last_lap_ms"),
    )


def _wear_number(value: Any) -> Optional[float]:
    number = _finite(value)
    if number is not None:
        return number
    if not isinstance(value, dict):
        return None
    for key in ("avg", "average", "wear", "wear_avg", "pct"):
        if key in value:
            found = _wear_number(value.get(key))
            if found is not None:
                return found
    nums = []
    for key, item in value.items():
        label = str(key).lower()
        if "wear" in label or label in {"fl", "fr", "rl", "rr"}:
            found = _finite(item)
            if found is not None:
                nums.append(found)
    if not nums:
        return None
    return sum(nums) / len(nums)


def tyre_stamp_fresh(telemetry: Optional[Mapping[str, Any]]) -> Optional[bool]:
    """Whether the tyre packet is under five seconds old.

    ``None`` means no telemetry was supplied, so the fact's own freshness stands.
    ``False`` means the stamp is missing, older than five seconds, or in the future.
    """
    if telemetry is None:
        return None
    if not isinstance(telemetry, Mapping):
        return False
    tyres = telemetry.get("tyre_data")
    stamp = tyres.get("timestamp") if isinstance(tyres, Mapping) else None
    if stamp is None:
        stamp = telemetry.get("cars_compounds_session_time")
    try:
        age = float(telemetry.get("session_time")) - float(stamp)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    return 0 <= age < TYRE_MAX_AGE_S


def _untouched_zero_fuel(number: float, telemetry: Optional[Mapping[str, Any]]) -> bool:
    """A zero fuel struct that was never filled is not an empty tank."""
    if number < 0 or number > 0:
        return False
    if not isinstance(telemetry, Mapping):
        return True
    fuel = telemetry.get("fuel")
    if not isinstance(fuel, Mapping):
        return True
    in_tank = _finite(fuel.get("in_tank"))
    capacity = _finite(fuel.get("capacity"))
    tank_empty = in_tank is None or in_tank <= 0
    capacity_empty = capacity is None or capacity <= 0
    return tank_empty and capacity_empty


def _untouched_zero_ers(number: float, telemetry: Optional[Mapping[str, Any]]) -> bool:
    """A zero store with no energy, deploy, or harvest is not a measured zero."""
    if number > 0:
        return False
    if not isinstance(telemetry, Mapping):
        return True
    battery = telemetry.get("battery")
    if not isinstance(battery, Mapping) or "ers_store_pct" not in battery:
        return True
    energy = _finite(battery.get("ers_store_energy")) or 0.0
    deployed = _finite(battery.get("ers_deployed_this_lap")) or 0.0
    harvest = (_finite(battery.get("ers_harvested_mguk")) or 0.0) + (
        _finite(battery.get("ers_harvested_mguh")) or 0.0
    )
    return energy <= 0 and deployed <= 0 and harvest <= 0


def _spoken_number(value: float) -> str:
    """Speak a validated number. Integers above one hundred stay digits so the value is not rewritten."""
    if abs(value - round(value)) < 1e-6:
        whole = int(round(value))
        if abs(whole) <= 100:
            return speak_int(whole)
        return str(whole)
    return speak_quantity(value)


def _compound_radio(raw: str) -> str:
    """Short compound name for the radio. Internal C-codes must not reach the driver."""
    label = " ".join(str(raw or "").split()).strip().rstrip(".")
    if re.fullmatch(r"C\d", label, re.I):
        from telemetry.driver_tyre_speech import actual_from_c_label, driver_compound_name

        spoken = driver_compound_name(actual_from_c_label(label), style="radio_short")
        if spoken:
            return spoken + "s" if not spoken.endswith("s") else spoken
        return "tyres"
    low = label.lower()
    if low in {"soft", "medium", "hard", "inter", "wet"}:
        return low + "s"
    return label


def _stint_clause(facts: RaceFacts, *, required: bool) -> tuple[str, tuple[str, ...], tuple[tuple[str, Any], ...]]:
    """Tyre life when the driver asked for it, or when a full update already has the number.

    A missing stint is said only when this question asked for that fact.
    """
    fact = _usable(facts, "tyre_laps_to_cliff")
    number = None if fact is None else _finite(fact.value)
    if fact is None or number is None or number < 0:
        if not required:
            return "", (), ()
        return (
            "Stint length is not available right now.",
            (),
            (("missing", "tyre_laps_to_cliff"),),
        )
    shown = _spoken_number(number)
    unit = "lap" if abs(number - 1.0) < 0.05 else "laps"
    return (
        f"Stint length is {shown} {unit}.",
        ("tyre_laps_to_cliff",),
        (("tyre_laps_to_cliff", fact.value),),
    )


def _tyres(facts: RaceFacts, *, extend: bool, hide: bool = False, stint_mode: str = "omit") -> _Draft:
    """One short radio sentence. ``stint_mode`` is omit, known, or required."""
    used: list[str] = []
    pairs: list[tuple[str, Any]] = []
    compound_name = ""
    wear_spoken = ""
    age_spoken = ""
    average = False
    compound = _usable(facts, "tyre_compound")
    if compound is not None and isinstance(compound.value, str) and compound.value.strip():
        compound_name = _compound_radio(compound.value)
        used.append("tyre_compound")
        pairs.append(("tyre_compound", compound.value))
    wear = _usable(facts, "tyre_wear")
    if wear is not None:
        number = _wear_number(wear.value)
        if number is not None:
            wear_spoken = speak_quantity(number)
            average = isinstance(wear.value, dict)
            used.append("tyre_wear")
            pairs.append(("tyre_wear", wear.value))
    age = _usable(facts, "tyre_age")
    if age is not None:
        number = _finite(age.value)
        if number is not None:
            laps = _round_half_up(number)
            unit = "lap" if laps == 1 else "laps"
            age_spoken = f"{speak_int(laps)} {unit}"
            used.append("tyre_age")
            pairs.append(("tyre_age", age.value))
    topic = "extend" if extend else "tyres"
    if hide:
        used = []
        pairs = []
        compound_name = ""
        wear_spoken = ""
        age_spoken = ""
    bits: list[str] = []
    if wear_spoken and compound_name:
        lead = "average " if average else ""
        bits.append(f"{lead}{wear_spoken} percent wear on the {compound_name}")
    elif wear_spoken:
        lead = "average " if average else ""
        bits.append(f"{lead}{wear_spoken} percent wear")
    elif compound_name:
        bits.append(compound_name)
    if age_spoken:
        bits.append(f"{age_spoken} in")
    parts = [f"Tyres, {', '.join(bits)}."] if bits else []
    if not hide and stint_mode in {"known", "required"}:
        stint, stint_used, stint_pairs = _stint_clause(facts, required=stint_mode == "required")
        if stint:
            parts.append(stint)
            used.extend(stint_used)
            pairs.extend(stint_pairs)
    if not parts:
        return _missing(
            "a tyre figure",
            "tyre_wear",
            topic=topic,
            referent=REFERENT_TYRES,
            also=("tyre_age", "tyre_compound"),
        )
    if extend:
        parts.append("I am not changing the call.")
    return _Draft(_finish(" ".join(parts)), _uniq(used), (), topic, REFERENT_TYRES, tuple(pairs))


# Known Phase 5 reason codes, spoken as plain radio wording. The sentence
# restates the code; it does not add a new fact.
_REASON_PLAIN = {
    "in_or_before_window": "The pit window is still open.",
    "window_closing": "The pit window is closing.",
    "mandatory": "The stop is mandatory.",
    "only_option": "It is the only option.",
    "cannot_stop_this_lap": "Cannot stop this lap.",
    "no_feasible_plan": "No feasible plan.",
    "no_stop": "No stop needed.",
    "early_stint": "It is early in the stint.",
}
_WINDOW_OPEN = re.compile(r"\bin or before window\b|\bwindow is still open\b", re.I)
_ACTION_LEAD = re.compile(
    r"^\s*(?:STAY_OUT|BOX|stay out|staying out|box this lap|box, box|box)\s*[.!,;:-]*\s*",
    re.I,
)


def _action_token(action: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", str(action).strip()).strip("_").upper()


def _speak_action(action: str) -> str:
    spoken = speak_phase5_action(action)
    if spoken:
        return _finish(spoken) if not spoken.endswith(".") else spoken
    raw = str(action).strip().replace("_", " ")
    return _finish(raw) if raw else raw


def _speak_reason(reason: str) -> str:
    """Plain-language restatement of a Phase 5 reason. Never emits underscores."""
    from telemetry.decision_reason_speech import decision_reason_is_internal

    raw = str(reason or "").strip()
    if not raw:
        return ""
    if decision_reason_is_internal(raw):
        return ""
    key = raw.replace(" ", "_").rstrip(".").lower()
    if key in _REASON_PLAIN:
        return _REASON_PLAIN[key]
    if _WINDOW_OPEN.search(raw.replace("_", " ")):
        return "The pit window is still open."
    leftover = _ACTION_LEAD.sub("", raw, count=1).strip()
    leftover = _ACTION_TOKEN.sub("", leftover)
    leftover = leftover.replace("_", " ")
    leftover = " ".join(leftover.split()).strip(" ,;:-")
    if not leftover:
        return ""
    if decision_reason_is_internal(leftover):
        return ""
    if _WINDOW_OPEN.search(leftover):
        return "The pit window is still open."
    return _finish(leftover)


def _naturalize_action_tokens(text: str) -> str:
    """Replace raw BOX / STAY_OUT tokens so they are never spoken as codes."""

    def _replace(match: re.Match[str]) -> str:
        token = match.group(1)
        if token == "STAY_OUT":
            return "Stay out"
        if token == "BOX":
            return "Box this lap"
        return token

    return _ACTION_TOKEN.sub(_replace, text)


def _quote_call(facts: RaceFacts) -> _Draft:
    if not facts.decision_fresh or not facts.action:
        return _Draft(
            _STALE,
            ("decision_fresh",),
            ("action", "reason"),
            "pit",
            REFERENT_PIT,
            (("decision_fresh", False),),
        )
    action = str(facts.action).strip()
    reason = "" if facts.reason is None else str(facts.reason).strip()
    lead = _speak_action(action)
    explanation = _speak_reason(reason) if reason else ""
    if explanation:
        text = _finish(f"{lead} {explanation}")
        used: tuple[str, ...] = ("action", "reason")
        unknown: tuple[str, ...] = ()
        pairs = (("action", facts.action), ("reason", facts.reason))
    else:
        text = lead if lead else _finish(action)
        used = ("action",)
        unknown = ("reason",)
        pairs = (("action", facts.action),)
    return _Draft(text, used, unknown, "pit", REFERENT_PIT, pairs)


def _fuel(facts: RaceFacts, telemetry: Optional[Mapping[str, Any]] = None, *, announce_margin_missing: bool = False) -> _Draft:
    parts: list[str] = []
    used: list[str] = []
    pairs: list[tuple[str, Any]] = []
    unknown: list[str] = []
    fact = _usable(facts, "fuel_surplus_laps")
    number = None if fact is None else _finite(fact.value)
    if fact is None or number is None or _untouched_zero_fuel(number, telemetry):
        parts.append("I don't have a fuel figure right now.")
        unknown.append("fuel_surplus_laps")
    elif number < 0:
        parts.append(f"Fuel is short by {speak_quantity(abs(number))} laps on the distance.")
        used.append("fuel_surplus_laps")
        pairs.append(("fuel_surplus_laps", fact.value))
    else:
        shown = speak_quantity(number)
        unit = "lap" if abs(number - 1.0) < 0.05 else "laps"
        parts.append(f"Plus {shown} {unit} over the distance.")
        used.append("fuel_surplus_laps")
        pairs.append(("fuel_surplus_laps", fact.value))
    margin = _usable(facts, "fuel_margin_laps")
    margin_n = None if margin is None else _finite(margin.value)
    if margin is not None and margin_n is not None:
        parts.append(f"Fuel margin is {speak_quantity(margin_n)} laps.")
        used.append("fuel_margin_laps")
        pairs.append(("fuel_margin_laps", margin.value))
    elif announce_margin_missing:
        parts.append("Fuel margin is not available right now.")
        unknown.append("fuel_margin_laps")
    return _Draft(_finish(" ".join(parts)), _uniq(used), _uniq(unknown), "fuel", None, tuple(pairs))


def _ers(facts: RaceFacts, telemetry: Optional[Mapping[str, Any]] = None) -> _Draft:
    fact = _usable(facts, "ers_pct")
    if fact is None:
        return _missing("an ERS figure", "ers_pct", topic="ers")
    number = _finite(fact.value)
    if number is None or _untouched_zero_ers(number, telemetry):
        return _missing("an ERS figure", "ers_pct", topic="ers")
    return _Draft(
        _finish(f"ERS is at {speak_quantity(number)} percent."),
        ("ers_pct",),
        (),
        "ers",
        None,
        (("ers_pct", fact.value),),
    )


def _position(facts: RaceFacts) -> _Draft:
    fact = _usable(facts, "position")
    if fact is None:
        return _missing("a position", "position", topic="position")
    number = _finite(fact.value)
    if number is None:
        return _missing("a position", "position", topic="position")
    place = _round_half_up(number)
    if place < 1:
        return _missing("a position", "position", topic="position")
    return _Draft(f"P{place}.", ("position",), (), "position", None, (("position", fact.value),))


def _laps(facts: RaceFacts) -> _Draft:
    """Laps still to run, including the current lap: total - live + 1.

    If the live lap is missing, completed laps already run are subtracted
    from the total instead.
    """
    total = _usable(facts, "total_laps")
    live = _usable(facts, "live_lap")
    completed = _usable(facts, "completed_lap")
    total_n = None if total is None else _finite(total.value)
    if total_n is None:
        return _missing("a lap count", "total_laps", topic="laps", also=("live_lap",))
    if live is not None and _finite(live.value) is not None:
        remaining = _round_half_up(total_n) - _round_half_up(_finite(live.value) or 0) + 1
        used = ("live_lap", "total_laps")
        pairs = (("live_lap", live.value), ("total_laps", total.value))
    elif completed is not None and _finite(completed.value) is not None:
        remaining = _round_half_up(total_n) - _round_half_up(_finite(completed.value) or 0)
        used = ("completed_lap", "total_laps")
        pairs = (("completed_lap", completed.value), ("total_laps", total.value))
    else:
        return _missing("a lap count", "live_lap", topic="laps", also=("total_laps",))
    if remaining < 1:
        return _missing("a lap count", "live_lap", topic="laps", also=("total_laps",))
    if remaining == 1:
        text = "This is the last lap."
    else:
        unit = "lap" if remaining == 1 else "laps"
        text = _finish(f"{speak_int(remaining)} {unit} remaining.")
    return _Draft(text, used, (), "laps", None, pairs)


def _weather_sentence(fact: Fact, *, forecast: bool) -> Optional[str]:
    """Speak a weather label that is already on the fact.

    A forecast question is answered only from a forecast string. The current
    condition is not offered as a forecast.
    """
    value = fact.value
    if forecast:
        if isinstance(value, str) and "forecast" in value.lower():
            return value.strip().rstrip(".") + "."
        return None
    if isinstance(value, str) and value.strip():
        return value.strip().rstrip(".") + "."
    if isinstance(value, dict):
        label = (
            value.get("condition")
            or value.get("label")
            or value.get("current_weather")
            or value.get("summary")
        )
        if not isinstance(label, str) or not label.strip():
            code = value.get("code")
            if isinstance(code, int) and code in _WEATHER:
                return _WEATHER[code]
            return None
        if isinstance(label, str) and label.strip():
            extra = ""
            track = value.get("track_temperature_c", value.get("track_temperature"))
            track_n = _finite(track)
            if track_n is not None:
                extra = f" Track {speak_quantity(track_n)} degrees."
            return label.strip().rstrip(".") + "." + extra
        return None
    if isinstance(value, int) and value in _WEATHER:
        return _WEATHER[value]
    return None


def _weather(facts: RaceFacts, question: str) -> _Draft:
    forecast = forecast_question(question)
    fact = _usable(facts, "weather")
    noun = "a forecast" if forecast else "the weather"
    if fact is None:
        return _missing(noun, "weather", topic="weather")
    snap = snap_from_value(fact.value)
    if snap is not None:
        grounded = speak_weather_answer(question, snap)
        if grounded:
            return _Draft(_finish(grounded), ("weather",), (), "weather", None, (("weather", fact.value),))
        if is_specific_weather_question(question):
            line = weather_unavailable_phrase(question)
            if line:
                return _Draft(_finish(line), (), ("weather",), "weather", None, ())
            return _missing(noun, "weather", topic="weather")
    if forecast or is_specific_weather_question(question):
        return _missing(noun, "weather", topic="weather")
    sentence = _weather_sentence(fact, forecast=False)
    if not sentence:
        return _missing(noun, "weather", topic="weather")
    return _Draft(_finish(sentence), ("weather",), (), "weather", None, (("weather", fact.value),))


def _race_control(facts: RaceFacts) -> _Draft:
    fact = _usable(facts, "safety_car")
    if fact is None:
        return _missing("race control", "safety_car", topic="race_control")
    key: Any = fact.value
    if isinstance(key, str):
        key = key.strip().lower()
    sentence = _SAFETY.get(key)
    if sentence is None:
        return _missing("race control", "safety_car", topic="race_control")
    return _Draft(sentence, ("safety_car",), (), "race_control", None, (("safety_car", fact.value),))


def _penalty_bits(facts: RaceFacts) -> tuple[list[str], list[str], list[tuple[str, Any]]]:
    parts: list[str] = []
    used: list[str] = []
    pairs: list[tuple[str, Any]] = []
    for name, label in (("penalties", "Penalty"), ("warnings", "Warning")):
        fact = _usable(facts, name)
        if fact is None:
            continue
        number = _finite(fact.value)
        if number is None or number <= 0:
            continue
        unit = " seconds" if fact.unit == "s" else ""
        parts.append(f"{label} {speak_quantity(number)}{unit}.")
        used.append(name)
        pairs.append((name, fact.value))
    damage = _usable(facts, "damage")
    if damage is not None and isinstance(damage.value, dict):
        bits = []
        for key, item in damage.value.items():
            number = _finite(item)
            if number is not None and number > 0:
                bits.append(f"{str(key).replace('_', ' ')} {speak_quantity(number)} percent")
        if bits:
            parts.append(_finish(". ".join(bits)))
            used.append("damage")
            pairs.append(("damage", damage.value))
    return parts, used, pairs


def _full(facts: RaceFacts, telemetry: Optional[Mapping[str, Any]] = None) -> _Draft:
    parts: list[str] = []
    used: list[str] = []
    pairs: list[tuple[str, Any]] = []
    position = _position(facts)
    if position.facts_used:
        parts.append(position.text)
        used.extend(position.facts_used)
        pairs.extend(position.spoken)
    lap_bit = _lap_phrase(facts)
    if lap_bit is not None:
        parts.append(lap_bit[0])
        used.extend(lap_bit[1])
        pairs.extend(lap_bit[2])
    for side in ("ahead", "behind"):
        gap = _gap_text(facts, side, person=False)
        if gap.facts_used and not gap.say_unknown:
            lead = "Gap ahead" if side == "ahead" else "Gap behind"
            parts.append(_finish(f"{lead}, {gap.text[0].lower() + gap.text[1:]}"))
            used.extend(gap.facts_used)
            pairs.extend(gap.spoken)
    hide_tyres = tyre_stamp_fresh(telemetry) is False
    tyres = _tyres(facts, extend=False, hide=hide_tyres, stint_mode="known")
    if tyres.facts_used:
        parts.append(tyres.text)
        used.extend(tyres.facts_used)
        pairs.extend(tyres.spoken)
    for piece in (_fuel(facts, telemetry), _ers(facts, telemetry)):
        if piece.facts_used:
            parts.append(piece.text)
            used.extend(piece.facts_used)
            pairs.extend(piece.spoken)
    weather = _weather(facts, "weather")
    if weather.facts_used:
        parts.append(weather.text)
        used.extend(weather.facts_used)
        pairs.extend(weather.spoken)
    control = _race_control(facts)
    if control.facts_used:
        parts.append(control.text)
        used.extend(control.facts_used)
        pairs.extend(control.spoken)
    extra, extra_used, extra_pairs = _penalty_bits(facts)
    parts.extend(extra)
    used.extend(extra_used)
    pairs.extend(extra_pairs)
    unknown: list[str] = []
    if facts.decision_fresh and facts.action:
        quote = _quote_call(facts)
        parts.append(quote.text)
        used.extend(quote.facts_used)
        pairs.extend(quote.spoken)
    elif not facts.decision_fresh:
        parts.append("I don't have a current pit call right now.")
        unknown.extend(["action", "reason"])
    if not parts:
        return _missing("a race picture", "position", topic="full_update")
    return _Draft(_finish(" ".join(parts)), _uniq(used), _uniq(unknown), "full_update", None, tuple(pairs))


def _lap_phrase(facts: RaceFacts) -> Optional[tuple[str, tuple[str, ...], tuple[tuple[str, Any], ...]]]:
    live = _usable(facts, "live_lap")
    total = _usable(facts, "total_laps")
    live_n = None if live is None else _finite(live.value)
    total_n = None if total is None else _finite(total.value)
    if live_n is None or total_n is None:
        return None
    text = _finish(f"Lap {speak_int(_round_half_up(live_n))} of {speak_int(_round_half_up(total_n))}.")
    return text, ("live_lap", "total_laps"), (("live_lap", live.value), ("total_laps", total.value))


def _repeat(dialogue: Dialogue) -> _Draft:
    if dialogue.recent_spoken:
        previous = dialogue.recent_spoken[-1].text
        if previous:
            return _Draft(previous, (), (), "repeat", None, ())
    return _Draft("Nothing to repeat.", (), (), "repeat", None, ())


def _bind_pace(intent: str, dialogue: Dialogue) -> str:
    if intent != PACE:
        return intent
    if dialogue.last_referent == REFERENT_CAR_BEHIND:
        return PACE_BEHIND
    if dialogue.last_referent == REFERENT_CAR_AHEAD:
        return PACE_AHEAD
    return PACE


_PREDICTION_SPECS = (
    ("wear_rate_pct", "percent per lap", "Wear rate is"),
    ("slope_ms_per_lap", "milliseconds per lap", "Pace slope is"),
    ("next_lap_time_ms", "milliseconds", "Next lap time is"),
    ("next_wear_delta", "percent", "Next lap wear is"),
    ("next_fuel_kg", "kilograms", "Next lap fuel is"),
)


def _predictions(facts: RaceFacts, *, announce_missing: bool) -> _Draft:
    """Quote fresh model predictions. A missing set is one not-available sentence."""
    parts: list[str] = []
    used: list[str] = []
    pairs: list[tuple[str, Any]] = []
    missing: list[str] = []
    for name, unit, lead in _PREDICTION_SPECS:
        fact = _usable(facts, name)
        number = None if fact is None else _finite(fact.value)
        if fact is None or number is None:
            missing.append(name)
            continue
        parts.append(f"{lead} {_spoken_number(number)} {unit}.")
        used.append(name)
        pairs.append((name, fact.value))
    model = _usable(facts, "prediction_model_name")
    label = ""
    if model is not None and isinstance(model.value, str):
        label = " ".join(model.value.split())
    if label and len(label) <= 40 and not re.search(r"\b(box|stay out|pit)\b", label, re.I):
        parts.append(f"The prediction model is {label}.")
        used.append("prediction_model_name")
        pairs.append(("prediction_model_name", model.value))
    elif announce_missing:
        missing.append("prediction_model_name")
    if not used:
        if not announce_missing:
            return _Draft("", (), (), "prediction", None, ())
        return _Draft(
            "Model predictions are not available right now.",
            (),
            _uniq(missing),
            "prediction",
            None,
            tuple(("missing", name) for name in missing),
        )
    return _Draft(_finish(" ".join(parts)), _uniq(used), (), "prediction", None, tuple(pairs))


def _render(
    intent: str,
    question: str,
    facts: RaceFacts,
    dialogue: Dialogue,
    telemetry: Optional[Mapping[str, Any]] = None,
) -> _Draft:
    hide_tyres = tyre_stamp_fresh(telemetry) is False
    if intent == TYRE_STATUS:
        return _tyres(facts, extend=False, hide=hide_tyres, stint_mode="omit")
    if intent == EXTEND_STINT:
        return _tyres(facts, extend=True, hide=hide_tyres, stint_mode="required")
    if intent == GAP_BEHIND:
        return _gap_text(facts, "behind", person=False)
    if intent == GAP_AHEAD:
        return _gap_text(facts, "ahead", person=False)
    if intent == CAR_BEHIND:
        return _gap_text(facts, "behind", person=True)
    if intent == CAR_AHEAD:
        return _gap_text(facts, "ahead", person=True)
    if intent == PACE_BEHIND:
        return _pace(facts, "behind")
    if intent == PACE_AHEAD:
        return _pace(facts, "ahead")
    if intent == SHOULD_BOX:
        return _quote_call(facts)
    if intent == FUEL:
        asked_margin = re.search(r"\bmargin\b", question or "", re.I) is not None
        return _fuel(facts, telemetry, announce_margin_missing=asked_margin)
    if intent == ERS:
        return _ers(facts, telemetry)
    if intent == POSITION:
        return _position(facts)
    if intent == LAPS_REMAINING:
        return _laps(facts)
    if intent == RACE_CONTROL:
        return _race_control(facts)
    if intent == WEATHER:
        return _weather(facts, question)
    if intent == FULL_UPDATE:
        draft = _full(facts, telemetry)
        extra = _predictions(facts, announce_missing=False)
        if extra.text and extra.facts_used:
            return _Draft(
                _finish(f"{draft.text} {extra.text}"),
                _uniq((*draft.facts_used, *extra.facts_used)),
                _uniq((*draft.say_unknown, *extra.say_unknown)),
                draft.topic,
                draft.referent,
                tuple(draft.spoken) + tuple(extra.spoken),
            )
        return draft
    if intent == REPEAT:
        return _repeat(dialogue)
    if _PREDICTION_Q.search(question) and intent not in (SHOULD_BOX, EXTEND_STINT, TYRE_STATUS, FUEL):
        return _predictions(facts, announce_missing=True)
    return _Draft("Say again?", (), (), "unknown", None, ())


def _unchanged(dialogue: Dialogue, topic: str, spoken: tuple[tuple[str, Any], ...]) -> bool:
    if not spoken or not dialogue.recent_spoken:
        return False
    for name, value in spoken:
        if dialogue.spoken_value(topic, name) != value:
            return False
    return True


def _scrub_pit_informational(text: str) -> str:
    """Remove allowed pit collocations so a later pit token is an instruction."""
    return _PIT_INFORMATIONAL.sub(" ", text)


def _allowed_map(facts: RaceFacts, names: tuple[str, ...]) -> dict[str, Any]:
    allowed: dict[str, Any] = {}
    for name in names:
        if "." in name:
            head, _, tail = name.partition(".")
            car = getattr(facts, head, None)
            item = getattr(car, tail, None) if car is not None else None
            allowed[name] = item.value if isinstance(item, Fact) else item
            continue
        item = getattr(facts, name, None)
        allowed[name] = item.value if isinstance(item, Fact) else item
    return allowed


def guard_phase5_text(text: str, facts: RaceFacts) -> str:
    """Drop a pit instruction that is not the current Phase 5 action.

    A fresh quote may contain ``action`` and ``reason`` and nothing that
    recommends the opposite call. A stale brief cannot say box, pit, or stay out.
    """
    if not facts.decision_fresh:
        cleaned = _scrub_pit_informational(" ".join(str(text or "").split()))
        if _ACTION_TOKEN.search(cleaned):
            return _HELD
        residual = _PIT_IMPERATIVE_RESIDUAL.sub(" ", cleaned)
        if re.search(r"\b(box(?:ing)?|stay out)\b", residual, re.I):
            return _HELD
        return text
    residual = text
    if facts.action:
        residual = residual.replace(str(facts.action), " ")
    if facts.reason:
        residual = residual.replace(str(facts.reason), " ")
    says_box = re.search(r"\bbox(?:ing)?\b", residual, re.I) is not None
    says_stay = re.search(r"\bstay out\b", residual, re.I) is not None
    action = facts.action
    if action == "BOX" and (says_stay or re.search(r"\bSTAY_OUT\b", residual)):
        return _HELD
    if action == "STAY_OUT" and (says_box or re.search(r"\bBOX\b", residual)):
        return _HELD
    if action not in ("BOX", "STAY_OUT") and (says_box or says_stay):
        return _HELD
    if facts.decision_fresh and facts.action != "BOX":
        scrubbed = " ".join(_scrub_pit_informational(residual).split())
        if _PIT_IMPERATIVE_RESIDUAL.search(scrubbed):
            return _HELD
        if re.search(r"\bbox(?:ing)?\b", scrubbed, re.I):
            return _HELD
    return text


class ConversationLayer:
    """One driver question in, one utterance out. Dialogue is updated in place."""

    def __init__(self, llm: Optional[LlmProvider] = None, config: Optional[dict[str, Any]] = None) -> None:
        self._llm = llm if llm is not None else provider_from_config(config)

    def reply(
        self,
        question: str,
        facts: RaceFacts,
        dialogue: Dialogue,
        telemetry: Optional[Mapping[str, Any]] = None,
        intent: Optional[str] = None,
    ) -> Utterance:
        if intent is None:
            intent = self._llm.classify_intent(question, dialogue)
        intent = _bind_pace(intent, dialogue)
        draft = _render(intent, question, facts, dialogue, telemetry)
        if _unchanged(dialogue, draft.topic, draft.spoken) and not draft.text.startswith("No change."):
            draft = draft.with_text(f"No change. {draft.text}")
        allowed = _allowed_map(facts, draft.facts_used)
        try:
            candidate = self._llm.phrase(draft.text, allowed)
        except Exception as exc:
            if type(exc).__name__ == "_AbandonedTurn":
                raise
            candidate = draft.text
        if not isinstance(candidate, str) or not phrasing_grounded(candidate, draft.text, allowed):
            candidate = draft.text
        candidate = " ".join(str(candidate).split()) or draft.text
        guarded = guard_phase5_text(candidate, facts)
        if guarded != candidate:
            text = guarded
            facts_used: tuple[str, ...] = ()
            say_unknown = ("action",)
            spoken: tuple[tuple[str, Any], ...] = ()
        else:
            text = guarded
            facts_used = draft.facts_used
            say_unknown = draft.say_unknown
            spoken = draft.spoken
        natural = _naturalize_action_tokens(text)
        if natural != text:
            text = _finish(natural)
        lap = None
        live = _usable(facts, "live_lap")
        if live is not None and _finite(live.value) is not None:
            lap = _round_half_up(_finite(live.value) or 0)
        utterance = Utterance(
            text=text,
            priority=PRIORITY_CONVERSATION,
            audio=AUDIO_DYNAMIC,
            facts_used=facts_used,
            say_unknown=say_unknown,
            topic=draft.topic,
            logical_key=make_logical_key(
                session_uid=facts.session_uid,
                lap=lap,
                topic=draft.topic,
                text=text,
                action="",
            ),
        )
        dialogue.note_spoken(
            draft.topic,
            tuple(SpokenFact(name, value) for name, value in spoken),
            text,
        )
        dialogue.note_question(question, draft.referent)
        return utterance


# Imported so a caller can construct the default layer without touching llm.py.
__all__ = [
    "ConversationLayer",
    "FakeLlm",
    "TYRE_MAX_AGE_S",
    "format_car_behind_gain_per_lap",
    "guard_phase5_text",
    "speak_seconds",
    "tyre_stamp_fresh",
]
