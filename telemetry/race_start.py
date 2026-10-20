"""
PHASE 6 — race-start laps in degradation and pace fits.

CLI (from the Backend directory)::

    python -m telemetry.race_start diagnose

``diagnose`` prints, for every F1 26 race, the start evidence (events and
first-frame telemetry) and the residual of early / restart / post-stop laps
against the trend of the other clean laps of the same stint.
"""
from __future__ import annotations

import argparse
import logging
import sys
from typing import Any, Optional, Sequence

import numpy as np

from telemetry.race_state import LapSnapshot, group_by_car

logger = logging.getLogger("telemetry.race_start")


def _lap_tag(s: LapSnapshot, sc_laps: set[int]) -> Optional[str]:
    if s.lap_number <= 3:
        return f"race L{s.lap_number}"
    if (s.lap_number - 1) in sc_laps:
        return "after SC"
    if s.lap_in_stint is not None and s.lap_in_stint <= 2:
        return f"stint lap {s.lap_in_stint}"
    return None


def residual_rows(snapshots: Sequence[LapSnapshot]) -> list[dict[str, Any]]:
    """Residual of tagged laps vs OLS(age) of the untagged clean laps of the same stint."""
    from telemetry.strategy_model import corrected_time_ms

    out: list[dict[str, Any]] = []
    for _key, hist in sorted(group_by_car(snapshots).items()):
        hist = sorted(hist, key=lambda s: s.lap_number)
        sc_laps = {s.lap_number for s in hist if s.had_safety_car}
        for sid in sorted({s.stint_id for s in hist if s.stint_id is not None}):
            laps = [
                s for s in hist
                if s.stint_id == sid and s.lap_time_ms is not None and not s.is_outlap and not s.is_inlap
                and not s.pit_this_lap and not s.had_safety_car
                and corrected_time_ms(s) is not None and s.tyre_age_at_start is not None
            ]
            base = [x for x in laps if _lap_tag(x, sc_laps) is None]
            if len(base) < 4:
                continue
            a = np.asarray([x.tyre_age_at_start for x in base], dtype=float)
            y = np.asarray([corrected_time_ms(x) for x in base], dtype=float)
            b, c = np.polyfit(a, y, 1)
            sd = float(np.std(y - (b * a + c), ddof=2))
            for s in laps:
                tag = _lap_tag(s, sc_laps)
                if tag is None:
                    continue
                res = float(corrected_time_ms(s) - (b * s.tyre_age_at_start + c))  # type: ignore[operator]
                out.append({
                    "track": s.track, "session_uid": s.session_uid, "stint_id": sid, "lap": s.lap_number,
                    "age": s.tyre_age_at_start, "tag": tag, "resid_ms": res, "sigma_ms": sd,
                    "start_pos": s.start_position, "end_pos": s.end_position,
                })
    return out


def start_evidence(conn: Any, session_uid: int) -> dict[str, Any]:
    """Start-related events and the first lap-1 telemetry frame of the player car."""
    cur = conn.cursor()
    cur.execute(
        "select event_type, min(session_time), count(*) from session_event where session_uid=%s group by 1",
        (session_uid,),
    )
    events = {r[0]: (float(r[1]) if r[1] is not None else None, int(r[2])) for r in cur.fetchall()}
    cur.execute(
        """select rs.session_time, rs.lap_distance, rs.position, di.speed, rs.driver_status, rs.pit_status
           from race_state rs join driver_input di
             on di.session_uid=rs.session_uid and di.frame_id=rs.frame_id and di.vehicle_idx=rs.vehicle_idx
           where rs.session_uid=%s and rs.lap_number=1 order by rs.session_time limit 1""",
        (session_uid,),
    )
    first = cur.fetchone()
    return {"events": events, "first_frame": first}


