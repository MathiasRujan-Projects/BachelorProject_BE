#!/usr/bin/env python3
"""Run s1–s6 and r1–r7 replay harness; write flat report JSONs for diff_replay_dry_gate.py."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from telemetry.replay.contract import REPORT_FILENAME, Scenario  # noqa: E402
from telemetry.replay.harness import run_all, run_scenario  # noqa: E402
from tests.replay.real_processed import load_real_scenario, run_fixture  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: collect_dry_gate_reports.py OUT_DIR", file=sys.stderr)
        return 2
    out = Path(sys.argv[1])
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    syn = ROOT / "tests" / "replay" / "scenarios"
    real = ROOT / "tests" / "replay" / "real_scenarios"
    tmp = out / "_work"
    tmp.mkdir()

    reports = run_all(syn, tmp, tags=None)
    for path in sorted(real.glob("r*.json")):
        scenario, fixture = load_real_scenario(path)
        reports.append(run_fixture(fixture, scenario, tmp / scenario["id"]))

    for report in reports:
        src = tmp / report.scenario_id / REPORT_FILENAME
        dest = out / f"{report.scenario_id}.json"
        dest.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    shutil.rmtree(tmp)
    print(f"wrote {len(reports)} reports to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())