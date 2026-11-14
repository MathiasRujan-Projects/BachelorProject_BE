"""Deterministic radio lines, and an optional model adapter that stays off.

The rules provider is the default and the only provider the tests use. The
optional adapter performs no network I/O unless ``F1_ENGINEER_V2_LLM=1`` and
both a URL and a key are set in the environment. No key is stored in this
package.
"""

from __future__ import annotations

import json
import os
import urllib.request
from typing import Callable, Mapping, Optional
from urllib.error import URLError

from telemetry.engineer_v2.facts import quotable
from telemetry.engineer_v2.grounding import format_number
from telemetry.engineer_v2.intent import CAR_ISSUE, CHIT_CHAT, STATUS, STRATEGY, UNKNOWN
from telemetry.engineer_v2.snapshot import RaceSnapshot

NO_DATA = "No data on that."
STALE_CALL = "The last strategy call is not current."

ENV_ENABLE = "F1_ENGINEER_V2_LLM"
ENV_URL = "F1_ENGINEER_V2_LLM_URL"
ENV_KEY = "F1_ENGINEER_V2_LLM_KEY"
ENV_MODEL = "F1_ENGINEER_V2_LLM_MODEL"

_SYSTEM = (
    "You are a calm Formula 1 race engineer on the radio. "
    "Answer in one or two short sentences, under 160 characters, with no exclamation marks. "
    "Use only numbers and facts in the snapshot JSON. "
    "If a fact is missing or not fresh, say you have no data on that. "
    "The phase5_decision fact is the only pit call. Repeat it. Do not invent or override it. "
    "Do not mention that you are a language model."
)


class LlmDisabled(RuntimeError):
    """The optional model adapter was called while it was switched off."""


def llm_configured(environ: Optional[Mapping[str, str]] = None) -> bool:
    env = os.environ if environ is None else environ
    enabled = str(env.get(ENV_ENABLE) or "") == "1"
    url = str(env.get(ENV_URL) or "").strip()
    key = str(env.get(ENV_KEY) or "").strip()
    return bool(enabled and url and key)


def render_rules(snapshot: RaceSnapshot, intent: str, topic: str) -> str:
    if intent == CHIT_CHAT:
        return "Copy."
    if intent == UNKNOWN:
        return "Say again."
    if intent == STRATEGY:
        return _strategy(snapshot, topic)
    if intent == CAR_ISSUE or topic == "damage":
        return _damage(snapshot)
    if intent == STATUS:
        return _status(snapshot, topic)
    return NO_DATA


def _strategy(snapshot: RaceSnapshot, topic: str) -> str:
    decision = snapshot.phase5_decision
    if decision.value in ("BOX", "STAY_OUT") and not decision.fresh:
        return STALE_CALL
    if topic == "pit_window":
        window = snapshot.pit_window
        if not quotable(window) or not isinstance(window.value, dict):
            return NO_DATA if decision.fresh or decision.value not in ("BOX", "STAY_OUT") else STALE_CALL
        first = window.value.get("first_lap")
        last = window.value.get("last_lap")
        if first == last:
            return f"Pit window is lap {first}."
        return f"Pit window is laps {first} to {last}."
    if decision.value == "STAY_OUT" and decision.fresh:
        return "Stay out. That is the Phase 5 call."
    if decision.value == "BOX" and decision.fresh:
        return "Box. That is the Phase 5 call."
    return NO_DATA


def _status(snapshot: RaceSnapshot, topic: str) -> str:
    if topic == "gap_ahead":
        return _gap(snapshot, "ahead")
    if topic == "gap_behind":
        return _gap(snapshot, "behind")
    if topic == "tyres":
        return _tyres(snapshot)
    if topic == "fuel":
        return _fuel(snapshot)
    if topic == "weather":
        return _weather(snapshot)
    if topic == "position":
        return _position(snapshot)
    if topic == "laps":
        return _laps(snapshot)
    if topic == "ers":
        return _ers(snapshot)
    if topic == "race_control":
        return _race_control(snapshot)
    if topic == "recent_radio":
        return _radio(snapshot)
    if topic == "status_general":
        return _general(snapshot)
    return NO_DATA


def _gap(snapshot: RaceSnapshot, role: str) -> str:
    ms = snapshot.gap_ahead_ms if role == "ahead" else snapshot.gap_behind_ms
    seconds = snapshot.gap_ahead_s if role == "ahead" else snapshot.gap_behind_s
    label = "ahead" if role == "ahead" else "behind"
    if ms.fresh and ms.reason == "leading" and role == "ahead":
        return "You are leading."
    if quotable(seconds):
        return f"Gap {label} is {format_number(float(seconds.value))} seconds."
    if quotable(ms):
        return f"Gap {label} is {int(ms.value)} milliseconds."
    return NO_DATA


def _tyres(snapshot: RaceSnapshot) -> str:
    parts: list[str] = []
    compound = snapshot.tyre_compound
    if quotable(compound):
        parts.append(str(compound.value).capitalize())
    age = snapshot.tyre_age_laps
    if quotable(age):
        parts.append(f"{int(age.value)} laps old")
    wear = snapshot.tyre_wear_pct
    if quotable(wear):
        parts.append(f"wear {format_number(float(wear.value))} percent")
    if not parts:
        return NO_DATA
    if len(parts) == 1:
        return f"{parts[0]}."
    return f"{parts[0]}, {', '.join(parts[1:])}."


