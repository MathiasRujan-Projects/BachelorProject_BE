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

import gzip
import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence
from unittest import mock

from telemetry.decision_engine import GapContext
from telemetry.feature_validator import row_from_sql
from telemetry.race_state import LapSnapshot, mark_standing_starts
from telemetry.replay.processed import (
    ProcessedSource,
    signed_session_uid,
    telemetry_for_row,
    unsigned_session_uid,
)

LABEL = "REAL_PROCESSED"
FIXTURE_KIND = "real_processed_fixture"
RACE_CONTROL_CODES = ("RDFL", "LGOT", "SCAR", "CHQF", "SEND", "SSTA")

# Columns of feature_validator.LOAD_SQL, the query snapshots_from_db reads.
LAP_COLUMNS = (
    "lap_id", "session_uid", "vehicle_idx", "lap_number",
    "lap_time_ms", "is_outlap", "is_inlap", "is_valid",
    "compound_at_start", "tyre_age_at_start", "fuel_at_start_kg",
    "session_time_start", "session_time_end",
)
FEATURE_COLUMNS = (
    "delta_previous_lap_ms", "rolling_mean_3_lap_ms", "rolling_median_3_lap_ms",
    "rolling_mean_5_lap_ms", "pace_delta_from_stint_baseline_ms", "stint_id",
    "lap_in_stint", "tyre_wear_avg_start", "tyre_wear_avg_end", "tyre_wear_delta_avg",
    "fuel_at_end_kg", "fuel_consumed_kg", "ers_deployed_total_j", "ers_harvested_total_j",
    "avg_g_force_lat", "max_g_force_lat", "avg_g_force_long", "min_g_force_long",
    "max_yaw_rate", "total_damage_delta", "any_tyre_damage_increase", "start_position",
    "end_position", "positions_gained", "pit_this_lap", "had_safety_car",
    "max_sector_flag", "pct_full_throttle", "pct_heavy_brake", "pct_coasting",
    "pct_drs_open", "weather", "track_temperature", "air_temperature",
    "avg_speed_kmh", "max_speed_kmh",
    # Not in LOAD_SQL; lap_feature gap columns used for the GapContext.
    "avg_delta_to_front_ms", "avg_delta_to_leader_ms",
)


def _rows(folder: Path, table: str) -> list[dict[str, Any]]:
    path = folder / "tables" / f"public.{table}.jsonl.gz"
    if not path.is_file():
        return []
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line)["row"] for line in fh if line.strip()]


def build_fixture(
    export_dir: str | Path,
    *,
    track: str,
    first_lap: int | None = None,
    last_lap: int | None = None,
    source_note: str = "",
) -> dict[str, Any]:
    """Cut a small REAL_PROCESSED fixture out of one export session folder.

    Keeps the lap-level columns the completed-lap path reads, the race-control
    events and the ``safety_car_status`` transitions inside the lap window.
    High-rate tables (race_state, tyre_state, strategy_state, ...) are not copied.
    """
    folder = Path(export_dir)
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    if meta.get("fidelity") != "processed" or meta.get("synthetic") is not False:
        raise ValueError(f"{folder} is not a processed, non-synthetic export")
    session = _rows(folder, "session")[0]
    features = {row["lap_id"]: row for row in _rows(folder, "lap_feature")}
    laps_all = sorted(_rows(folder, "lap"), key=lambda r: (r["vehicle_idx"], r["lap_number"]))
    lo = first_lap if first_lap is not None else min(r["lap_number"] for r in laps_all)
    hi = last_lap if last_lap is not None else max(r["lap_number"] for r in laps_all)
    laps: list[dict[str, Any]] = []
    for row in laps_all:
        if not lo <= row["lap_number"] <= hi:
            continue
        feat = features.get(row["lap_id"])
        if feat is None:
            continue  # LOAD_SQL joins lap_feature; a lap without features is not loaded.
        merged = {key: row.get(key) for key in LAP_COLUMNS}
        merged.update({key: feat.get(key) for key in FEATURE_COLUMNS})
        laps.append(merged)
    if not laps:
        raise ValueError("no laps in the requested window")
    t_lo = min(r["session_time_start"] for r in laps if r["session_time_start"] is not None)
    t_hi = max(r["session_time_end"] for r in laps if r["session_time_end"] is not None)
    events_all = _rows(folder, "session_event")
    events = [
        {
            "event_type": ev["event_type"],
            "session_time": ev["session_time"],
            "event_details": ev.get("event_details") or {},
        }
        for ev in sorted(events_all, key=lambda e: (e["session_time"], e["id"]))
        if ev["event_type"] in RACE_CONTROL_CODES
    ]
    in_window = [ev for ev in events if t_lo - 1e-6 <= ev["session_time"] <= t_hi + 1e-6]
    lights_out = [ev["session_time"] for ev in events if ev["event_type"] == "LGOT"]
    status: list[list[float]] = []
    previous = None
    for row in sorted(_rows(folder, "session_condition"), key=lambda r: (r["session_time"], r["id"])):
        value = row.get("safety_car_status")
        if value != previous:
            status.append([row["session_time"], value])
            previous = value
    return {
        "kind": FIXTURE_KIND,
        "label": LABEL,
        "fidelity": "processed",
        "synthetic": False,
        "provenance": {
            "session_uid": int(session["session_uid"]),
            "track": track,
            "track_id": session.get("track_id"),
            "lap_range": [int(lo), int(hi)],
            "laps_kept": [r["lap_number"] for r in laps],
            "export_profile": meta.get("profile"),
            "tables": ["public.session", "public.lap", "public.lap_feature",
                       "public.session_event", "public.session_condition"],
            "trim": (
                "lap + lap_feature columns read by feature_validator.LOAD_SQL; "
                "session_event limited to RDFL/LGOT/SCAR/CHQF/SEND/SSTA inside the lap window; "
                "session_condition reduced to safety_car_status transitions; "
                "all LGOT times kept for standing-start marking. Values are copied unchanged."
            ),
            "source": source_note or f"export_db session folder {folder.name}",
        },
        "session": {
            "session_uid": int(session["session_uid"]),
            "track_id": session.get("track_id"),
            "session_type": session.get("session_type"),
            "total_laps_configured": session.get("total_laps_configured"),
            "primary_vehicle_idx": session.get("primary_vehicle_idx"),
        },
        "laps": laps,
        "events": in_window,
        "lights_out": lights_out,
        "safety_car_status": [s for s in status if t_lo - 1e-6 <= s[0] <= t_hi + 1e-6],
        "status_before_window": next(
            (s[1] for s in reversed(status) if s[0] < t_lo), status[0][1] if status else 0
        ),
    }


