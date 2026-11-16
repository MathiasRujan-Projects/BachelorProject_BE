#!/usr/bin/env python3
"""Diff queued radio codes vs 95423e0 baseline JSON files."""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from telemetry.replay.contract import ReplayReport, Scenario  # noqa: E402
from telemetry.replay.harness import run_scenario  # noqa: E402
from tests.replay.real_processed import load_real_scenario, run_fixture  # noqa: E402

REF = "95423e0"
BASELINES = sorted((ROOT / "tests/replay/baselines").glob("*.json"))


def load_ref_json(name: str) -> ReplayReport:
    raw = subprocess.check_output(["git", "show", f"{REF}:tests/replay/baselines/{name}"], cwd=ROOT)
    return ReplayReport.from_json(raw.decode())


def codes_by_lap(report: ReplayReport) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    for row in report.session_transitions:
        if row.get("kind") != "radio_timing" or row.get("outcome") != "queued":
            continue
        lap = int(row["lap"])
        out.setdefault(lap, []).append(str(row.get("code") or ""))
    return out


def run_baseline(path: Path) -> ReplayReport:
    name = path.name
    if name.startswith("r"):
        sc, fix = load_real_scenario(f"tests/replay/real_scenarios/{name}")
        return run_fixture(fix, sc, Path(tempfile.mkdtemp()))
    return run_scenario(Scenario.load(ROOT / "tests/replay/scenarios" / name.replace(".json", ".json")), Path(tempfile.mkdtemp()))


def main() -> None:
    rows: list[tuple[str, int, list[str] | None, list[str] | None]] = []
    for path in BASELINES:
        ref = load_ref_json(path.name)
        cur = run_baseline(path)
        scene = path.stem.split("_")[0]
        a, b = codes_by_lap(ref), codes_by_lap(cur)
        for lap in sorted(set(a) | set(b)):
            if a.get(lap) != b.get(lap):
                rows.append((scene, lap, a.get(lap), b.get(lap)))
    for row in rows:
        print(f"{row[0]}\t{row[1]}\t{row[2]}\t{row[3]}")
    print(f"TOTAL\t{len(rows)}", file=sys.stderr)


if __name__ == "__main__":
    main()