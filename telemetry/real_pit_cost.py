"""
Real-F1 pit-stop cost under green, VSC and safety car (OpenF1).

Why: ``sc_strategy`` prices a stop under SC / VSC as a fraction of the green-flag pit loss.
Those fractions were an assumption. This module measures them on real races.

Data: OpenF1 (https://openf1.org, free, no key for past sessions, 2023 onwards): ``laps``,
``pit`` (pit lane time and stationary time) and ``race_control`` (SC / VSC / red flag messages).
FastF1 reads the same F1 timing feed but it now needs an F1 account, so it is not used.

Method (per stop)
    A stop is the in-lap N (the lap with the ``pit`` row) plus the out-lap N+1 of one driver.
    cost = (in-lap + out-lap time of the driver)
         - (median in-lap + out-lap time of the drivers who did not pit on those laps).
    The reference is driven under the same track status, so the cost is what the stop costs
    on top of what everybody else loses to the slow field. The pit lane time (``lane_s``) and the
    stationary time (``stop_s``) do not depend on the field pace and are stored too.

Track status of the stop
    The SC / VSC / red periods come from the race control messages (deployed -> track clear).
    green   no overlap of the two laps with SC, VSC or red
    sc/vsc  the pit lane passage ([pit exit - lane time, pit exit]) is at least ``PURE`` under the
            period. ``lap_share`` = share of the two laps the period covers; the summary keeps only
            stops with ``lap_share`` >= ``MIN_LAP_SHARE`` (a stop on the first SC lap mixes green
            and SC laps in its cost).
    stops that touch a red flag, or an SC and a VSC together, are dropped.

CLI (from the Backend directory)::

    python -m telemetry.real_pit_cost --years 2023 2024 2025

Results are cached per race in ``.fastf1_cache/stops`` (git-ignored).
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

import numpy as np

logger = logging.getLogger("telemetry.real_pit_cost")

GREEN = "green"
SC = "sc"
VSC = "vsc"
RED = "red"
PERIODS = (GREEN, VSC, SC)

API = "https://api.openf1.org/v1/"
REQUEST_GAP_S = 0.6
MAX_RETRIES = 6

MIN_REFERENCE_DRIVERS = 8
MIN_COST_S = 5.0
MAX_COST_S = 60.0
PURE = 0.9  # share of the pit lane passage that must be under the period
MIN_LAP_SHARE = 0.5  # default share of the two laps the period must cover
DEFAULT_LANE_S = 22.0
QUANTILES = (10, 25, 50, 75, 90)
MIN_GROUP = 5

from telemetry.lap_builder import find_backend_dir

BACKEND_DIR = find_backend_dir()
CACHE_DIR = BACKEND_DIR / ".fastf1_cache"
RESULT_DIR = BACKEND_DIR / "models" / "real_pit_cost"
RESULT_FILE = "real_f1_pit_cost.json"


def _dt(text: str) -> datetime:
    return datetime.fromisoformat(text)


def periods_from_race_control(messages: Sequence[Mapping[str, Any]]) -> list[tuple[datetime, datetime, str]]:
    """(start, end, kind) of every SC / VSC / red period, from the race control messages.

    A period opens on "SAFETY CAR DEPLOYED", "VIRTUAL SAFETY CAR DEPLOYED" or a red flag, and
    closes on the next "TRACK CLEAR". An SC after a VSC replaces it.
    """
    rows = sorted(messages, key=lambda m: m["date"])
    out: list[tuple[datetime, datetime, str]] = []
    kind: Optional[str] = None
    start: Optional[datetime] = None

    def close(at: datetime) -> None:
        nonlocal kind, start
        if kind is not None and start is not None:
            out.append((start, at, kind))
        kind, start = None, None

    for m in rows:
        at = _dt(m["date"])
        text = str(m.get("message") or "").upper()
        category = m.get("category")
        flag = str(m.get("flag") or "").upper()
        if category == "SafetyCar" and "DEPLOYED" in text:
            new = VSC if "VIRTUAL" in text else SC
            if kind == new:
                continue
            if kind == SC and new == VSC:
                continue
            close(at)
            kind, start = new, at
        elif category == "Flag" and flag == "RED" and m.get("scope") == "Track":
            if kind != RED:
                close(at)
                kind, start = RED, at
        elif category == "Flag" and flag == "CLEAR" and m.get("scope") == "Track":
            close(at)
    if kind is not None and rows:
        close(_dt(rows[-1]["date"]))
    return out


def _overlap(a0: datetime, a1: datetime, b0: datetime, b1: datetime) -> float:
    return max(0.0, (min(a1, b1) - max(a0, b0)).total_seconds())


def _shares(start: datetime, end: datetime, periods: Sequence[tuple[datetime, datetime, str]]) -> dict[str, float]:
    span = (end - start).total_seconds()
    frac = {SC: 0.0, VSC: 0.0, RED: 0.0}
    if span <= 0:
        return frac
    for p0, p1, kind in periods:
        frac[kind] += _overlap(start, end, p0, p1) / span
    return frac


def classify_stop(
    laps_window: tuple[datetime, datetime],
    lane_window: tuple[datetime, datetime],
    periods: Sequence[tuple[datetime, datetime, str]],
) -> tuple[Optional[str], float]:
    """(period, lap_share) of a stop; ``(None, 0)`` when it cannot be used.

    ``laps_window`` is the in-lap plus the out-lap, ``lane_window`` the pit lane passage.
    green  nothing of SC / VSC / red in the two laps.
    sc/vsc the whole pit lane passage is under that period (so the stop really happened under
           it); ``lap_share`` is how much of the two laps the period covers. The cost is measured
           over the two laps, so a low share means a mixed green / SC measurement.
    red flag, or SC and VSC together: dropped.
    """
    laps = _shares(*laps_window, periods)
    if laps[RED] > 0.0:
        return None, 0.0
    if laps[SC] == 0.0 and laps[VSC] == 0.0:
        return GREEN, 0.0
    lane = _shares(*lane_window, periods)
    if lane[RED] > 0.0 or (lane[SC] > 0.0 and lane[VSC] > 0.0):
        return None, 0.0
    kind = SC if lane[SC] > 0.0 else VSC
    if lane[kind] < PURE:
        return None, 0.0
    return kind, min(1.0, laps[kind])


def stops_from_openf1(
    laps: Sequence[Mapping[str, Any]],
    pits: Sequence[Mapping[str, Any]],
    messages: Sequence[Mapping[str, Any]],
    *,
    year: int,
    circuit: str,
    event: str,
) -> list[dict[str, Any]]:
    """All usable stops of one race."""
    periods = periods_from_race_control(messages)
    by_lap = {(int(r["driver_number"]), int(r["lap_number"])): r for r in laps}
    pit_laps = {(int(p["driver_number"]), int(p["lap_number"])) for p in pits}

    ref_values: dict[int, list[float]] = defaultdict(list)
    for (driver, lap), r in by_lap.items():
        if r.get("lap_duration") is None or r.get("is_pit_out_lap") or (driver, lap) in pit_laps:
            continue
        ref_values[lap].append(float(r["lap_duration"]))
    ref = {lap: float(np.median(v)) for lap, v in ref_values.items() if len(v) >= MIN_REFERENCE_DRIVERS}

    out: list[dict[str, Any]] = []
    for p in pits:
        driver, lap = int(p["driver_number"]), int(p["lap_number"])
        a, b = by_lap.get((driver, lap)), by_lap.get((driver, lap + 1))
        if lap < 2 or a is None or b is None or not b.get("is_pit_out_lap"):
            continue
        if (driver, lap + 1) in pit_laps:
            continue
        if a.get("lap_duration") is None or b.get("lap_duration") is None:
            continue
        if lap not in ref or lap + 1 not in ref or not a.get("date_start") or not b.get("date_start"):
            continue
        start = _dt(a["date_start"])
        end = _dt(b["date_start"]) + timedelta(seconds=float(b["lap_duration"]))
        # ``pit.date`` is the pit exit; the lane passage ends there.
        exit_at = _dt(p["date"])
        lane_s = _num(p.get("lane_duration")) or DEFAULT_LANE_S
        period, lap_share = classify_stop((start, end), (exit_at - timedelta(seconds=lane_s), exit_at), periods)
        if period is None:
            continue
        cost = (float(a["lap_duration"]) + float(b["lap_duration"])) - (ref[lap] + ref[lap + 1])
        if not (MIN_COST_S <= cost <= MAX_COST_S):
            continue
        out.append(
            {
                "year": int(year),
                "circuit": circuit,
                "event": event,
                "driver": driver,
                "lap": lap,
                "period": period,
                "lap_share": round(lap_share, 3),
                "cost_s": round(cost, 3),
                "lane_s": _num(p.get("lane_duration")),
                "stop_s": _num(p.get("stop_duration")),
            }
        )
    return out


def _num(value: Any) -> Optional[float]:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return round(x, 3) if math.isfinite(x) else None


def _quantiles(values: Sequence[float]) -> dict[str, float]:
    arr = np.asarray(values, dtype=float)
    return {f"p{q}": round(float(np.percentile(arr, q)), 3) for q in QUANTILES}


def summarize(stops: Sequence[Mapping[str, Any]], *, min_lap_share: float = MIN_LAP_SHARE) -> dict[str, Any]:
    """Cost per period and the SC / VSC share of the green cost.

    The ratio of a stop is its cost divided by the median green cost of the same circuit
    (pooled over the seasons), so a slow pit lane does not leak into the ratio.
    """
    green_by_circuit: dict[str, list[float]] = defaultdict(list)
    for s in stops:
        if s["period"] == GREEN:
            green_by_circuit[s["circuit"]].append(float(s["cost_s"]))
    green_median = {c: float(np.median(v)) for c, v in green_by_circuit.items() if len(v) >= MIN_GROUP}

    def keep(s: Mapping[str, Any]) -> bool:
        return s["period"] == GREEN or float(s["lap_share"]) >= min_lap_share

    out: dict[str, Any] = {"min_lap_share": min_lap_share, "periods": {}, "circuits": {}}
    for period in PERIODS:
        rows = [s for s in stops if s["period"] == period and keep(s)]
        entry: dict[str, Any] = {"n": len(rows)}
        for field, name in (("cost_s", "cost_s"), ("lane_s", "lane_s"), ("stop_s", "stop_s")):
            values = [float(s[field]) for s in rows if s.get(field) is not None]
            if values:
                entry[name] = _quantiles(values)
        ratios = [float(s["cost_s"]) / green_median[s["circuit"]] for s in rows if s["circuit"] in green_median]
        if ratios and period != GREEN:
            entry["ratio"] = _quantiles(ratios)
            entry["ratio_n"] = len(ratios)
        out["periods"][period] = entry

    circuits: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for s in stops:
        if keep(s):
            circuits[s["circuit"]][s["period"]].append(float(s["cost_s"]))
    for circuit, per in sorted(circuits.items()):
        out["circuits"][circuit] = {
            p: {"n": len(v), "median_s": round(float(np.median(v)), 2)} for p, v in per.items() if v
        }
    return out


def suggested_factors(summary: Mapping[str, Any], *, low: str = "p25", high: str = "p75") -> dict[str, Any]:
    """STOP_FACTORS-shaped dict (low / central / high) from the ratio quantiles."""
    result: dict[str, Any] = {}
    for period in (SC, VSC):
        entry = summary.get("periods", {}).get(period) or {}
        ratio = entry.get("ratio")
        if ratio:
            result[period] = {"low": ratio[low], "central": ratio["p50"], "high": ratio[high], "n": entry.get("ratio_n")}
    return result


def _get(endpoint: str, **params: Any) -> list[dict[str, Any]]:
    import requests

    for attempt in range(MAX_RETRIES):
        time.sleep(REQUEST_GAP_S)
        resp = requests.get(API + endpoint, params=params, timeout=90)
        if resp.status_code == 429 or resp.status_code >= 500:
            time.sleep(2.0 * (attempt + 1))
            continue
        resp.raise_for_status()
        return resp.json()
    raise RuntimeError(f"OpenF1 {endpoint}: too many retries")


def _race_cache_path(session_key: int) -> Path:
    return CACHE_DIR / "stops" / f"{session_key}.json"


def collect(years: Iterable[int], *, refresh: bool = False) -> list[dict[str, Any]]:
    (CACHE_DIR / "stops").mkdir(parents=True, exist_ok=True)
    stops: list[dict[str, Any]] = []
    for year in years:
        sessions = _get("sessions", year=year, session_name="Race")
        for s in sorted(sessions, key=lambda x: x["date_start"]):
            if s.get("is_cancelled"):
                continue
            key = int(s["session_key"])
            path = _race_cache_path(key)
            if path.exists() and not refresh:
                stops.extend(json.loads(path.read_text(encoding="utf-8")))
                continue
            try:
                laps = _get("laps", session_key=key)
                pits = _get("pit", session_key=key)
                messages = _get("race_control", session_key=key)
                race = stops_from_openf1(
                    laps,
                    pits,
                    messages,
                    year=year,
                    circuit=str(s.get("location") or s.get("circuit_short_name")),
                    event=str(s.get("country_name")),
                )
            except Exception as exc:  # API hiccup or incomplete race: skip it, keep going
                logger.warning("%s %s skipped: %s", year, s.get("location"), exc)
                continue
            path.write_text(json.dumps(race), encoding="utf-8")
            counts = {p: sum(1 for r in race if r["period"] == p) for p in PERIODS}
            logger.info("%s %-16s stops %3d  green %3d  vsc %2d  sc %2d", year, s.get("location"), len(race), counts[GREEN], counts[VSC], counts[SC])
            stops.extend(race)
    return stops


def _print(summary: Mapping[str, Any]) -> None:
    print(f"\nreal F1 pit cost (SC / VSC stops with >= {summary['min_lap_share']:.0%} of the two laps under the period), seconds")
    print(f"{'period':7} {'n':>5} {'cost p25':>9} {'median':>7} {'p75':>6} {'lane med':>9} {'stop med':>9}   ratio to green p25 / p50 / p75")
    for period in PERIODS:
        e = summary["periods"].get(period) or {}
        if not e.get("n") or "cost_s" not in e:
            print(f"{period:7} {e.get('n', 0):>5}")
            continue
        c, lane, stop, ratio = e["cost_s"], e.get("lane_s"), e.get("stop_s"), e.get("ratio")
        lane_txt = f"{lane['p50']:>9.1f}" if lane else f"{'-':>9}"
        stop_txt = f"{stop['p50']:>9.1f}" if stop else f"{'-':>9}"
        ratio_txt = f"{ratio['p25']:.2f} / {ratio['p50']:.2f} / {ratio['p75']:.2f} (n={e['ratio_n']})" if ratio else "-"
        print(f"{period:7} {e['n']:>5} {c['p25']:>9.1f} {c['p50']:>7.1f} {c['p75']:>6.1f} {lane_txt} {stop_txt}   {ratio_txt}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Real F1 pit cost under green / VSC / SC (OpenF1)")
    p.add_argument("--years", type=int, nargs="+", default=[2023, 2024, 2025])
    p.add_argument("--refresh", action="store_true", help="ignore the per-race cache")
    p.add_argument("--min-lap-share", type=float, default=MIN_LAP_SHARE, help="share of the two laps the SC / VSC must cover")
    p.add_argument("--no-save", action="store_true")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")

    stops = collect(args.years, refresh=args.refresh)
    if not stops:
        print("no stops collected", file=sys.stderr)
        return 1
    for share in (0.0, 0.5, 0.8):
        n = {pe: sum(1 for s in stops if s["period"] == pe and float(s["lap_share"]) >= share) for pe in (VSC, SC)}
        print(f"stops with >= {share:.0%} of the two laps under the period: vsc {n[VSC]}, sc {n[SC]}")
    summary = summarize(stops, min_lap_share=args.min_lap_share)
    _print(summary)
    factors = suggested_factors(summary)
    print("\nsuggested factors (low p25 / central p50 / high p75):")
    print(json.dumps(factors, indent=2))
    if not args.no_save:
        RESULT_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "years": args.years,
            "source": "OpenF1 laps / pit / race_control",
            "n_stops": len(stops),
            "summary": summary,
            "suggested_factors": factors,
        }
        path = RESULT_DIR / RESULT_FILE
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"\nsaved {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
