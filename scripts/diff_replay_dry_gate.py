#!/usr/bin/env python3
"""Diff queued radio codes and Phase 5 lap actions between replay output dirs."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from telemetry.replay.contract import ReplayReport  # noqa: E402


def codes_by_lap(report: ReplayReport) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    for row in report.session_transitions:
        if row.get("kind") != "radio_timing" or row.get("outcome") != "queued":
            continue
        lap = int(row["lap"])
        out.setdefault(lap, []).append(str(row.get("code") or ""))
    return out


def actions_by_lap(report: ReplayReport) -> dict[int, tuple[str | None, str | None]]:
    out: dict[int, tuple[str | None, str | None]] = {}
    for row in report.laps_processed:
        out[int(row.lap)] = (row.action, row.radio_code)
    return out


def load_dir(d: Path) -> dict[str, ReplayReport]:
    return {
        path.name: ReplayReport.from_json(path.read_text(encoding="utf-8"))
        for path in sorted(d.glob("*.json"))
    }


def main() -> None:
    if len(sys.argv) != 3:
        print("usage: diff_replay_dry_gate.py REF_DIR CUR_DIR", file=sys.stderr)
        sys.exit(2)
    ref_dir, cur_dir = Path(sys.argv[1]), Path(sys.argv[2])
    ref_files, cur_files = load_dir(ref_dir), load_dir(cur_dir)
    radio_rows = 0
    action_rows = 0
    for name in sorted(set(ref_files) | set(cur_files)):
        scene = Path(name).stem.split("_")[0]
        ref, cur = ref_files.get(name), cur_files.get(name)
        if ref is None or cur is None:
            print(f"MISSING\t{scene}\t{name}")
            continue
        ra, rb = codes_by_lap(ref), codes_by_lap(cur)
        for lap in sorted(set(ra) | set(rb)):
            if ra.get(lap) != rb.get(lap):
                radio_rows += 1
                print(f"RADIO\t{scene}\t{lap}\t{ra.get(lap)}\t{rb.get(lap)}")
        aa, ab = actions_by_lap(ref), actions_by_lap(cur)
        for lap in sorted(set(aa) | set(ab)):
            if aa.get(lap) != ab.get(lap):
                action_rows += 1
                print(f"ACTION\t{scene}\t{lap}\t{aa.get(lap)}\t{ab.get(lap)}")
    print(f"TOTAL_RADIO\t{radio_rows}", file=sys.stderr)
    print(f"TOTAL_ACTION\t{action_rows}", file=sys.stderr)
    if radio_rows or action_rows:
        sys.exit(1)


if __name__ == "__main__":
    main()