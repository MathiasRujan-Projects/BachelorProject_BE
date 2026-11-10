"""
Pit-stop cost under green / VSC / SC in this project's own recorded races (other cars).

Same question as ``real_pit_cost`` (which uses real F1), asked of the game: does a stop under
the safety car cost a smaller fraction of a green stop than it does in real F1?

Data: ``opponent_lap`` (every car, every lap: lap time, ``pitted``, ``num_pit_stops_end``,
``session_time_end``) and ``session_condition.safety_car_status`` (0 none, 1 SC, 2 VSC, 3 formation).
Only sessions with opponent data can be used.

Method (per stop), the same as ``real_pit_cost``
    A stop is the run of consecutive laps flagged ``pitted`` in which the stop counter goes up
    (the lap the car enters the pit lane and the lap it leaves it).
    cost = (sum of those lap times) - (sum of the median lap time of the cars that did not pit
    on the same laps). The reference is driven under the same track status.
    The track status is the share of the stop's laps that falls inside an SC / VSC period.

CLI (from the Backend directory)::

    python -m telemetry.sc_pit_loss
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import numpy as np

from telemetry.real_pit_cost import (
    GREEN,
    MAX_COST_S,
    MIN_COST_S,
    MIN_LAP_SHARE,
    MIN_REFERENCE_DRIVERS,
    RED,
    SC,
    VSC,
    summarize,
)

logger = logging.getLogger("telemetry.sc_pit_loss")

STATUS_KIND = {1: SC, 2: VSC}
MIN_PERIOD_S = 5.0
MAX_GROUP_LAPS = 3

RESULT_DIR = Path(__file__).resolve().parent.parent / "models" / "real_pit_cost"
RESULT_FILE = "game_pit_cost.json"


def periods_from_conditions(rows: Sequence[tuple[float, Optional[int]]]) -> list[tuple[float, float, str]]:
    """(start, end, kind) in session seconds from ``(session_time, safety_car_status)`` samples.

    Periods shorter than ``MIN_PERIOD_S`` are dropped (the game flickers VSC for a moment).
    """
    ordered = sorted((float(t), s) for t, s in rows if t is not None)
    out: list[tuple[float, float, str]] = []
    kind: Optional[str] = None
    start = 0.0
    for t, status in ordered:
        new = STATUS_KIND.get(int(status)) if status is not None else None
        if new != kind:
            if kind is not None and t - start >= MIN_PERIOD_S:
                out.append((start, t, kind))
            kind, start = new, t
    if kind is not None and ordered and ordered[-1][0] - start >= MIN_PERIOD_S:
        out.append((start, ordered[-1][0], kind))
    return out


def _share(a0: float, a1: float, periods: Sequence[tuple[float, float, str]]) -> dict[str, float]:
    span = a1 - a0
    frac = {SC: 0.0, VSC: 0.0}
    if span <= 0:
        return frac
    for p0, p1, kind in periods:
        frac[kind] += max(0.0, min(a1, p1) - max(a0, p0)) / span
    return frac


def stops_from_opponent_laps(
    laps: Sequence[Mapping[str, Any]],
    periods: Sequence[tuple[float, float, str]],
    *,
    circuit: str,
    session_uid: int,
) -> list[dict[str, Any]]:
    """All usable stops of one session (``laps``: ``opponent_lap`` rows of every car)."""
    by_car: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
    for r in laps:
        by_car[int(r["vehicle_idx"])].append(r)
    for rows in by_car.values():
        rows.sort(key=lambda r: int(r["lap_number"]))

    ref_values: dict[int, list[float]] = defaultdict(list)
    for r in laps:
        if r.get("lap_time_ms") and r.get("pitted") == 0:
            ref_values[int(r["lap_number"])].append(float(r["lap_time_ms"]) / 1000.0)
    ref = {n: float(np.median(v)) for n, v in ref_values.items() if len(v) >= MIN_REFERENCE_DRIVERS}

    out: list[dict[str, Any]] = []
    for car, rows in by_car.items():
        i = 0
        while i < len(rows):
            if rows[i].get("pitted") != 1:
                i += 1
                continue
            j = i
            while j + 1 < len(rows) and rows[j + 1].get("pitted") == 1 and int(rows[j + 1]["lap_number"]) == int(rows[j]["lap_number"]) + 1:
                j += 1
            group = rows[i : j + 1]
            i = j + 1
            if len(group) > MAX_GROUP_LAPS or int(group[0]["lap_number"]) < 2:
                continue
            before = rows[i - len(group) - 1].get("num_pit_stops_end") if i - len(group) - 1 >= 0 else 0
            counters = [g.get("num_pit_stops_end") for g in group]
            if before is None or any(c is None for c in counters) or int(counters[-1]) - int(before) != 1:
                continue
            times = [g.get("lap_time_ms") for g in group]
            ends = [g.get("session_time_end") for g in group]
            laps_n = [int(g["lap_number"]) for g in group]
            if any(t is None for t in times) or any(e is None for e in ends) or any(n not in ref for n in laps_n):
                continue
            start = float(ends[0]) - float(times[0]) / 1000.0
            end = float(ends[-1])
            frac = _share(start, end, periods)
            if frac[SC] > 0.0 and frac[VSC] > 0.0:
                continue
            if frac[SC] == 0.0 and frac[VSC] == 0.0:
                period, share = GREEN, 0.0
            else:
                period = SC if frac[SC] > 0.0 else VSC
                share = min(1.0, frac[period])
            cost = sum(float(t) / 1000.0 for t in times) - sum(ref[n] for n in laps_n)
            if not (MIN_COST_S <= cost <= MAX_COST_S):
                continue
            out.append(
                {
                    "session_uid": int(session_uid),
                    "circuit": circuit,
                    "vehicle_idx": car,
                    "lap": laps_n[0],
                    "period": period,
                    "lap_share": round(share, 3),
                    "cost_s": round(cost, 3),
                    "lane_s": None,
                    "stop_s": None,
                }
            )
    return out


def collect() -> list[dict[str, Any]]:
    from telemetry.lap_builder import connect
    from telemetry.opponent_telemetry import load_opponent_laps

    conn = connect()
    stops: list[dict[str, Any]] = []
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT DISTINCT ol.session_uid, COALESCE(t.name, ol.session_uid::text)
                   FROM opponent_lap ol JOIN session s USING (session_uid)
                   LEFT JOIN track t ON t.track_id = s.track_id ORDER BY 1"""
            )
            sessions = cur.fetchall()
        for uid, name in sessions:
            laps = load_opponent_laps(conn, int(uid))
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT session_time, safety_car_status FROM session_condition WHERE session_uid = %s ORDER BY session_time",
                    (int(uid),),
                )
                periods = periods_from_conditions(cur.fetchall())
            race = stops_from_opponent_laps(laps, periods, circuit=str(name), session_uid=int(uid))
            counts = {p: sum(1 for s in race if s["period"] == p) for p in (GREEN, VSC, SC)}
            logger.info(
                "%-20s periods %s  stops %3d  green %3d  vsc %2d  sc %2d",
                name,
                [(round(a), round(b), k) for a, b, k in periods],
                len(race),
                counts[GREEN],
                counts[VSC],
                counts[SC],
            )
            stops.extend(race)
    finally:
        conn.close()
    return stops


