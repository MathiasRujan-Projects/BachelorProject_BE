#!/usr/bin/env python3
"""Full-race radio comparison for REAL_PROCESSED exports (not committed)."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")

from telemetry.replay.processed import unsigned_session_uid
from tests.replay.real_processed import build_fixture, run_fixture, summarize  # noqa: E402

RACES = [
    ("monaco", "/tmp/real/monaco/session_-4673527392356552328"),
    ("spa", "/tmp/real/spa/session_1188892817753959727"),
    ("suzuka", "/tmp/real/suzuka/session_2370231410238204587"),
]

FOCUS = ("fuel_critical", "box", "pit_window:target")


def _scenario(fixture_path: str, fixture: dict) -> dict:
    prov = fixture["provenance"]
    return {
        "id": f"full_{prov['track']}",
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
        "description": "full race radio comparison",
        "assertions": [{"name": "no_unexpected_exceptions", "params": {}}],
        "expected": {"data_origin": "REAL_PROCESSED"},
    }


def radio_table(report) -> dict:
    rows = list(report.session_transitions)
    by_code: dict[str, list[dict]] = {}
    decisions = {
        (int(r["lap"]), r.get("action"), r.get("decision_reason"), r.get("source"))
        for r in rows
        if r.get("kind") == "lap_decision"
    }
    for row in rows:
        if row.get("kind") != "radio_timing":
            continue
        code = str(row.get("code") or "")
        if code in ("none", "quiet", ""):
            continue
        if not any(code == f or code.startswith(f) for f in FOCUS):
            continue
        by_code.setdefault(code, []).append(
            {
                "lap": row.get("lap"),
                "score": row.get("importance"),
                "line": row.get("line"),
            }
        )
    return {
        "radio": {k: {"count": len(v), "laps": [x["lap"] for x in v], "rows": v} for k, v in sorted(by_code.items())},
        "decisions": sorted(decisions),
        "box_laps": [lap.lap for lap in report.laps_processed if lap.action == "BOX"],
        "actions": summarize(report)["actions"],
    }


def main() -> int:
    out_path = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/radio_compare_after.json")
    payload = {}
    for _name, export in RACES:
        fixture = build_fixture(export, track=_name)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
            json.dump(fixture, fh)
            tmp = fh.name
        out_dir = Path(tempfile.mkdtemp(prefix=f"radio_cmp_{_name}_"))
        try:
            report = run_fixture(fixture, _scenario(tmp, fixture), out_dir)
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)
            Path(tmp).unlink(missing_ok=True)
        payload[_name] = radio_table(report)
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"wrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())