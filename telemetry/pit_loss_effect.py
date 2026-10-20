"""
PHASE 6 item 1 — effect of the measured pit loss on strategy calls (replay study).

CLI (from the Backend directory)::

    python -m telemetry.pit_loss_effect --version v1

Every F1 26 race is replayed lap by lap through the strategy simulator with the
same pace prior and wing cost, changing only the pit loss:

    fixed_18s      PHASE 5 v2 baseline (fixed 18 s)
    chronological  pit_loss_v1 from races first seen before this race
                   (what the live engineer would have used)
    next_visit     pit_loss_v1 from every race including this one: what the
                   engineer will use the next time at this circuit. In-sample
                   for this race; shown for illustration, not as evaluation.

The pace prior and wing cost are fitted on races first seen before the replayed
race only (strict chronology). The first race has no history and is skipped.

There is no ground-truth optimal strategy, so this reports how the calls
change (box laps, planned stop count, first box call vs the actual stop), not
an accuracy score. Writes models/phase6/pit_loss/<version>/strategy_effect.json.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from typing import Any, Optional, Sequence

from telemetry.pit_loss import (
    SessionInfo,
    StopMeasurement,
    _write,
    models_dir,
    pit_loss_for,
    profile_as_of,
)
from telemetry.race_state import LapSnapshot, group_by_car

logger = logging.getLogger("telemetry.pit_loss_effect")

VARIANTS: tuple[str, ...] = ("fixed_18s", "chronological", "next_visit")


def _replay_race(job: dict[str, Any]) -> dict[str, Any]:
    from telemetry.strategy_model import fit_prior
    from telemetry.strategy_sim import damage_for, fit_damage_cost, simulate

    race: SessionInfo = job["race"]
    hist: list[LapSnapshot] = job["hist"]
    earlier: list[LapSnapshot] = job["earlier"]
    stops: list[StopMeasurement] = job["stops"]
    wing_earlier = job["wing_earlier"]
    wing_by_lap: dict[int, float] = job["wing_by_lap"]
    total = job["total_laps"]
    out: dict[str, Any] = {"session_uid": str(race.session_uid), "track": race.track, "total_laps": total}
    if not earlier:
        out["skipped"] = "no earlier race"
        return out
    prior = fit_prior(earlier)
    cost = fit_damage_cost(earlier, wing_earlier)
    pit = {
        "fixed_18s": pit_loss_for(None, race.track),
        "chronological": pit_loss_for(profile_as_of(stops, as_of=race.first_seen_at), race.track),
        "next_visit": pit_loss_for(profile_as_of(stops), race.track),
    }
    out["pit_loss"] = pit
    out["actual_stop_laps"] = [
        r[0].lap_number for r in _runs([s.lap_number for s in hist if s.pit_this_lap], hist)
    ]
    laps: dict[str, list[dict[str, Any]]] = {v: [] for v in VARIANTS}
    for s in hist:
        for v in VARIANTS:
            r = simulate(
                s,
                hist,
                prior,
                total_laps=total,
                damage=damage_for(cost, wing_by_lap.get(s.lap_number, 0.0)),
                wing_by_lap=wing_by_lap,
                pit_loss=pit[v],
            )
            if not r.get("available"):
                continue
            laps[v].append(
                {
                    "lap": s.lap_number,
                    "box": bool(r["box_this_lap"]),
                    "n_stops": r["best"]["n_stops"],
                    "plan": [x["lap"] for x in r["best"]["stops"]],
                }
            )
    out["laps"] = laps
    return out


def _runs(pit_laps: Sequence[int], hist: Sequence[LapSnapshot]) -> list[list[LapSnapshot]]:
    by = {s.lap_number: s for s in hist}
    runs: list[list[LapSnapshot]] = []
    for n in sorted(pit_laps):
        if runs and n == runs[-1][-1].lap_number + 1:
            runs[-1].append(by[n])
        else:
            runs.append([by[n]])
    return runs


def summarise(results: Sequence[dict[str, Any]]) -> dict[str, Any]:
    per_race: list[dict[str, Any]] = []
    totals = {v: {"laps": 0, "box_calls": 0, "stops_sum": 0} for v in VARIANTS}
    changed = {"chronological": 0, "next_visit": 0}
    compared = 0
    for r in results:
        if r.get("skipped"):
            per_race.append({"track": r["track"], "skipped": r["skipped"]})
            continue
        base = {x["lap"]: x for x in r["laps"]["fixed_18s"]}
        row: dict[str, Any] = {
            "track": r["track"],
            "actual_stops": r["actual_stop_laps"],
            "pit_loss_s": {v: round(r["pit_loss"][v]["pit_loss_ms"] / 1000.0, 1) for v in VARIANTS},
        }
        for v in VARIANTS:
            xs = r["laps"][v]
            totals[v]["laps"] += len(xs)
            totals[v]["box_calls"] += sum(1 for x in xs if x["box"])
            totals[v]["stops_sum"] += sum(x["n_stops"] for x in xs)
            first = next((x for x in xs), None)
            row[v] = {
                "box_call_laps": [x["lap"] for x in xs if x["box"]],
                "plan_at_first_lap": None if first is None else {"lap": first["lap"], "stops": first["plan"]},
                "mean_planned_stops": round(sum(x["n_stops"] for x in xs) / len(xs), 2) if xs else None,
            }
        for v in ("chronological", "next_visit"):
            other = {x["lap"]: x for x in r["laps"][v]}
            diff = [lap for lap in base if lap in other and base[lap]["box"] != other[lap]["box"]]
            row[v]["box_call_changed_laps"] = diff
            changed[v] += len(diff)
        compared += len(base)
        per_race.append(row)
    return {
        "variants": list(VARIANTS),
        "laps_compared": compared,
        "box_call_changes_vs_fixed": changed,
        "totals": {
            v: {
                "laps": t["laps"],
                "box_calls": t["box_calls"],
                "mean_planned_stops": round(t["stops_sum"] / t["laps"], 2) if t["laps"] else None,
            }
            for v, t in totals.items()
        },
        "per_race": per_race,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    from telemetry.pit_loss import f1_26_races, load_sessions
    from telemetry.lap_builder import connect
    from telemetry.race_state import snapshots_from_db
    from telemetry.strategy_sim import load_lap_wing_damage, session_total_laps

    p = argparse.ArgumentParser(description="Strategy effect of the measured pit loss (replay).")
    p.add_argument("--version", required=True, help="pit-loss version directory, e.g. v1")
    p.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")

    vdir = models_dir() / args.version
    stops = [StopMeasurement(**row) for row in json.loads((vdir / "stops.json").read_text(encoding="utf-8"))]
    conn = connect()
    try:
        races = sorted(f1_26_races(load_sessions(conn)), key=lambda s: s.first_seen_at)
    finally:
        conn.close()
    snaps = snapshots_from_db()
    wing = load_lap_wing_damage()
    jobs = []
    for i, race in enumerate(races):
        earlier_uids = {r.session_uid for r in races[:i]}
        cars = group_by_car([s for s in snaps if s.session_uid == race.session_uid])
        if not cars:
            continue
        (uid, vid), hist = sorted(cars.items())[0]
        hist = sorted(hist, key=lambda s: s.lap_number)
        jobs.append(
            {
                "race": race,
                "hist": hist,
                "earlier": [s for s in snaps if s.session_uid in earlier_uids],
                "wing_earlier": {k: w for k, w in wing.items() if k[0] in earlier_uids},
                "wing_by_lap": {lap: w.max_pct for (u, v, lap), w in wing.items() if u == uid and v == vid},
                "stops": stops,
                "total_laps": session_total_laps(uid) or max(s.lap_number for s in hist),
            }
        )
    with ProcessPoolExecutor(max_workers=args.workers) as ex:
        results = list(ex.map(_replay_race, jobs))
    summary = summarise(results)
    _write(vdir / "strategy_effect.json", {"summary": summary, "races": results})
    print(json.dumps({k: summary[k] for k in ("laps_compared", "box_call_changes_vs_fixed", "totals")}, indent=2))
    for row in summary["per_race"]:
        if row.get("skipped"):
            print(f"{row['track']:<18} skipped: {row['skipped']}")
            continue
        ps = row["pit_loss_s"]
        print(
            f"{row['track']:<18} pit {ps['fixed_18s']:.1f}/{ps['chronological']:.1f}/{ps['next_visit']:.1f} s  "
            f"actual {row['actual_stops']}  "
            + "  ".join(
                f"{v}: box {row[v]['box_call_laps']} stops~{row[v]['mean_planned_stops']}" for v in VARIANTS
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