def load_fixture(path: str | Path) -> dict[str, Any]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if payload.get("kind") != FIXTURE_KIND or payload.get("label") != LABEL:
        raise ValueError(f"{path} is not a {LABEL} fixture")
    return payload


def _status_at(fixture: dict[str, Any], t: float) -> int:
    value = int(fixture.get("status_before_window") or 0)
    window_start = min(
        lap["session_time_start"]
        for lap in fixture["laps"]
        if lap.get("session_time_start") is not None
    )
    for at, status in fixture.get("safety_car_status") or []:
        if at < window_start - 1e-6:
            continue  # pre-window samples; status_before_window is the seed
        if at <= t + 1e-6:
            value = int(status or 0)
    return value


def to_source(fixture: dict[str, Any], *, path: str = "") -> ProcessedSource:
    """Fixture -> ``ProcessedSource`` (kind ``jsonl``) labelled REAL_PROCESSED."""
    prov = fixture["provenance"]
    ses = fixture["session"]
    track = prov["track"]
    views = []
    for lap in fixture["laps"]:
        row = dict(lap)
        row["track"] = track
        views.append(row_from_sql(row))
    snaps = [LapSnapshot.from_view(v) for v in views]
    lap_end = {(v.session_uid, v.vehicle_idx, v.lap_number): v.session_time_end for v in views}
    lights = {int(ses["session_uid"]): [float(t) for t in fixture.get("lights_out") or []]}
    snaps = mark_standing_starts(snaps, lights, lap_end)
    snaps.sort(key=lambda s: s.lap_number)
    total = ses.get("total_laps_configured")
    gaps: dict[int, GapContext] = {}
    telemetry: dict[int, dict[str, Any]] = {}
    by_lap = {lap["lap_number"]: lap for lap in fixture["laps"]}
    events = fixture.get("events") or []
    for snap in snaps:
        lap = by_lap[snap.lap_number]
        ahead = lap.get("avg_delta_to_front_ms")
        leader = lap.get("avg_delta_to_leader_ms")
        if ahead is not None or leader is not None:
            gaps[snap.lap_number] = GapContext(avg_delta_to_front_ms=ahead, avg_delta_to_leader_ms=leader)
        poll_row = {
            "session_uid": lap["session_uid"],
            "vehicle_idx": lap["vehicle_idx"],
            "lap_number": lap["lap_number"],
            "lap_time_ms": lap["lap_time_ms"],
            "end_position": lap.get("end_position"),
            "start_position": lap.get("start_position"),
            "track": track,
            "gap_ahead_ms": ahead,
            "gap_leader_ms": leader,
            "pit_this_lap": lap.get("pit_this_lap"),
            "fuel_at_end_kg": lap.get("fuel_at_end_kg"),
            "tyre_age_at_start": lap.get("tyre_age_at_start"),
        }
        poll = telemetry_for_row(poll_row, total_laps=total)
        t0 = lap.get("session_time_start")
        t1 = lap.get("session_time_end")
        status = _status_at(fixture, float(t1)) if t1 is not None else 0
        poll["session"]["safety_car_status"] = status
        poll["session_data"]["safety_car_status"] = status
        if ses.get("track_id") is not None:
            poll["session"]["track_id"] = ses["track_id"]
            poll["session_data"]["track_id"] = ses["track_id"]
        if t1 is not None:
            poll["session_time"] = float(t1)
        lap_events = [
            {"event_type": ev["event_type"], "timestamp": ev["session_time"], "event_details": ev["event_details"]}
            for ev in events
            if t0 is not None and t1 is not None and float(t0) - 1e-6 <= ev["session_time"] <= float(t1) + 1e-6
        ]
        poll["events_recent"] = lap_events
        telemetry[snap.lap_number] = poll
    uid = int(ses["session_uid"])
    return ProcessedSource(
        kind="jsonl",
        synthetic=False,
        label=LABEL,
        path=path,
        notes=(
            f"{LABEL}: decoded Postgres rows for {track} session {uid}, laps "
            f"{prov['lap_range'][0]}-{prov['lap_range'][1]}. No raw UDP, no socket, no parser. "
            "Lap-granular polls with the real race-control events of each lap."
        ),
        session_uid=signed_session_uid(uid),
        session_uid_unsigned=unsigned_session_uid(uid),
        vehicle_idx=int(fixture["laps"][0]["vehicle_idx"]),
        track=track,
        total_laps=int(total) if total is not None else None,
        version=None,
        laps_in_file=len(snaps),
        snapshots=tuple(snaps),
        gaps=gaps,
        telemetry_by_lap=telemetry,
    )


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
