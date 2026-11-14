"""Ask the engineer about one frame of a mock session.

Nothing listens for a connection. The provider is the deterministic fake unless
a future build is given an in-process implementation. Telemetry is read only
through Package A's ``RaceContextBuilder``.

``answer_post`` is the read-only body of POST /engineer/ask. It reads telemetry
and the Phase 5 brief and returns the utterance. It does not write a brief, a
driver note, or radio, and this module does not register it on the app.

    python -m telemetry.engineer_v2.cli --fixture telemetry/engineer_v2/fixtures/mock_session.json --frame 2 --ask "How's the car behind?" --ask "Is he faster than us?"
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping, Optional

from telemetry.engineer_v2.contract import Dialogue, RaceFacts, Utterance
from telemetry.engineer_v2.conversation import ConversationLayer


def _split_frame(item: Any) -> tuple[Any, Any, Any]:
    if not isinstance(item, dict):
        raise ValueError("A frame must be a JSON object.")
    brief = item.get("brief")
    shadow = item.get("shadow")
    telemetry = item.get("telemetry")
    if isinstance(telemetry, dict):
        return telemetry, brief, shadow
    telemetry = {
        key: value
        for key, value in item.items()
        if key not in {"brief", "shadow", "feed", "expect"}
    }
    return telemetry, brief, shadow


def _call_build(builder: Any, telemetry: Any, brief: Any, shadow: Any, item: Any) -> RaceFacts:
    build = getattr(builder, "build", None)
    if build is None and callable(builder):
        build = builder
    if build is None:
        raise RuntimeError("RaceContextBuilder has no build method.")
    attempts = (
        lambda: build(telemetry, brief, shadow),
        lambda: build(telemetry, brief),
        lambda: build(snapshot=telemetry, brief=brief, shadow=shadow),
        lambda: build(item),
    )
    last: Optional[BaseException] = None
    for attempt in attempts:
        try:
            result = attempt()
        except TypeError as exc:
            last = exc
            continue
        if isinstance(result, RaceFacts):
            return result
        raise RuntimeError("RaceContextBuilder did not return RaceFacts.")
    raise RuntimeError("RaceContextBuilder.build signature was not recognized.") from last


def _frames(path: str) -> list[Any]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(payload, dict) and isinstance(payload.get("frames"), list):
        return payload["frames"]
    if isinstance(payload, list):
        return payload
    return [payload]


def load_frame(path: str, frame: int) -> tuple[RaceFacts, dict[str, Any]]:
    """Load one mock frame. ``frame`` is 0-based. The dict is the raw telemetry."""
    frames = _frames(path)
    if frame < 0 or frame >= len(frames):
        raise IndexError(f"Frame {frame} is outside 0..{len(frames) - 1}.")
    try:
        from telemetry.engineer_v2.context import RaceContextBuilder, frame_inputs
    except ImportError as exc:
        raise RuntimeError("RaceContextBuilder is not available.") from exc
    item = frames[frame]
    if isinstance(item, dict) and isinstance(item.get("telemetry"), dict):
        telemetry, brief, shadow = frame_inputs(item)
        facts = RaceContextBuilder().build(telemetry, brief, shadow)
    else:
        telemetry, brief, shadow = _split_frame(item)
        facts = _call_build(RaceContextBuilder(), telemetry, brief, shadow, item)
    raw = dict(telemetry) if isinstance(telemetry, dict) else {}
    return facts, raw


def facts_from_fixture(path: str, frame: int) -> RaceFacts:
    """Load one mock frame and build ``RaceFacts``. ``frame`` is 0-based."""
    facts, _telemetry = load_frame(path, frame)
    return facts


def answer_post(payload: Mapping[str, Any], dialogue: Optional[Dialogue] = None) -> dict[str, Any]:
    """Read-only body for POST /engineer/ask.

    The payload may carry ``text`` or ``question``, plus ``telemetry``, ``brief``,
    and ``shadow``. The reply quotes RaceFacts. Nothing is written.
    """
    question = " ".join(str(payload.get("text") or payload.get("question") or "").split())
    if not question:
        return {"ok": False, "error": "text required"}
    telemetry = payload.get("telemetry") if isinstance(payload.get("telemetry"), dict) else {}
    brief = payload.get("brief") if isinstance(payload.get("brief"), dict) else None
    shadow = payload.get("shadow") if isinstance(payload.get("shadow"), dict) else None
    try:
        from telemetry.engineer_v2.context import RaceContextBuilder
    except ImportError as exc:
        raise RuntimeError("RaceContextBuilder is not available.") from exc
    facts = RaceContextBuilder().build(telemetry, brief, shadow)
    state = dialogue if dialogue is not None else Dialogue()
    utterance = ConversationLayer(config={"provider": "fake"}).reply(
        question, facts, state, telemetry=telemetry
    )
    return {
        "ok": True,
        "driver": question,
        "text": utterance.text,
        "priority": utterance.priority,
        "audio": utterance.audio,
        "topic": utterance.topic,
        "facts_used": list(utterance.facts_used),
        "say_unknown": list(utterance.say_unknown),
    }


def _emit(question: str, utterance: Utterance) -> None:
    print(f"Q: {question}")
    print(f"Engineer: {utterance.text}")
    used = ", ".join(utterance.facts_used) if utterance.facts_used else "(none)"
    print(f"facts_used: {used}")
    if utterance.say_unknown:
        print(f"say_unknown: {', '.join(utterance.say_unknown)}")
    print(f"priority: {utterance.priority}")
    print(f"audio: {utterance.audio}")
    print(f"topic: {utterance.topic}")
    print()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="telemetry.engineer_v2.cli")
    parser.add_argument("--fixture", required=True, help="Path to mock_session.json")
    parser.add_argument("--frame", type=int, default=0, help="0-based frame index")
    parser.add_argument("--ask", action="append", default=[], help="Driver question. Repeat for a follow-up.")
    parser.add_argument("--interactive", action="store_true", help="Read more questions from stdin.")
    parser.add_argument("--provider", default="fake", help="Only 'fake' is accepted.")
    args = parser.parse_args(argv)
    if str(args.provider or "fake").strip().lower() not in {"", "fake", "default"}:
        print(
            "Only the fake provider is configured. Refusing to select a network provider.",
            file=sys.stderr,
        )
        return 2
    try:
        facts, telemetry = load_frame(args.fixture, args.frame)
    except (OSError, json.JSONDecodeError, IndexError, RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    layer = ConversationLayer(config={"provider": "fake"})
    dialogue = Dialogue()
    questions = [" ".join(str(item).split()) for item in args.ask if str(item).strip()]
    if not questions and not args.interactive:
        print("Pass --ask or --interactive.", file=sys.stderr)
        return 2
    for question in questions:
        _emit(question, layer.reply(question, facts, dialogue, telemetry))
    if args.interactive:
        for line in sys.stdin:
            question = " ".join(line.strip().split())
            if not question:
                continue
            if question.lower() in {"quit", "exit"}:
                break
            _emit(question, layer.reply(question, facts, dialogue, telemetry))
    return 0


if __name__ == "__main__":
    sys.exit(main())
