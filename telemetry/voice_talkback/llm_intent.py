"""Optional intent naming. The model may not invent a fact.

It returns an intent from the fixed list, and a lap number only when the
driver said one. The spoken answer is still built from telemetry.
"""
from __future__ import annotations

import json
import os
import urllib.request
from typing import Optional

from telemetry.voice_talkback.understand import Understanding

_ALLOWED = {
    "PIT_PROPOSAL",
    "PIT_WINDOW",
    "SHOULD_BOX",
    "CURRENT_STRATEGY",
    "GAP_AHEAD",
    "GAP_BEHIND",
    "CAR_AHEAD",
    "CAR_BEHIND",
    "LAP_TIME_AHEAD",
    "CURRENT_POSITION",
    "TYRE_STATUS",
    "TYRE_LIFE",
    "FUEL_STATUS",
    "DAMAGE_STATUS",
    "CURRENT_WEATHER",
    "WEATHER_FORECAST",
    "UNDERCUT_OPPORTUNITY",
    "OVERCUT_OPPORTUNITY",
    "RADIO_CHECK",
    "NEXT_COMPOUND",
    "OPPONENT_LAP",
    "PLAYER_PACE",
    "FULL_UPDATE",
    "STOP_COUNT",
    "WHY_STOPS",
    "STOP_COMPARE",
    "TYRE_RIVAL",
    "FASTEST_LAP",
}


def build_interpreter():
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        return None

    def interpret(text: str) -> Optional[Understanding]:
        payload = {
            "model": "gpt-4o-mini",
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Classify one Formula 1 radio question. Reply with JSON "
                        "{\"intent\": string, \"lap\": number|null}. "
                        "intent must be one of: " + ", ".join(sorted(_ALLOWED)) + ". "
                        "Use UNKNOWN_INTENT when it is not a race question. "
                        "Do not include lap times, gaps, or strategy advice."
                    ),
                },
                {"role": "user", "content": text[:400]},
            ],
        }
        request = urllib.request.Request(
            "https://api.openai.com/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            method="POST",
        )
        from telemetry.tls import context as tls_context

        with urllib.request.urlopen(request, timeout=2.5, context=tls_context()) as response:
            body = json.loads(response.read().decode("utf-8"))
        content = body["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        intent = str(parsed.get("intent") or "")
        if intent not in _ALLOWED:
            return None
        lap = parsed.get("lap")
        try:
            lap_i = int(lap) if lap is not None else None
        except (TypeError, ValueError):
            lap_i = None
        return Understanding(intent, lap=lap_i, source="llm")

    return interpret
