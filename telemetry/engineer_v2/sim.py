"""Lap-by-lap synthetic race for the conversation prototype.

The laps are invented. Phase 5 calls in the fixture are scripted facts. This
module does not calculate a pit call.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional, Sequence

from telemetry.engineer_v2.conversation import Reply, ask
from telemetry.engineer_v2.radio_port import MemoryRadioPort
from telemetry.engineer_v2.snapshot import RaceSnapshot, build_from_fixture_lap

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "synthetic_race.json"

DEMO_SCRIPT: tuple[tuple[str, Optional[str]], ...] = (
    ("ask", "what's my gap to the car ahead"),
    ("ask", "how are the tyres"),
    ("ask", "should I pit"),
    ("ask", "how much fuel"),
    ("ask", "what's the weather"),
    ("advance", None),
    ("ask", "any damage"),
    ("advance", None),
    ("ask", "should I pit"),
)


class SyntheticRace:
    def __init__(self, laps: Sequence[dict[str, Any]], label: str) -> None:
        if not laps:
            raise ValueError("synthetic race has no laps")
        if "synthetic" not in label.lower():
            raise ValueError("synthetic race label must say synthetic")
        self.laps = [dict(lap) for lap in laps]
        self.label = label
        self.index = 0

    @property
    def lap_number(self) -> int:
        value = self.laps[self.index].get("lap")
        return int(value) if value is not None else self.index + 1

    def snapshot(self) -> RaceSnapshot:
        lap = self.laps[self.index]
        return build_from_fixture_lap(lap, label=self.label, captured_utc=str(lap.get("captured_utc") or ""))

    def advance(self) -> bool:
        if self.index + 1 >= len(self.laps):
            return False
        self.index += 1
        return True


def load_fixture(path: Optional[Path] = None) -> SyntheticRace:
    target = Path(path) if path is not None else FIXTURE_PATH
    document = json.loads(target.read_text(encoding="utf-8"))
    label = str(document.get("label") or "")
    laps = document.get("laps")
    if not isinstance(laps, list):
        raise ValueError("fixture laps must be a list")
    return SyntheticRace(laps, label)


def run_script(
    race: SyntheticRace,
    script: Sequence[tuple[str, Optional[str]]] = DEMO_SCRIPT,
) -> list[dict[str, Any]]:
    """Play questions and lap advances. Returns one record per step."""
    radio = MemoryRadioPort()
    records: list[dict[str, Any]] = []
    for kind, text in script:
        if kind == "advance":
            moved = race.advance()
            records.append(
                {
                    "kind": "advance",
                    "moved": moved,
                    "lap": race.lap_number,
                    "synthetic": True,
                    "label": race.label,
                }
            )
            continue
        reply = ask(str(text or ""), race.snapshot(), radio=radio)
        records.append(
            {
                "kind": "ask",
                "lap": race.lap_number,
                "driver": text,
                "engineer": reply.text,
                "intent": reply.intent,
                "topic": reply.topic,
                "provider": reply.provider,
                "grounding": reply.grounding,
                "pit_call_issued": reply.pit_call_issued,
                "utterance_priority": reply.utterance_priority,
                "synthetic": reply.synthetic,
                "label": race.label,
                "reply": reply,
            }
        )
    return records


def demo_transcript(race: Optional[SyntheticRace] = None) -> str:
    """Markdown transcript of the scripted synthetic race."""
    played = race if race is not None else load_fixture()
    lines = [
        "# Race Engineer V2 demo transcript",
        "",
        played.label,
        "",
        "The Phase 5 lines below are copied from the fixture. This layer did not decide them.",
        "",
    ]
    current = played.lap_number
    lines.append(f"## Lap {current}")
    lines.append("")
    for record in run_script(played):
        if record["kind"] == "advance":
            lines.append(f"## Lap {record['lap']}")
            lines.append("")
            continue
        lines.append(f"Driver: {record['driver']}")
        lines.append(f"Engineer: {record['engineer']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def reply_of(records: Sequence[dict[str, Any]], question: str) -> Reply:
    for record in records:
        if record.get("driver") == question and isinstance(record.get("reply"), Reply):
            return record["reply"]
    raise KeyError(question)
