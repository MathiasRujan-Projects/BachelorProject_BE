#!/usr/bin/env python3
"""Per-lap pit window band diagnostics for full REAL_PROCESSED export."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")

from telemetry.replay.processed import unsigned_session_uid
from tests.replay.real_processed import build_fixture, run_fixture


def _scenario(fixture_path: str, fixture: dict) -> dict:
    prov = fixture["provenance"]
    return {
        "id": "diag",
        "source_path": fixture_path,
        "fidelity": "processed",
        "synthetic": False,
        "mode": "processed",
        "pace": "flat",
        "speed": 1000.0,
        "tags": ["real_processed"],
        "track": prov["track"],
        "session_uid": unsigned_session_uid(int(prov["session_uid"])),
        "replay_format_version": 1,
        "description": "pit window diagnostic",
        "assertions": [{"name": "no_unexpected_exceptions", "params": {}}],
        "expected": {"data_origin": "REAL_PROCESSED"},
    }


def main() -> int:
    export = sys.argv[1] if len(sys.argv) > 1 else "/tmp/real/spa/session_1188892817753959727"
    track = sys.argv[2] if len(sys.argv) > 2 else "spa"
    lo = int(sys.argv[3]) if len(sys.argv) > 3 else 20
    hi = int(sys.argv[4]) if len(sys.argv) > 4 else 40
    fixture = build_fixture(export, track=track, first_lap=lo, last_lap=hi)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump(fixture, fh)
        path = fh.name
    report = run_fixture(fixture, _scenario(path, fixture), Path("/tmp/diag_out"))
    Path(path).unlink(missing_ok=True)

    by_lap: dict[int, dict] = {}
    for row in report.session_transitions:
        if row.get("kind") != "lap_decision":
            continue
        lap = int(row["lap"])
        by_lap[lap] = {
            "action": row.get("action"),
            "reason": row.get("decision_reason"),
        }
    for row in report.session_transitions:
        if row.get("kind") == "radio_timing" and row.get("code") == "pit_window:target":
            lap = int(row["lap"])
            by_lap.setdefault(lap, {})["radio_target"] = True
    brief_rows = [r for r in report.session_transitions if r.get("kind") == "brief_snapshot"]
    print(f"track={track} laps={lo}-{hi} target_radio_laps=", sorted(l for l, d in by_lap.items() if d.get("radio_target")))
    for row in brief_rows:
        lap = row.get("lap")
        if lap is None or int(lap) < lo or int(lap) > hi:
            continue
        wr = row.get("window_radio") or {}
        strat = row.get("strategy") or {}
        pw = strat.get("pit_window") if isinstance(strat.get("pit_window"), dict) else {}
        print(
            f"lap={lap} action={row.get('action')} "
            f"pw=({pw.get('first_lap')},{pw.get('last_lap')},tgt={strat.get('target_lap')}) "
            f"wr_ann={wr.get('announced')} wr=({wr.get('first')},{wr.get('last')},tgt={wr.get('target')}) "
            f"compound={wr.get('compound')} radio={row.get('radio_code')} speak={row.get('speak')}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())