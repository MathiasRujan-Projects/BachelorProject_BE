"""Typed conversation against a synthetic race.

Examples, from the backend directory::

    python -m telemetry.engineer_v2.chat --sim
    python -m telemetry.engineer_v2.chat --demo
    python -m telemetry.engineer_v2.chat --replay telemetry/engineer_v2/fixtures/synthetic_race.json

``--sim`` and ``--replay`` read a labelled synthetic fixture. They do not open
a database, a UDP port, or a model API. Type a question, ``next`` for the
next lap, or ``quit``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional, Sequence, TextIO

from telemetry.engineer_v2.conversation import ask
from telemetry.engineer_v2.radio_port import MemoryRadioPort
from telemetry.engineer_v2.sim import demo_transcript, load_fixture


def main(argv: Optional[Sequence[str]] = None, stdin: Optional[TextIO] = None, stdout: Optional[TextIO] = None) -> int:
    parser = argparse.ArgumentParser(description="Race Engineer V2 conversation prototype")
    parser.add_argument("--sim", action="store_true", help="Use the built-in synthetic race")
    parser.add_argument("--replay", metavar="FIXTURE", help="Replay a synthetic JSON fixture")
    parser.add_argument("--demo", action="store_true", help="Print the scripted demo and exit")
    parser.add_argument("--script", metavar="FILE", help="Questions, one per line. 'next' advances a lap.")
    args = parser.parse_args(list(argv) if argv is not None else None)
    out = stdout or sys.stdout
    if args.demo and args.replay:
        race = load_fixture(Path(args.replay))
        out.write(demo_transcript(race))
        return 0
    if args.demo:
        out.write(demo_transcript())
        return 0
    if args.replay:
        race = load_fixture(Path(args.replay))
    elif args.sim:
        race = load_fixture()
    else:
        parser.error("choose --sim, --replay FIXTURE, or --demo")
        return 2
    if args.script:
        commands = Path(args.script).read_text(encoding="utf-8").splitlines()
    else:
        commands = None
    return _loop(race, commands, stdin or sys.stdin, out)


def _loop(race, commands, stdin: TextIO, stdout: TextIO) -> int:
    radio = MemoryRadioPort()
    stdout.write(race.label + "\n")
    stdout.write("Synthetic race. Phase 5 calls in this fixture are scripted facts.\n")
    stdout.write("Ask a question, 'next' to advance a lap, 'quit' to stop.\n")
    _print_lap(race, stdout)
    if commands is None:
        while True:
            try:
                line = stdin.readline()
            except KeyboardInterrupt:
                stdout.write("\n")
                return 0
            if line == "":
                return 0
            if _handle(race, line, radio, stdout) == "quit":
                return 0
        return 0
    for line in commands:
        if _handle(race, line, radio, stdout) == "quit":
            return 0
    return 0


def _handle(race, line: str, radio, stdout: TextIO) -> str:
    text = " ".join(str(line or "").split())
    if not text or text.startswith("#"):
        return "skip"
    lowered = text.lower()
    if lowered in {"quit", "exit"}:
        return "quit"
    if lowered in {"next", "advance"}:
        if race.advance():
            _print_lap(race, stdout)
        else:
            stdout.write("That was the last scripted lap.\n")
        return "advance"
    reply = ask(text, race.snapshot(), radio=radio)
    stdout.write(f"Engineer: {reply.text}\n")
    return "ask"


def _print_lap(race, stdout: TextIO) -> None:
    snap = race.snapshot()
    lap = snap.lap.value if snap.lap.fresh else "?"
    stdout.write(f"\nLap {lap} ({snap.origin})\n")


if __name__ == "__main__":
    raise SystemExit(main())