def _diagnose() -> int:
    from telemetry.lap_builder import connect
    from telemetry.pit_loss import f1_26_races, load_sessions
    from telemetry.race_state import snapshots_from_db

    conn = connect()
    try:
        races = f1_26_races(load_sessions(conn))
        uids = {r.session_uid for r in races}
        for r in races:
            ev = start_evidence(conn, r.session_uid)
            print(getattr(r, "track", r.session_uid), ev["first_frame"], sorted(ev["events"].items()))
    finally:
        conn.close()
    snaps = [s for s in snapshots_from_db() if s.session_uid in uids]
    by_key = {(s.session_uid, s.lap_number): s for s in snaps}
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute(
            "select session_uid, lap_number, sector1_ms, sector2_ms, sector3_ms from lap where session_uid = any(%s)",
            (list(uids),),
        )
        sectors = {(r[0], r[1]): r[2:] for r in cur.fetchall()}
        cur.execute(
            """select e.session_uid, e.lap_number, e.event_type, count(*) from session_event e
               join session s on s.session_uid = e.session_uid
               where e.session_uid = any(%s) and e.event_type in ('OVTK','COLL','PENA')
                 and (e.vehicle_idx = s.primary_vehicle_idx or e.other_vehicle_idx = s.primary_vehicle_idx)
               group by 1, 2, 3""",
            (list(uids),),
        )
        events: dict[tuple[int, int], dict[str, int]] = {}
        for u, lap, et, n in cur.fetchall():
            events.setdefault((u, lap), {})[et] = int(n)
    finally:
        conn.close()
    med_sector: dict[int, list[float]] = {}
    for u in uids:
        rows = [sectors[k] for k in sectors if k[0] == u and k[1] > 3 and all(v is not None for v in sectors[k])
                and by_key.get(k) is not None and not by_key[k].had_safety_car and not by_key[k].is_inlap
                and not by_key[k].is_outlap and not by_key[k].pit_this_lap]
        if rows:
            med_sector[u] = [float(np.median([r[i] for r in rows])) for i in range(3)]
    print()
    for row in residual_rows(snaps):
        u, lap = row["session_uid"], row["lap"]
        s = by_key[(u, lap)]
        sec = sectors.get((u, lap))
        dsec = ""
        if sec and u in med_sector and all(v is not None for v in sec):
            dsec = "/".join(f"{(float(v) - m):+.0f}" for v, m in zip(sec, med_sector[u]))
        print(f"{row['track']:<12} stint {row['stint_id']} lap {lap:>2} age {row['age']:>2} {row['tag']:<12} "
              f"resid {row['resid_ms']:7.0f} sigma {row['sigma_ms']:5.0f} z {row['resid_ms'] / row['sigma_ms']:5.1f} "
              f"pos {row['start_pos']}->{row['end_pos']} flag {s.max_sector_flag} sectors-vs-median {dsec} "
              f"events {events.get((u, lap), {})}")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Race-start laps in degradation fits.")
    p.add_argument("command", choices=("diagnose", "starts", "audit"))
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    if args.command == "diagnose":
        return _diagnose()
    if args.command == "starts":
        return _starts()
    if args.command == "audit":
        report = audit()
        from telemetry.pit_loss import _write
        from telemetry.strategy_model import find_backend_dir

        _write(find_backend_dir() / "models" / "phase6" / "race_start" / "audit.json", report)
        for row in report["excluded_laps"]:
            print(f"{row['track']:<18} rule {row['rule']:<15} lap {row['lap']:>2} source {row['source']:<14} "
                  f"stint lap {row['lap_in_stint']} outlap {row['is_outlap']}")
        print()
        for row in report["stints"]:
            print(f"{row['track']:<18} stint {row['stint_id']:>2} laps {row['first_lap']:>2}-{row['last_lap']:>2} slope "
                  + "  ".join(f"{r} {row['slope_ms'][r]}" for r in report["rules"]))
        print("\nchecks:", report["checks"])
        return 0
    return 1