def _fuel(snapshot: RaceSnapshot) -> str:
    margin = snapshot.fuel_margin_laps
    if quotable(margin):
        return f"Fuel margin is {format_number(float(margin.value))} laps."
    remaining = snapshot.fuel_remaining_laps
    if quotable(remaining):
        return f"Fuel for {format_number(float(remaining.value))} laps."
    return NO_DATA


def _weather(snapshot: RaceSnapshot) -> str:
    weather = snapshot.weather
    if not quotable(weather):
        return NO_DATA
    rain = snapshot.rain_percentage
    if quotable(rain) and float(rain.value) > 0:
        return f"{weather.value}. Forecast {format_number(float(rain.value))} percent."
    return f"{weather.value}."


def _position(snapshot: RaceSnapshot) -> str:
    if not quotable(snapshot.position):
        return NO_DATA
    return f"P{int(snapshot.position.value)}."


def _laps(snapshot: RaceSnapshot) -> str:
    lap = snapshot.lap
    total = snapshot.total_laps
    if quotable(lap) and quotable(total):
        return f"Lap {int(lap.value)} of {int(total.value)}."
    if quotable(lap):
        return f"Lap {int(lap.value)}."
    return NO_DATA


def _ers(snapshot: RaceSnapshot) -> str:
    if not quotable(snapshot.ers_store_pct):
        return NO_DATA
    return f"ERS is at {format_number(float(snapshot.ers_store_pct.value))} percent."


def _race_control(snapshot: RaceSnapshot) -> str:
    status = snapshot.track_status
    if not quotable(status):
        return NO_DATA
    spoken = {
        "green": "Track is green.",
        "sc": "Safety car.",
        "vsc": "Virtual safety car.",
        "red": "Red flag.",
        "formation": "Formation lap.",
    }
    return spoken.get(str(status.value), NO_DATA)


def _radio(snapshot: RaceSnapshot) -> str:
    radio = snapshot.recent_radio
    if not quotable(radio) or not isinstance(radio.value, list) or not radio.value:
        return NO_DATA
    last = str(radio.value[-1])
    line = f"Last call was: {last}"
    if len(line) > 160 or len(line.split()) > 28:
        return NO_DATA
    return line if line.endswith(".") else f"{line}."


def _general(snapshot: RaceSnapshot) -> str:
    bits: list[str] = []
    if quotable(snapshot.position) and quotable(snapshot.lap):
        bits.append(f"P{int(snapshot.position.value)}, lap {int(snapshot.lap.value)}")
    elif quotable(snapshot.position):
        bits.append(f"P{int(snapshot.position.value)}")
    elif quotable(snapshot.lap):
        bits.append(f"Lap {int(snapshot.lap.value)}")
    gap = _gap(snapshot, "ahead")
    if gap != NO_DATA and not gap.startswith("You are"):
        bits.append(gap.rstrip("."))
    elif gap.startswith("You are"):
        bits.append("leading")
    if not bits:
        return NO_DATA
    text = ". ".join(bits)
    if not text.endswith("."):
        text = f"{text}."
    if len(text) > 160 or len(text.split()) > 28:
        return bits[0] if bits[0].endswith(".") else f"{bits[0]}."
    return text


def _damage(snapshot: RaceSnapshot) -> str:
    fact = snapshot.damage
    if not quotable(fact) or not isinstance(fact.value, dict):
        return NO_DATA
    parts: list[str] = []
    labels = (
        ("front_wing", "Front wing"),
        ("rear_wing", "Rear wing"),
        ("engine", "Engine"),
        ("gearbox", "Gearbox"),
    )
    for key, label in labels:
        number = fact.value.get(key)
        if isinstance(number, (int, float)) and not isinstance(number, bool) and number > 0:
            parts.append(f"{label} {format_number(float(number))} percent")
    if fact.value.get("drs") == 1:
        parts.append("DRS fault")
    if parts:
        text = ", ".join(parts) + "."
        if len(text) > 160 or len(text.split()) > 28:
            return f"{parts[0]}."
        return text
    if fact.value:
        return "No damage showing."
    return NO_DATA


Transport = Callable[[str, str, str, str], str]


class OptionalLlmProvider:
    """OpenAI-compatible chat adapter. Disabled unless the three env vars are set."""

    def __init__(
        self,
        transport: Optional[Transport] = None,
        environ: Optional[Mapping[str, str]] = None,
    ) -> None:
        self._transport = transport
        self._environ = environ

    def enabled(self) -> bool:
        return llm_configured(self._environ)

    def complete(self, question: str, snapshot: RaceSnapshot, intent: str, topic: str) -> str:
        if not self.enabled():
            raise LlmDisabled("LLM provider is disabled")
        env = os.environ if self._environ is None else self._environ
        url = str(env.get(ENV_URL) or "").strip()
        key = str(env.get(ENV_KEY) or "").strip()
        model = str(env.get(ENV_MODEL) or "local").strip() or "local"
        prompt = json.dumps(
            {
                "question": question,
                "intent": intent,
                "topic": topic,
                "snapshot": snapshot.public(),
            },
            ensure_ascii=True,
            sort_keys=True,
        )
        if self._transport is not None:
            return self._transport(url, model, key, prompt)
        return _http_complete(url, model, key, prompt)


def _http_complete(url: str, model: str, key: str, prompt: str) -> str:
    payload = {
        "model": model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": prompt},
        ],
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            body = json.loads(response.read().decode("utf-8"))
    except (URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        raise RuntimeError("llm_request_failed") from exc
    try:
        return str(body["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("llm_response_unusable") from exc
