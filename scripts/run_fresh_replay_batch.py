#!/usr/bin/env python3
"""Run fresh harness replays for r1–r7 and s1–s6 into out_dir."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from telemetry.replay.contract import Scenario  # noqa: E402
from telemetry.replay.harness import run_scenario  # noqa: E402
from tests.replay.real_processed import load_real_scenario, run_fixture  # noqa: E402

BASELINES = sorted((ROOT / "tests/replay/baselines").glob("*.json"))


def run_one(name: str, out_root: Path) -> None:
    work = out_root / "_work" / Path(name).stem
    work.mkdir(parents=True, exist_ok=True)
    if name.startswith("r"):
        scenario, fixture = load_real_scenario(f"tests/replay/real_scenarios/{name}")
        report = run_fixture(fixture, scenario, work)
    else:
        report = run_scenario(Scenario.load(ROOT / "tests/replay/scenarios" / name), work)
    (out_root / name).write_text(report.to_json(), encoding="utf-8")


def main() -> None:
    if len(sys.argv) != 2:
        print("usage: run_fresh_replay_batch.py OUT_DIR", file=sys.stderr)
        sys.exit(2)
    out_root = Path(sys.argv[1])
    out_root.mkdir(parents=True, exist_ok=True)
    for path in BASELINES:
        dest = out_root / path.name
        if dest.is_file():
            continue
        run_one(path.name, out_root)


if __name__ == "__main__":
    main()