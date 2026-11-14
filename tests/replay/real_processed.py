"""REAL_PROCESSED replay: real database rows played through the processed harness.

This module is test wiring. It does not change production code.

Input is either an ``export_db`` session folder (``tables/*.jsonl.gz``, kept
outside git under ``replay_exports``) or a small trimmed fixture in
``tests/replay/real/*.json`` that was cut from such a folder by
``build_fixture``. Both are decoded Postgres rows, so the fidelity is
``processed``: no socket, no parser, no listener and no database writer run.

The lap rows are turned into ``LapSnapshot`` objects through the same
production functions the database path uses (``feature_validator.row_from_sql``,
``LapSnapshot.from_view`` and ``race_state.mark_standing_starts``). Each lap's
poll carries the real race-control events of that lap (``RDFL``, ``LGOT``,
``SCAR``, ``CHQF``) and the real ``safety_car_status`` at the end of the lap.
Nothing is invented: a lap missing from the export stays missing.

The poll is lap-granular. The live engineer polls about once a second, so a
safety-car status that lasts less than two lap ends is not seen by the
debounced watcher here. Event packets (RDFL, LGOT, SCAR) are exact.

The source is driven by ``telemetry.replay.harness._play_jsonl`` (real Phase 5
simulate and forecast, pit window, red-flag and safety-car deciders, rules radio
planner) by swapping the harness loader for this source only.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence
from unittest import mock
from telemetry.replay.processed import (
    REAL_PROCESSED_FIXTURE_KIND,
    REAL_PROCESSED_LABEL,
    ProcessedSource,
    build_real_processed_fixture,
    real_processed_fixture_to_source,
    signed_session_uid,
    unsigned_session_uid,
)

LABEL = REAL_PROCESSED_LABEL
FIXTURE_KIND = REAL_PROCESSED_FIXTURE_KIND

build_fixture = build_real_processed_fixture


def load_fixture(path: str | Path) -> dict[str, Any]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if payload.get("kind") != FIXTURE_KIND or payload.get("label") != LABEL:
        raise ValueError(f"{path} is not a {LABEL} fixture")
    return payload


def to_source(fixture: dict[str, Any], *, path: str = "") -> ProcessedSource:
    return real_processed_fixture_to_source(fixture, path=path)


@contextmanager
def patched_loader(source: ProcessedSource) -> Iterator[None]:
    """Make the harness load ``source`` for the scenario run inside this block.

    A window that starts after lap 1 seeds the progress store with the lap
    before the window, like the ``seed`` step of the recovery fixtures, so the
    laps outside the window are not reported as skipped.
    """
    from telemetry.live_race_engineer import MemoryProgress

    first = min((s.lap_number for s in source.snapshots), default=1)

    def _progress() -> MemoryProgress:
        store = MemoryProgress()
        if first > 1 and source.session_uid is not None and source.vehicle_idx is not None:
            store.set(int(source.session_uid), int(source.vehicle_idx), first - 1)
        return store

    with mock.patch("telemetry.replay.harness.load_processed", return_value=source), mock.patch(
        "telemetry.replay.harness.MemoryProgress", side_effect=_progress
    ):
        yield


INVARIANT_ASSERTIONS = (
    "no_duplicate_lap_processing",
    "no_duplicate_radio_playback",
    "voice_consistency",
    "no_blocked_orchestration",
    "no_unauthorized_promotion",
    "no_unexpected_exceptions",
    "no_duplicate_session_creation",
    "talkback_isolation",
)


def scenario_dict(
    fixture: dict[str, Any],
    *,
    scenario_id: str,
    source_path: str,
    expected: dict[str, Any] | None = None,
    extra_assertions: Sequence[dict[str, Any]] = (),
    tags: Sequence[str] = ("real_processed",),
    description: str | None = None,
) -> dict[str, Any]:
    prov = fixture["provenance"]
    uid = unsigned_session_uid(int(fixture["session"]["session_uid"]))
    body = {"data_origin": LABEL}
    body.update(expected or {})
    return {
        "replay_format_version": 1,
        "id": scenario_id,
        "description": description
        or (
            f"{LABEL} {prov['track']} session {prov['session_uid']} laps "
            f"{prov['lap_range'][0]}-{prov['lap_range'][1]}. Decoded Postgres rows, not raw UDP."
        ),
        "fidelity": "processed",
        "mode": "processed",
        "synthetic": False,
        "source_path": source_path,
        "session_uid": uid,
        "track": prov["track"],
        "pace": "flat",
        "speed": 1000.0,
        "expected": body,
        "assertions": [{"name": n, "params": {}} for n in INVARIANT_ASSERTIONS]
        + [{"name": "repeated_box_without_pit", "params": {"max_consecutive_box": 3}}]
        + list(extra_assertions),
        "tags": list(tags),
    }


def run_fixture(fixture: dict[str, Any], scenario: dict[str, Any], out_dir: str | Path):
    """Run one REAL_PROCESSED scenario through ``harness.run_scenario``."""
    from telemetry.replay.contract import Scenario
    from telemetry.replay.harness import run_scenario

    source = to_source(fixture, path=scenario["source_path"])
    with patched_loader(source):
        return run_scenario(Scenario.from_dict(scenario), out_dir)


def summarize(report: Any) -> dict[str, Any]:
    """Compact facts from a report for tables and tests."""
    rows = list(report.session_transitions)
    decisions = [r for r in rows if r.get("kind") == "lap_decision"]
    actions: dict[str, int] = {}
    for lap in report.laps_processed:
        actions[str(lap.action)] = actions.get(str(lap.action), 0) + 1
    radio_codes: dict[str, int] = {}
    for row in rows:
        if row.get("kind") == "radio_timing" and row.get("code"):
            radio_codes[row["code"]] = radio_codes.get(row["code"], 0) + 1
    track_rows = [r for r in rows if str(r.get("code") or "").startswith("track:")]
    return {
        "laps_processed": len(report.laps_processed),
        "decided_laps": [lap.lap for lap in report.laps_processed],
        "box_laps": [lap.lap for lap in report.laps_processed if lap.action == "BOX"],
        "actions": actions,
        "lap_decisions": len(decisions),
        "skipped_laps": [int(r["lap"]) for r in rows if r.get("kind") == "lap_skipped"],
        "radio_events": len(report.radio_events),
        "radio_codes": radio_codes,
        "track_codes": [(r.get("code"), r.get("lap")) for r in track_rows],
        "exceptions": len(report.exceptions),
        "assertions_failed": [a.name for a in report.assertions if not a.passed],
        "result": report.result,
        "coverage": report.coverage,
        "coverage_gaps": list(report.coverage_gaps),
        "synthetic": report.synthetic,
        "assertions": len(report.assertions),
        "duration_s": report.duration_s,
    }


def load_real_scenario(path: str | Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Scenario JSON plus the fixture it names. ``source_path`` is repo-relative."""
    from telemetry.replay.processed import resolve_source

    scenario = json.loads(Path(path).read_text(encoding="utf-8"))
    if (scenario.get("expected") or {}).get("data_origin") != LABEL:
        raise ValueError(f"{path} is not a {LABEL} scenario")
    fixture = load_fixture(resolve_source(scenario["source_path"]))
    return scenario, fixture


