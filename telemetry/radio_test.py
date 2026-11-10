"""Hear the engineer on the site without driving: put a test call in the radio feed.

    python -m telemetry.radio_test              # list the calls
    python -m telemetry.radio_test behind       # one call, said by the recorded ElevenLabs lines
    python -m telemetry.radio_test behind --gpt # GPT picks the lines (uses the OpenAI key, a few cents at most)
    python -m telemetry.radio_test all          # every call, one after the other

Then open http://localhost:5173/simulated_final/ , press Live, and click once anywhere on the page.
This never records new lines (no ElevenLabs credits) and does not touch the race brief.
"""
from __future__ import annotations

import os
import sys
import time
from typing import Any

BRIEF = {
    "gaps": {"ahead_ms": 21500.0, "behind_ms": 2400.0},
    "tyres": {"wear_avg_end": 48.0},
    "forecast": {"available": True, "fuel_laps_left": 12.8, "fuel_margin_laps": 0.3},
    "strategy": {"available": True, "total_laps": 56, "pit_window": {"first_lap": 23, "last_lap": 25}},
}

CALLS: dict[str, dict[str, Any]] = {
    "box": {"radio_code": "box", "radio_line": "Box this lap.", "importance": 5, "action": "BOX"},
    "behind": {
        "radio_code": "behind_close",
        "radio_line": "Car behind is closing. Gap is 2.4 seconds.",
        "importance": 4,
        "action": "DEFEND",
    },
    "window": {
        "radio_code": "window",
        "radio_line": "Pit window is open. Gap ahead is 21.5 seconds.",
        "importance": 4,
        "action": "STAY_OUT",
    },
    "tyres": {"radio_code": "tyres_limit", "radio_line": "Tyres are at the limit.", "importance": 4, "action": "BOX"},
    "pace": {"radio_code": "pace_hold", "radio_line": "Hold this pace.", "importance": 4, "action": "STAY_OUT"},
    "safetycar": {
        "radio_code": "track:sc_deployed",
        "radio_line": "Safety car deployed. Stand by.",
        "importance": 5,
        "action": "STAND_BY",
        "kind": "track",
    },
    "redflag": {
        "radio_code": "track:red_flag",
        "radio_line": "Red flag.",
        "importance": 5,
        "action": "STAND_BY",
        "kind": "track",
    },
}


def send(name: str, *, gpt: bool) -> str:
    from telemetry.live_message_feed import publish_live_message
    from telemetry.radio_orchestrator import orchestrate

    call = dict(CALLS[name])
    kind = call.pop("kind", "lap_radio")
    radio = {**BRIEF, "lap": 20, "live_lap": 21, **call}
    plan = orchestrate(radio, kind=kind)
    if not plan["clips"]:
        return f"{name}: no recorded line says this call (the browser voice will read it)"
    text = plan["text"] if plan["planner"] == "gpt" and plan["text"] else radio["radio_line"]
    publish_live_message(
        lap_number=20,
        live_lap=21,
        text=text,
        action=radio["action"],
        kind=kind,
        importance=radio["importance"],
        speak=True,
        lines=[{"who": "engineer", "text": text}],
        clips=plan["clips"],
        planner=plan["planner"],
    )
    return f"{name}: [{plan['planner']}] {text}"


def main(argv: list[str]) -> int:
    use_gpt = "--gpt" in argv
    names = [a for a in argv if not a.startswith("--")]
    os.environ["F1_RADIO_GROW"] = "0"  # a test never spends ElevenLabs credits
    if not use_gpt:
        os.environ["F1_RADIO_PLANNER"] = "rules"
    if not names:
        print("Calls:", ", ".join(CALLS), "| all")
        print("Example: python -m telemetry.radio_test behind")
        return 0
    if names == ["all"]:
        names = list(CALLS)
    for i, name in enumerate(names):
        if name not in CALLS:
            print(f"unknown call {name!r}; choose from: {', '.join(CALLS)}")
            return 1
        print(send(name, gpt=use_gpt), flush=True)
        if i < len(names) - 1:
            time.sleep(8)  # the page polls every 3 s and plays one call after the other
    print("Now open the site, press Live and click once on the page.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