def _fmt(entry: Mapping[str, Any]) -> str:
    if not entry.get("n") or "cost_s" not in entry:
        return f"n={entry.get('n', 0)}"
    c, r = entry["cost_s"], entry.get("ratio")
    ratio = f"ratio {r['p25']:.2f} / {r['p50']:.2f} / {r['p75']:.2f} (n={entry['ratio_n']})" if r else "no ratio"
    return f"n={entry['n']:>3}  cost p25/p50/p75 {c['p25']:.1f} / {c['p50']:.1f} / {c['p75']:.1f} s  {ratio}"


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Pit cost under green / VSC / SC in the recorded races (other cars)")
    p.add_argument("--min-lap-share", type=float, default=MIN_LAP_SHARE)
    p.add_argument("--no-save", action="store_true")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    stops = collect()
    if not stops:
        print("no stops found (no opponent data?)", file=sys.stderr)
        return 1
    real_path = RESULT_DIR / "real_f1_pit_cost.json"
    real = json.loads(real_path.read_text(encoding="utf-8"))["summary"]["periods"] if real_path.exists() else {}
    for share in (0.0, args.min_lap_share, 0.8):
        s = summarize(stops, min_lap_share=share)
        print(f"\nthe game, stops with >= {share:.0%} of their laps under the period")
        for period in (GREEN, VSC, SC):
            print(f"  {period:6} {_fmt(s['periods'][period])}")
    print("\nreal F1 (OpenF1 2023-2025), for comparison")
    for period in (GREEN, VSC, SC):
        if period in real:
            print(f"  {period:6} {_fmt(real[period])}")
    if not args.no_save:
        RESULT_DIR.mkdir(parents=True, exist_ok=True)
        s = summarize(stops, min_lap_share=args.min_lap_share)
        (RESULT_DIR / RESULT_FILE).write_text(
            json.dumps({"source": "opponent_lap + session_condition", "n_stops": len(stops), "summary": s}, indent=2),
            encoding="utf-8",
        )
        print(f"\nsaved {RESULT_DIR / RESULT_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