def run_dir(scenario_dir: str | Path, out_dir: str | Path, tags: Sequence[str] | None = None) -> list[Any]:
    reports = []
    for path in sorted(Path(scenario_dir).glob("*.json")):
        scenario, fixture = load_real_scenario(path)
        if tags is not None and not set(tags) & set(scenario.get("tags") or []):
            continue
        reports.append(run_fixture(fixture, scenario, Path(out_dir) / scenario["id"]))
    return reports


def main(argv: Sequence[str] | None = None) -> int:
    import argparse
    import os

    os.environ.setdefault("F1_RADIO_PLANNER", "rules")
    parser = argparse.ArgumentParser(prog="python -m tests.replay.real_processed")
    sub = parser.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="cut a REAL_PROCESSED fixture from an export_db session folder")
    b.add_argument("--export", required=True)
    b.add_argument("--track", required=True)
    b.add_argument("--laps", help="first-last, inclusive")
    b.add_argument("--out", required=True)
    b.add_argument("--source-note", default="")
    r = sub.add_parser("run", help="run REAL_PROCESSED scenarios")
    r.add_argument("--dir", default=str(Path(__file__).resolve().parent / "real_scenarios"))
    r.add_argument("--out", required=True)
    r.add_argument("--tags", default=None, help="comma-separated")
    args = parser.parse_args(argv)
    if args.cmd == "build":
        lo = hi = None
        if args.laps:
            lo, hi = (int(x) for x in args.laps.split("-", 1))
        fixture = build_fixture(args.export, track=args.track, first_lap=lo, last_lap=hi, source_note=args.source_note)
        out = Path(args.out)
        if out.exists():
            raise SystemExit(f"{out} exists; not overwriting")
        out.write_text(json.dumps(fixture, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote {out} ({out.stat().st_size} bytes, {len(fixture['laps'])} laps)")
        return 0
    tags = [t for t in args.tags.split(",") if t] if args.tags else None
    counts = {"pass": 0, "fail": 0, "skip": 0}
    for report in run_dir(args.dir, args.out, tags):
        facts = summarize(report)
        result = report.result or "fail"
        if result == "pass" and facts["assertions_failed"]:
            result = "fail"
        counts[result] += 1
        print(
            f"{result.upper()} {report.scenario_id}: coverage={report.coverage} "
            f"synthetic={str(report.synthetic).lower()} laps={facts['laps_processed']} "
            f"box={facts['box_laps']} skipped={facts['skipped_laps']} radio={facts['radio_events']} "
            f"track={facts['track_codes']} failed={facts['assertions_failed']}"
        )
    print(f"scenarios: {sum(counts.values())} pass={counts['pass']} fail={counts['fail']} skip={counts['skip']}")
    return 1 if counts["fail"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