def audit() -> dict[str, Any]:
    """Laps each race-start rule removes from the clean-lap fits, and every stint's OLS slope under each rule.
    Checks that no out-lap-following, post-stop or safety-car restart lap is removed by ``standing_start``."""
    from telemetry.lap_builder import connect
    from telemetry.pit_loss import f1_26_races, load_sessions
    from telemetry.race_state import (
        RACE_START_RULES,
        is_start_affected,
        race_start_rule,
        snapshots_from_db,
        start_lap_source,
    )
    from telemetry.strategy_model import clean_stint_laps, corrected_time_ms, ols_slope

    conn = connect()
    try:
        races = f1_26_races(load_sessions(conn))
    finally:
        conn.close()
    uids = {r.session_uid for r in races}
    snaps = [s for s in snapshots_from_db() if s.session_uid in uids]
    excluded: list[dict[str, Any]] = []
    stints: list[dict[str, Any]] = []
    bad: list[str] = []
    for (_uid, _vid), hist in sorted(group_by_car(snaps).items()):
        hist = sorted(hist, key=lambda s: s.lap_number)
        sc = {s.lap_number for s in hist if s.had_safety_car}
        for rule in RACE_START_RULES[1:]:
            with race_start_rule(rule):
                for s in hist:
                    if is_start_affected(s, hist):
                        excluded.append({
                            "track": s.track, "session_uid": str(s.session_uid), "rule": rule, "lap": s.lap_number,
                            "source": start_lap_source(s) or "lap_after_start", "lap_in_stint": s.lap_in_stint,
                            "is_outlap": s.is_outlap,
                        })
                        if rule == "standing_start" and ((s.lap_number - 1) in sc or (s.lap_number > 1 and not s.standing_start)):
                            bad.append(f"{s.track} lap {s.lap_number}")
        for sid in sorted({s.stint_id for s in hist if s.stint_id is not None}):
            laps = [s for s in hist if s.stint_id == sid]
            last = max(laps, key=lambda s: s.lap_number)
            row: dict[str, Any] = {
                "track": hist[0].track, "session_uid": str(hist[0].session_uid), "stint_id": sid,
                "first_lap": laps[0].lap_number, "last_lap": last.lap_number, "slope_ms": {}, "n_clean": {},
            }
            for rule in RACE_START_RULES:
                with race_start_rule(rule):
                    clean = clean_stint_laps(hist, last)
                b = ols_slope([float(s.tyre_age_at_start) for s in clean], [corrected_time_ms(s) for s in clean]) if len(clean) >= 3 else None  # type: ignore[arg-type, misc]
                row["slope_ms"][rule] = None if b is None else round(b, 1)
                row["n_clean"][rule] = len(clean)
            if any(row["n_clean"][r] != row["n_clean"]["off"] for r in RACE_START_RULES) or len(laps) > 1:
                stints.append(row)
    changed = [r for r in stints if r["slope_ms"]["standing_start"] != r["slope_ms"]["off"]]
    return {
        "rules": list(RACE_START_RULES),
        "n_races": len(uids),
        "excluded_laps": excluded,
        "stints": stints,
        "checks": {
            "standing_start_removed_non_start_laps": bad,
            "stints_changed_by_standing_start": len(changed),
            "changed_stints_all_contain_a_start_lap": all(r["first_lap"] == 1 or r["n_clean"]["off"] != r["n_clean"]["standing_start"] for r in changed),
            "start_sources": sorted({(r["source"]) for r in excluded if r["rule"] == "standing_start"}),
        },
    }


def _starts() -> int:
    """Every lights-out event, the lap in progress and the player's speed around it."""
    from telemetry.lap_builder import connect

    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute(
            """select e.session_uid, t.name, e.session_time, e.lap_number, e.event_type
               from session_event e join session s on s.session_uid = e.session_uid
               left join track t on t.track_id = s.track_id
               where e.event_type in ('LGOT','RDFL') order by 1, 3"""
        )
        for uid, track, t, lap, et in cur.fetchall():
            cur.execute(
                """select rs.lap_number, rs.lap_distance, di.speed, rs.driver_status, rs.result_status
                   from race_state rs join driver_input di
                     on di.session_uid=rs.session_uid and di.frame_id=rs.frame_id and di.vehicle_idx=rs.vehicle_idx
                   join session s on s.session_uid = rs.session_uid and s.primary_vehicle_idx = rs.vehicle_idx
                   where rs.session_uid=%s and rs.session_time between %s and %s order by rs.session_time limit 1""",
                (uid, float(t) - 1.0, float(t) + 1.0),
            )
            print(track, et, round(float(t), 1), "event lap", lap, "player frame", cur.fetchone())
    finally:
        conn.close()
    from telemetry.race_state import snapshots_from_db
    from telemetry.strategy_model import corrected_time_ms

    for s in sorted(snapshots_from_db(), key=lambda s: (s.session_uid, s.lap_number)):
        if s.track == "Spa" and 10 <= s.lap_number <= 18:
            print(s.lap_number, s.lap_time_ms, round(corrected_time_ms(s) or 0), "out", s.is_outlap, "in", s.is_inlap,
                  "pit", s.pit_this_lap, "sc", s.had_safety_car, "stint", s.stint_id, s.lap_in_stint,
                  "age", s.tyre_age_at_start, "cmp", s.compound_at_start)
    return 0


if __name__ == "__main__":
    sys.exit(main())
