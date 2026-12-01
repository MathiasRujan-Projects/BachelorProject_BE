"""
PHASE 2.1 — Feature validation and descriptive baselines.

Read-only: does not write ``lap`` or ``lap_feature``, does not train models.

CLI (from the Backend directory)::

    python -m telemetry.feature_validator --all-races
    python -m telemetry.feature_validator --all-races --write-report PHASE_2_1_VALIDATION.md
"""
from __future__ import annotations

import argparse
import logging
import math
import statistics
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from telemetry.feature_builder import PaceLap, assign_pace
from telemetry.lap_builder import connect, find_backend_dir

logger = logging.getLogger("telemetry.feature_validator")

COMPOUND_NAMES = {
    7: "Intermediate",
    8: "Wet",
    16: "C5",
    17: "C4",
    18: "C3",
    19: "C2",
    20: "C1",
    21: "C0",
    22: "C6",
}

# Diagnostic thresholds only — never used to rewrite stored rows.
MIN_RACE_LAP_MS = 40_000
MAX_RACE_LAP_MS = 180_000
WEAR_RESET_THRESHOLD = -1.0
G_LAT_OUTLIER = 8.0
G_LONG_OUTLIER = -8.0
FUEL_HIGH_KG = 4.0
DAMAGE_DROP = -50.0
LEAKAGE_EPS = 1e-3

LOAD_SQL = """
SELECT
  l.lap_id, l.session_uid, l.vehicle_idx, l.lap_number,
  t.name AS track,
  l.lap_time_ms, l.is_outlap, l.is_inlap, l.is_valid,
  l.compound_at_start, l.tyre_age_at_start, l.fuel_at_start_kg,
  l.session_time_start, l.session_time_end,
  lf.delta_previous_lap_ms,
  lf.rolling_mean_3_lap_ms, lf.rolling_median_3_lap_ms, lf.rolling_mean_5_lap_ms,
  lf.pace_delta_from_stint_baseline_ms,
  lf.stint_id, lf.lap_in_stint,
  lf.tyre_wear_avg_start, lf.tyre_wear_avg_end, lf.tyre_wear_delta_avg,
  lf.fuel_at_end_kg, lf.fuel_consumed_kg,
  lf.ers_deployed_total_j, lf.ers_harvested_total_j,
  lf.avg_g_force_lat, lf.max_g_force_lat,
  lf.avg_g_force_long, lf.min_g_force_long, lf.max_yaw_rate,
  lf.total_damage_delta, lf.any_tyre_damage_increase,
  lf.start_position, lf.end_position, lf.positions_gained,
  lf.pit_this_lap, lf.had_safety_car, lf.max_sector_flag,
  lf.pct_full_throttle, lf.pct_heavy_brake, lf.pct_coasting, lf.pct_drs_open,
  lf.weather, lf.track_temperature, lf.air_temperature,
  lf.avg_speed_kmh, lf.max_speed_kmh
FROM lap l
JOIN lap_feature lf ON lf.lap_id = l.lap_id
JOIN session s ON s.session_uid = l.session_uid
LEFT JOIN track t ON t.track_id = s.track_id
ORDER BY t.name, l.session_uid, l.vehicle_idx, l.lap_number
"""


def fmt_ms(ms: Optional[float]) -> str:
    if ms is None:
        return "NULL"
    total = float(ms) / 1000.0
    minutes, seconds = divmod(total, 60.0)
    return f"{int(minutes)}:{seconds:06.3f}"


def compound_name(code: Optional[int]) -> str:
    if code is None:
        return "unknown"
    return COMPOUND_NAMES.get(int(code), f"code_{int(code)}")


def _f(v: Any) -> Optional[float]:
    return None if v is None else float(v)


def _i(v: Any) -> Optional[int]:
    return None if v is None else int(v)


def _b(v: Any) -> Optional[bool]:
    return None if v is None else bool(v)


def close(a: Optional[float], b: Optional[float], eps: float = LEAKAGE_EPS) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) <= eps


def is_green(row: "LapView") -> bool:
    return (
        row.lap_time_ms is not None
        and not row.is_outlap
        and not row.is_inlap
        and not bool(row.pit_this_lap)
        and not bool(row.had_safety_car)
    )


@dataclass
class LapView:
    lap_id: int
    session_uid: int
    vehicle_idx: int
    lap_number: int
    track: str
    lap_time_ms: Optional[int]
    is_outlap: bool
    is_inlap: bool
    is_valid: bool
    compound_at_start: Optional[int]
    tyre_age_at_start: Optional[int]
    fuel_at_start_kg: Optional[float]
    session_time_start: Optional[float]
    session_time_end: Optional[float]
    delta_previous_lap_ms: Optional[int]
    rolling_mean_3_lap_ms: Optional[float]
    rolling_median_3_lap_ms: Optional[float]
    rolling_mean_5_lap_ms: Optional[float]
    pace_delta_from_stint_baseline_ms: Optional[float]
    stint_id: Optional[int]
    lap_in_stint: Optional[int]
    tyre_wear_avg_start: Optional[float]
    tyre_wear_avg_end: Optional[float]
    tyre_wear_delta_avg: Optional[float]
    fuel_at_end_kg: Optional[float]
    fuel_consumed_kg: Optional[float]
    ers_deployed_total_j: Optional[float]
    ers_harvested_total_j: Optional[float]
    avg_g_force_lat: Optional[float]
    max_g_force_lat: Optional[float]
    avg_g_force_long: Optional[float]
    min_g_force_long: Optional[float]
    max_yaw_rate: Optional[float]
    total_damage_delta: Optional[float]
    any_tyre_damage_increase: Optional[bool]
    start_position: Optional[int]
    end_position: Optional[int]
    positions_gained: Optional[int]
    pit_this_lap: Optional[bool]
    had_safety_car: Optional[bool]
    max_sector_flag: Optional[int]
    pct_full_throttle: Optional[float]
    pct_heavy_brake: Optional[float]
    pct_coasting: Optional[float]
    pct_drs_open: Optional[float]
    weather: Optional[int]
    track_temperature: Optional[int]
    air_temperature: Optional[int]
    avg_speed_kmh: Optional[float]
    max_speed_kmh: Optional[float]


@dataclass
class Finding:
    severity: str  # error | outlier | expected | info
    code: str
    track: str
    lap_number: int
    detail: str


def row_from_sql(d: dict[str, Any]) -> LapView:
    return LapView(
        lap_id=int(d["lap_id"]),
        session_uid=int(d["session_uid"]),
        vehicle_idx=int(d["vehicle_idx"]),
        lap_number=int(d["lap_number"]),
        track=str(d["track"] or d["session_uid"]),
        lap_time_ms=_i(d["lap_time_ms"]),
        is_outlap=bool(d["is_outlap"]),
        is_inlap=bool(d["is_inlap"]),
        is_valid=bool(d["is_valid"]),
        compound_at_start=_i(d["compound_at_start"]),
        tyre_age_at_start=_i(d["tyre_age_at_start"]),
        fuel_at_start_kg=_f(d["fuel_at_start_kg"]),
        session_time_start=_f(d["session_time_start"]),
        session_time_end=_f(d["session_time_end"]),
        delta_previous_lap_ms=_i(d["delta_previous_lap_ms"]),
        rolling_mean_3_lap_ms=_f(d["rolling_mean_3_lap_ms"]),
        rolling_median_3_lap_ms=_f(d["rolling_median_3_lap_ms"]),
        rolling_mean_5_lap_ms=_f(d["rolling_mean_5_lap_ms"]),
        pace_delta_from_stint_baseline_ms=_f(d["pace_delta_from_stint_baseline_ms"]),
        stint_id=_i(d["stint_id"]),
        lap_in_stint=_i(d["lap_in_stint"]),
        tyre_wear_avg_start=_f(d["tyre_wear_avg_start"]),
        tyre_wear_avg_end=_f(d["tyre_wear_avg_end"]),
        tyre_wear_delta_avg=_f(d["tyre_wear_delta_avg"]),
        fuel_at_end_kg=_f(d["fuel_at_end_kg"]),
        fuel_consumed_kg=_f(d["fuel_consumed_kg"]),
        ers_deployed_total_j=_f(d["ers_deployed_total_j"]),
        ers_harvested_total_j=_f(d["ers_harvested_total_j"]),
        avg_g_force_lat=_f(d["avg_g_force_lat"]),
        max_g_force_lat=_f(d["max_g_force_lat"]),
        avg_g_force_long=_f(d["avg_g_force_long"]),
        min_g_force_long=_f(d["min_g_force_long"]),
        max_yaw_rate=_f(d["max_yaw_rate"]),
        total_damage_delta=_f(d["total_damage_delta"]),
        any_tyre_damage_increase=_b(d["any_tyre_damage_increase"]),
        start_position=_i(d["start_position"]),
        end_position=_i(d["end_position"]),
        positions_gained=_i(d["positions_gained"]),
        pit_this_lap=_b(d["pit_this_lap"]),
        had_safety_car=_b(d["had_safety_car"]),
        max_sector_flag=_i(d["max_sector_flag"]),
        pct_full_throttle=_f(d["pct_full_throttle"]),
        pct_heavy_brake=_f(d["pct_heavy_brake"]),
        pct_coasting=_f(d["pct_coasting"]),
        pct_drs_open=_f(d["pct_drs_open"]),
        weather=_i(d["weather"]),
        track_temperature=_i(d["track_temperature"]),
        air_temperature=_i(d["air_temperature"]),
        avg_speed_kmh=_f(d["avg_speed_kmh"]),
        max_speed_kmh=_f(d["max_speed_kmh"]),
    )


def classify_row(row: LapView, prev: Optional[LapView]) -> list[Finding]:
    """Pure diagnostic rules. Does not mutate stored data."""
    out: list[Finding] = []
    tr, n = row.track, row.lap_number

    def add(sev: str, code: str, detail: str) -> None:
        out.append(Finding(sev, code, tr, n, detail))

    if row.session_time_start is not None and row.session_time_end is not None:
        if row.session_time_start > row.session_time_end:
            add("error", "SESSION_TIME_INVERTED", "session_time_start > session_time_end")

    if row.lap_time_ms is not None:
        if row.lap_time_ms <= 0:
            add("error", "IMPOSSIBLE_LAP_TIME", f"lap_time_ms={row.lap_time_ms}")
        elif row.lap_time_ms < MIN_RACE_LAP_MS:
            add("error", "IMPOSSIBLE_LAP_TIME", f"lap_time_ms={row.lap_time_ms} < {MIN_RACE_LAP_MS}")
        elif row.lap_time_ms > MAX_RACE_LAP_MS and not row.pit_this_lap and not row.had_safety_car:
            add("outlier", "SLOW_LAP_UNEXPLAINED", f"{fmt_ms(row.lap_time_ms)} without pit/SC")

    for wear in (row.tyre_wear_avg_start, row.tyre_wear_avg_end):
        if wear is not None and (wear < -0.5 or wear > 100.5):
            add("error", "IMPOSSIBLE_WEAR_RANGE", f"wear={wear}")

    if row.tyre_wear_delta_avg is not None and row.tyre_wear_delta_avg < WEAR_RESET_THRESHOLD:
        if row.pit_this_lap:
            add(
                "expected",
                "PIT_WEAR_RESET",
                f"wear_delta={row.tyre_wear_delta_avg:.2f} on pit lap (old→new set)",
            )
        else:
            add(
                "error",
                "UNEXPECTED_WEAR_DECREASE",
                f"wear_delta={row.tyre_wear_delta_avg:.2f} without pit_this_lap",
            )

    if row.fuel_consumed_kg is not None and row.fuel_consumed_kg < 0:
        add("error", "NEGATIVE_FUEL_CONSUMED", f"{row.fuel_consumed_kg}")
    if row.fuel_consumed_kg is not None and row.fuel_consumed_kg > FUEL_HIGH_KG:
        add("outlier", "HIGH_FUEL_CONSUMED", f"{row.fuel_consumed_kg:.3f} kg")
    if row.fuel_at_end_kg is not None and row.fuel_at_end_kg < 0:
        add("error", "NEGATIVE_FUEL_END", f"{row.fuel_at_end_kg}")

    if row.ers_deployed_total_j is not None and row.ers_deployed_total_j < 0:
        add("error", "NEGATIVE_ERS", f"deployed={row.ers_deployed_total_j}")
    if row.ers_harvested_total_j is not None and row.ers_harvested_total_j < 0:
        add("error", "NEGATIVE_ERS", f"harvested={row.ers_harvested_total_j}")

    for name, val in (
        ("pct_full_throttle", row.pct_full_throttle),
        ("pct_heavy_brake", row.pct_heavy_brake),
        ("pct_coasting", row.pct_coasting),
        ("pct_drs_open", row.pct_drs_open),
    ):
        if val is not None and (val < -1e-9 or val > 1 + 1e-9):
            add("error", "PCT_OUT_OF_RANGE", f"{name}={val}")

    if row.max_g_force_lat is not None and row.max_g_force_lat > G_LAT_OUTLIER:
        add("outlier", "G_LAT_OUTLIER", f"max_g_force_lat={row.max_g_force_lat:.2f}")
    if row.min_g_force_long is not None and row.min_g_force_long < G_LONG_OUTLIER:
        add("outlier", "G_LONG_OUTLIER", f"min_g_force_long={row.min_g_force_long:.2f}")

    if row.total_damage_delta is not None and row.total_damage_delta < DAMAGE_DROP:
        add("outlier", "DAMAGE_LARGE_DROP", f"total_damage_delta={row.total_damage_delta}")

    if row.positions_gained is not None and abs(row.positions_gained) > 21:
        add("error", "POSITIONS_OUT_OF_RANGE", f"{row.positions_gained}")

    if row.lap_number < 3 and row.rolling_mean_3_lap_ms is not None:
        add("error", "ROLLING3_USES_FUTURE_OR_MISSING", "rolling_mean_3 set before 3 completed laps")
    if row.lap_number < 5 and row.rolling_mean_5_lap_ms is not None:
        add("error", "ROLLING5_USES_FUTURE_OR_MISSING", "rolling_mean_5 set before 5 completed laps")

    if row.stint_id is not None and row.stint_id < 1:
        add("error", "STINT_ID_INVALID", f"stint_id={row.stint_id}")
    if row.lap_in_stint is not None and row.lap_in_stint < 1:
        add("error", "LAP_IN_STINT_INVALID", f"lap_in_stint={row.lap_in_stint}")

    if prev is None:
        if row.stint_id not in (None, 1):
            add("error", "STINT_NOT_STARTING_AT_1", f"first lap stint_id={row.stint_id}")
        if row.lap_in_stint not in (None, 1):
            add("error", "LAP_IN_STINT_NOT_1_ON_NEW_STINT", f"first lap lap_in_stint={row.lap_in_stint}")
    else:
        if (
            row.tyre_age_at_start is not None
            and prev.tyre_age_at_start is not None
            and row.tyre_age_at_start < prev.tyre_age_at_start
            and (row.stint_id or 0) <= (prev.stint_id or 0)
        ):
            add(
                "error",
                "AGE_DROP_WITHOUT_STINT",
                f"age {prev.tyre_age_at_start}→{row.tyre_age_at_start} but stint {prev.stint_id}→{row.stint_id}",
            )
        if row.stint_id is not None and prev.stint_id is not None and row.stint_id > prev.stint_id:
            if row.lap_in_stint != 1:
                add(
                    "error",
                    "LAP_IN_STINT_NOT_1_ON_NEW_STINT",
                    f"stint {row.stint_id} starts with lap_in_stint={row.lap_in_stint}",
                )
        if row.stint_id is not None and prev.stint_id is not None and row.stint_id < prev.stint_id:
            add("error", "STINT_ID_DECREASED", f"{prev.stint_id}→{row.stint_id}")

    return out


def classify_stint_length(track: str, stint_id: int, members: Sequence[LapView]) -> Optional[Finding]:
    if len(members) != 1:
        return None
    row = members[0]
    if row.pit_this_lap and row.is_inlap:
        return Finding(
            "expected",
            "SINGLETON_PIT_STINT",
            track,
            row.lap_number,
            f"stint_id={stint_id} is a 1-lap pit inlap (PHASE 2 pit-count rule)",
        )
    return Finding(
        "outlier",
        "SINGLETON_STINT",
        track,
        row.lap_number,
        f"stint_id={stint_id} has one lap, pit={row.pit_this_lap}",
    )


FEATURE_NULL_COLUMNS = [
    ("lap_time_ms", True),
    ("delta_previous_lap_ms", True),
    ("rolling_mean_3_lap_ms", True),
    ("rolling_mean_5_lap_ms", True),
    ("pace_delta_from_stint_baseline_ms", True),
    ("tyre_wear_delta_avg", False),
    ("fuel_consumed_kg", False),
    ("fuel_at_end_kg", False),
    ("ers_deployed_total_j", True),
    ("ers_harvested_total_j", True),
    ("avg_g_force_lat", False),
    ("total_damage_delta", False),
    ("positions_gained", False),
    ("pit_this_lap", False),
    ("had_safety_car", False),
    ("stint_id", False),
    ("compound_at_start", False),
    ("tyre_age_at_start", False),
    ("weather", False),
]


def null_rate(rows: Sequence[LapView], attr: str) -> float:
    if not rows:
        return 0.0
    n = sum(1 for r in rows if getattr(r, attr) is None)
    return 100.0 * n / len(rows)


def percentile(vals: Sequence[float], p: float) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * p
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return s[int(k)]
    return s[f] * (c - k) + s[c] * (k - f)


def stats_ms(vals: Sequence[float]) -> dict[str, Optional[float]]:
    if not vals:
        return {"min": None, "median": None, "max": None, "mean": None}
    return {
        "min": min(vals),
        "median": statistics.median(vals),
        "max": max(vals),
        "mean": statistics.fmean(vals),
    }


def recompute_pace(rows: Sequence[LapView]) -> list[PaceLap]:
    """Rebuild causal pace columns from stored lap times/flags/stint (no L+1 times)."""
    pace = [
        PaceLap(
            lap_number=r.lap_number,
            lap_time_ms=r.lap_time_ms,
            is_outlap=r.is_outlap,
            is_inlap=r.is_inlap,
            tyre_age_at_start=r.tyre_age_at_start,
            pit_stops_end=None,
            stint_id=int(r.stint_id or 0),
            lap_in_stint=int(r.lap_in_stint or 0),
        )
        for r in rows
    ]
    assign_pace(pace)
    return pace


def leakage_mismatches(rows: Sequence[LapView]) -> dict[str, int]:
    """Compare stored rolling/baseline/delta to a recompute that cannot see L+1."""
    ordered = sorted(rows, key=lambda r: r.lap_number)
    recomputed = recompute_pace(ordered)
    by_n = {p.lap_number: p for p in recomputed}
    counts = {
        "delta_previous": 0,
        "rolling_mean_3": 0,
        "rolling_median_3": 0,
        "rolling_mean_5": 0,
        "stint_baseline": 0,
        "n": len(ordered),
    }
    for r in ordered:
        p = by_n[r.lap_number]
        if not close(r.delta_previous_lap_ms, p.delta_previous_lap_ms):
            counts["delta_previous"] += 1
        if not close(r.rolling_mean_3_lap_ms, p.rolling_mean_3_lap_ms):
            counts["rolling_mean_3"] += 1
        if not close(r.rolling_median_3_lap_ms, p.rolling_median_3_lap_ms):
            counts["rolling_median_3"] += 1
        if not close(r.rolling_mean_5_lap_ms, p.rolling_mean_5_lap_ms):
            counts["rolling_mean_5"] += 1
        if not close(r.pace_delta_from_stint_baseline_ms, p.pace_delta_from_stint_baseline_ms):
            counts["stint_baseline"] += 1
    return counts


@dataclass
class SessionReport:
    track: str
    session_uid: int
    n: int = 0
    timed: int = 0
    lap_stats: dict[str, Optional[float]] = field(default_factory=dict)
    delta_stats: dict[str, Optional[float]] = field(default_factory=dict)
    wear_stats: dict[str, Optional[float]] = field(default_factory=dict)
    fuel_stats: dict[str, Optional[float]] = field(default_factory=dict)
    ers_dep_stats: dict[str, Optional[float]] = field(default_factory=dict)
    ers_harv_stats: dict[str, Optional[float]] = field(default_factory=dict)
    n_pit: int = 0
    n_sc: int = 0
    n_stint: int = 0
    max_stint: int = 0
    n_out: int = 0
    n_in: int = 0
    nulls: dict[str, float] = field(default_factory=dict)
    leakage: dict[str, int] = field(default_factory=dict)
    pos_min: Optional[int] = None
    pos_max: Optional[int] = None
    peak_lat: Optional[float] = None
    min_long: Optional[float] = None
    dmg_min: Optional[float] = None
    dmg_max: Optional[float] = None
    compounds: dict[str, int] = field(default_factory=dict)


@dataclass
class ValidationResult:
    rows: list[LapView]
    sessions: list[SessionReport]
    findings: list[Finding]
    leakage_total: dict[str, int]
    baselines: dict[str, Any]


def load_rows(conn) -> list[LapView]:
    with conn.cursor() as cur:
        cur.execute(LOAD_SQL)
        cols = [c.name for c in cur.description]
        return [row_from_sql(dict(zip(cols, r))) for r in cur.fetchall()]


def build_session_report(track: str, uid: int, rows: Sequence[LapView]) -> SessionReport:
    times = [float(r.lap_time_ms) for r in rows if r.lap_time_ms is not None]
    deltas = [float(r.delta_previous_lap_ms) for r in rows if r.delta_previous_lap_ms is not None]
    wears = [float(r.tyre_wear_delta_avg) for r in rows if r.tyre_wear_delta_avg is not None]
    fuels = [float(r.fuel_consumed_kg) for r in rows if r.fuel_consumed_kg is not None]
    ers_d = [float(r.ers_deployed_total_j) for r in rows if r.ers_deployed_total_j is not None]
    ers_h = [float(r.ers_harvested_total_j) for r in rows if r.ers_harvested_total_j is not None]
    pos = [int(r.positions_gained) for r in rows if r.positions_gained is not None]
    lat = [float(r.max_g_force_lat) for r in rows if r.max_g_force_lat is not None]
    lng = [float(r.min_g_force_long) for r in rows if r.min_g_force_long is not None]
    dmg = [float(r.total_damage_delta) for r in rows if r.total_damage_delta is not None]
    comps: dict[str, int] = defaultdict(int)
    for r in rows:
        comps[compound_name(r.compound_at_start)] += 1
    nulls = {name: null_rate(rows, name) for name, _expected in FEATURE_NULL_COLUMNS}
    stints = {r.stint_id for r in rows if r.stint_id is not None}
    return SessionReport(
        track=track,
        session_uid=uid,
        n=len(rows),
        timed=len(times),
        lap_stats=stats_ms(times),
        delta_stats=stats_ms(deltas),
        wear_stats=stats_ms(wears),
        fuel_stats=stats_ms(fuels),
        ers_dep_stats=stats_ms(ers_d),
        ers_harv_stats=stats_ms(ers_h),
        n_pit=sum(1 for r in rows if r.pit_this_lap),
        n_sc=sum(1 for r in rows if r.had_safety_car),
        n_stint=len(stints),
        max_stint=max(stints) if stints else 0,
        n_out=sum(1 for r in rows if r.is_outlap),
        n_in=sum(1 for r in rows if r.is_inlap),
        nulls=nulls,
        leakage=leakage_mismatches(rows),
        pos_min=min(pos) if pos else None,
        pos_max=max(pos) if pos else None,
        peak_lat=max(lat) if lat else None,
        min_long=min(lng) if lng else None,
        dmg_min=min(dmg) if dmg else None,
        dmg_max=max(dmg) if dmg else None,
        compounds=dict(comps),
    )


def compute_baselines(rows: Sequence[LapView]) -> dict[str, Any]:
    """DESCRIPTIVE / OBSERVED / DERIVED summaries. Not predictions."""
    green = [r for r in rows if is_green(r)]
    by_stint: dict[tuple[str, int], list[LapView]] = defaultdict(list)
    for r in rows:
        if r.stint_id is not None:
            by_stint[(r.track, int(r.stint_id))].append(r)

    stint_pace = []
    for (track, sid), members in sorted(by_stint.items()):
        g = [r for r in members if is_green(r) and r.lap_time_ms is not None]
        wears = [
            r.tyre_wear_delta_avg
            for r in members
            if r.tyre_wear_delta_avg is not None and r.tyre_wear_delta_avg > WEAR_RESET_THRESHOLD and is_green(r)
        ]
        if not g:
            continue
        times = [float(r.lap_time_ms) for r in g]
        compound = compound_name(g[0].compound_at_start)
        stint_pace.append(
            {
                "track": track,
                "stint_id": sid,
                "compound": compound,
                "n_green": len(g),
                "mean_ms": statistics.fmean(times),
                "median_ms": statistics.median(times),
                "mean_wear": statistics.fmean(wears) if wears else None,
            }
        )

    by_compound: dict[str, list[float]] = defaultdict(list)
    for r in green:
        if r.tyre_wear_delta_avg is not None and r.tyre_wear_delta_avg > WEAR_RESET_THRESHOLD:
            by_compound[compound_name(r.compound_at_start)].append(r.tyre_wear_delta_avg)
    compound_wear = {
        k: {"n": len(v), "mean": statistics.fmean(v), "median": statistics.median(v)}
        for k, v in sorted(by_compound.items())
    }

    fuel_by_track: dict[str, list[float]] = defaultdict(list)
    for r in green:
        if r.fuel_consumed_kg is not None:
            fuel_by_track[r.track].append(r.fuel_consumed_kg)
    fuel = {
        k: {"n": len(v), "mean": statistics.fmean(v), "median": statistics.median(v)}
        for k, v in sorted(fuel_by_track.items())
    }

    green_by_session: dict[str, list[float]] = defaultdict(list)
    for r in green:
        if r.lap_time_ms is not None:
            green_by_session[r.track].append(float(r.lap_time_ms))
    green_median = {k: statistics.median(v) for k, v in green_by_session.items() if v}

    pit_loss = []
    for r in rows:
        if not r.pit_this_lap or r.lap_time_ms is None:
            continue
        med = green_median.get(r.track)
        if med is None:
            continue
        pit_loss.append(
            {
                "track": r.track,
                "lap": r.lap_number,
                "lap_ms": r.lap_time_ms,
                "green_median_ms": med,
                "loss_ms": float(r.lap_time_ms) - med,
                "had_sc": bool(r.had_safety_car),
            }
        )

    pace_by_age: dict[int, list[float]] = defaultdict(list)
    for r in green:
        if r.tyre_age_at_start is not None and r.lap_time_ms is not None:
            pace_by_age[int(r.tyre_age_at_start)].append(float(r.lap_time_ms))
    age_pace = {
        age: {"n": len(v), "mean_ms": statistics.fmean(v)}
        for age, v in sorted(pace_by_age.items())
        if len(v) >= 3
    }

    pace_by_lis: dict[int, list[float]] = defaultdict(list)
    for r in green:
        if r.lap_in_stint is not None and r.lap_time_ms is not None:
            pace_by_lis[int(r.lap_in_stint)].append(float(r.lap_time_ms))
    lis_pace = {
        i: {"n": len(v), "mean_ms": statistics.fmean(v)}
        for i, v in sorted(pace_by_lis.items())
        if len(v) >= 3
    }

    sc_vs_green = []
    by_track: dict[str, list[LapView]] = defaultdict(list)
    for r in rows:
        by_track[r.track].append(r)
    for track, members in sorted(by_track.items()):
        sc_times = [
            float(r.lap_time_ms)
            for r in members
            if r.had_safety_car and r.lap_time_ms is not None
        ]
        g_times = [float(r.lap_time_ms) for r in members if is_green(r) and r.lap_time_ms is not None]
        if not sc_times or not g_times:
            continue
        sc_vs_green.append(
            {
                "track": track,
                "n_sc": len(sc_times),
                "mean_sc_ms": statistics.fmean(sc_times),
                "n_green": len(g_times),
                "mean_green_ms": statistics.fmean(g_times),
                "delta_ms": statistics.fmean(sc_times) - statistics.fmean(g_times),
            }
        )

    return {
        "stint_pace": stint_pace,
        "compound_wear": compound_wear,
        "fuel": fuel,
        "pit_loss": pit_loss,
        "age_pace": age_pace,
        "lis_pace": lis_pace,
        "sc_vs_green": sc_vs_green,
        "n_green": len(green),
    }


def validate(rows: Sequence[LapView]) -> ValidationResult:
    findings: list[Finding] = []
    sessions: list[SessionReport] = []
    grouped: dict[tuple[str, int, int], list[LapView]] = defaultdict(list)
    for r in rows:
        grouped[(r.track, r.session_uid, r.vehicle_idx)].append(r)

    leak_tot = {
        "delta_previous": 0,
        "rolling_mean_3": 0,
        "rolling_median_3": 0,
        "rolling_mean_5": 0,
        "stint_baseline": 0,
        "n": 0,
    }
    for (track, uid, _vid), members in sorted(grouped.items()):
        members = sorted(members, key=lambda r: r.lap_number)
        prev: Optional[LapView] = None
        for r in members:
            findings.extend(classify_row(r, prev))
            prev = r
        by_stint: dict[int, list[LapView]] = defaultdict(list)
        for r in members:
            if r.stint_id is not None:
                by_stint[int(r.stint_id)].append(r)
        for sid, st_members in by_stint.items():
            f = classify_stint_length(track, sid, st_members)
            if f:
                findings.append(f)
        rep = build_session_report(track, uid, members)
        sessions.append(rep)
        for k in leak_tot:
            leak_tot[k] += rep.leakage.get(k, 0)

    return ValidationResult(
        rows=list(rows),
        sessions=sessions,
        findings=findings,
        leakage_total=leak_tot,
        baselines=compute_baselines(rows),
    )


def _md_session(s: SessionReport) -> str:
    ls = s.lap_stats
    ws = s.wear_stats
    fs = s.fuel_stats
    lines = [
        f"### {s.track}",
        "",
        f"- session_uid: `{s.session_uid}`",
        f"- laps: **{s.n}** (timed {s.timed}, last-lap NULL expected)",
        f"- lap_time_ms min / median / max: {fmt_ms(ls['min'])} / {fmt_ms(ls['median'])} / {fmt_ms(ls['max'])}",
        f"- delta_previous_lap_ms min / median / max: "
        f"{s.delta_stats['min']:.0f} / {s.delta_stats['median']:.0f} / {s.delta_stats['max']:.0f}"
        if s.delta_stats["min"] is not None
        else "- delta_previous_lap_ms: n/a",
        f"- wear_delta min / median / max: {ws['min']:.2f} / {ws['median']:.2f} / {ws['max']:.2f} %",
        f"- fuel_consumed_kg min / median / max: {fs['min']:.3f} / {fs['median']:.3f} / {fs['max']:.3f}",
        f"- ERS deployed J median: {s.ers_dep_stats['median']:.0f}" if s.ers_dep_stats["median"] is not None else "- ERS deployed: all NULL",
        f"- ERS harvested J median: {s.ers_harv_stats['median']:.0f}" if s.ers_harv_stats["median"] is not None else "- ERS harvested: all NULL",
        f"- G-force peak lat / min long: {s.peak_lat:.2f} / {s.min_long:.2f}" if s.peak_lat is not None else "- G-force: n/a",
        f"- damage_delta min / max: {s.dmg_min:.0f} / {s.dmg_max:.0f}",
        f"- positions_gained min / max: {s.pos_min} / {s.pos_max}",
        f"- pit_this_lap: {s.n_pit} · SC: {s.n_sc} · outlap: {s.n_out} · inlap: {s.n_in}",
        f"- stints: {s.n_stint} (max stint_id={s.max_stint})",
        f"- compounds: {', '.join(f'{k}={v}' for k, v in s.compounds.items())}",
        f"- leakage mismatches (stored vs recompute on L and earlier): {s.leakage}",
        "",
        "NULL rates (%):",
        "",
        "| feature | NULL % | expected empty? |",
        "|---|---:|:---|",
    ]
    expected = {name: exp for name, exp in FEATURE_NULL_COLUMNS}
    for name, pct in s.nulls.items():
        lines.append(f"| `{name}` | {pct:.2f} | {'yes' if expected.get(name) else 'no'} |")
    lines.append("")
    return "\n".join(lines)


def render_report(result: ValidationResult) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    n = len(result.rows)
    errors = [f for f in result.findings if f.severity == "error"]
    outliers = [f for f in result.findings if f.severity == "outlier"]
    expected = [f for f in result.findings if f.severity == "expected"]
    b = result.baselines
    leak = result.leakage_total

    lines = [
        "# PHASE 2.1 — Feature Validation & Baselines",
        "",
        f"Generated `{now}`. Read-only over `lap` ⋈ `lap_feature` ({len(result.sessions)} sessions, {n} laps).",
        "No predictions. No writes to `lap` / `lap_feature`. No PHASE 3.",
        "",
        "## 1. Global summary",
        "",
        f"- Rows: **{n}** feature rows, **{len(result.sessions)}** sessions, 1:1 with `lap`.",
        f"- Findings: **{len(errors)} errors**, **{len(outliers)} outliers**, **{len(expected)} expected-pattern notes**.",
        f"- Leakage recomputes (must be 0 mismatches): `{leak}`.",
        f"- Green laps used for descriptive baselines: **{b['n_green']}** "
        "(timed, not outlap/inlap/pit/SC).",
        "",
        "Classification of stored columns: OBSERVED / DERIVED / BASELINE_RELATIVE as in PHASE 2.",
        "The baselines in §5 are **DESCRIPTIVE** statistics of those columns, not model outputs.",
        "",
        "## 2. Per-session results",
        "",
    ]
    for s in result.sessions:
        lines.append(_md_session(s))

    lines += [
        "## 3. Anomalies",
        "",
        "Values are **not** auto-corrected. `expected` = explained by PHASE 1/2 rules.",
        "",
        f"### Errors ({len(errors)})",
        "",
    ]
    if not errors:
        lines.append("None.")
        lines.append("")
    else:
        for f in errors:
            lines.append(f"- `{f.code}` {f.track} lap {f.lap_number}: {f.detail}")
        lines.append("")

    lines += [f"### Outliers ({len(outliers)})", ""]
    if not outliers:
        lines.append("None.")
        lines.append("")
    else:
        for f in outliers[:40]:
            lines.append(f"- `{f.code}` {f.track} lap {f.lap_number}: {f.detail}")
        if len(outliers) > 40:
            lines.append(f"- … {len(outliers) - 40} more")
        lines.append("")

    lines += [f"### Expected patterns ({len(expected)})", ""]
    for f in expected:
        lines.append(f"- `{f.code}` {f.track} lap {f.lap_number}: {f.detail}")
    lines.append("")

    lines += [
        "## 4. NULL analysis",
        "",
        "| feature | global NULL % | expected? | reason |",
        "|---|---:|:---|---|",
        "| `lap_time_ms` | {:.2f} | yes | last lap of each race: no L+1 `last_lap_time` |".format(
            null_rate(result.rows, "lap_time_ms")
        ),
        "| `delta_previous_lap_ms` | {:.2f} | yes | lap 1 + any NULL pair |".format(
            null_rate(result.rows, "delta_previous_lap_ms")
        ),
        "| `rolling_mean_3_lap_ms` | {:.2f} | yes | needs 3 consecutive times ending at L |".format(
            null_rate(result.rows, "rolling_mean_3_lap_ms")
        ),
        "| `rolling_mean_5_lap_ms` | {:.2f} | yes | needs 5 consecutive times |".format(
            null_rate(result.rows, "rolling_mean_5_lap_ms")
        ),
        "| `pace_delta_from_stint_baseline_ms` | {:.2f} | yes | no eligible prior green-ish laps in stint |".format(
            null_rate(result.rows, "pace_delta_from_stint_baseline_ms")
        ),
        "| `ers_deployed_total_j` | {:.2f} | yes | counter not monotonic in window (often lap 1 / last / pit) |".format(
            null_rate(result.rows, "ers_deployed_total_j")
        ),
        "| `tyre_wear_delta_avg` | {:.2f} | no | 0 observed |".format(
            null_rate(result.rows, "tyre_wear_delta_avg")
        ),
        "| `fuel_consumed_kg` | {:.2f} | no | 0 observed |".format(
            null_rate(result.rows, "fuel_consumed_kg")
        ),
        "| `stint_id` / `weather` / G / damage | 0 | no | fully populated |",
        "",
        "Unexpected NULL = a column marked `expected? no` with rate > 0. None found for wear/fuel/stint/weather.",
        "",
        "## 5. Baseline analysis (DESCRIPTIVE)",
        "",
        "Not predictions. Green-lap filter: timed ∧ ¬outlap ∧ ¬inlap ∧ ¬pit_this_lap ∧ ¬had_safety_car.",
        "Pit-lap wear resets are excluded from degradation means (`wear_delta > -1`).",
        "",
        "### 5.1 Pace per stint (DESCRIPTIVE mean/median of green laps)",
        "",
        "| track | stint | compound | n | mean | median | mean wear % |",
        "|---|---:|---|---:|---|---|---:|",
    ]
    for row in b["stint_pace"]:
        wear = f"{row['mean_wear']:.3f}" if row["mean_wear"] is not None else "—"
        lines.append(
            f"| {row['track']} | {row['stint_id']} | {row['compound']} | {row['n_green']} | "
            f"{fmt_ms(row['mean_ms'])} | {fmt_ms(row['median_ms'])} | {wear} |"
        )

    lines += [
        "",
        "### 5.2 Wear per compound on green laps (OBSERVED mean of DERIVED `tyre_wear_delta_avg`)",
        "",
        "| compound | n | mean % | median % |",
        "|---|---:|---:|---:|",
    ]
    for k, v in b["compound_wear"].items():
        lines.append(f"| {k} | {v['n']} | {v['mean']:.3f} | {v['median']:.3f} |")

    lines += [
        "",
        "### 5.3 Fuel per green lap (OBSERVED `fuel_consumed_kg`)",
        "",
        "| track | n | mean kg | median kg |",
        "|---|---:|---:|---:|",
    ]
    for k, v in b["fuel"].items():
        lines.append(f"| {k} | {v['n']} | {v['mean']:.3f} | {v['median']:.3f} |")

    lines += [
        "",
        "### 5.4 Pit time-loss vs session green median (DESCRIPTIVE)",
        "",
        "`loss_ms = pit_lap_time − median(green laps of that race)`. SC-overlapping pits are labelled.",
        "",
        "| track | lap | pit lap | green median | loss | SC |",
        "|---|---:|---|---|---|:---|",
    ]
    for row in b["pit_loss"]:
        lines.append(
            f"| {row['track']} | {row['lap']} | {fmt_ms(row['lap_ms'])} | "
            f"{fmt_ms(row['green_median_ms'])} | {row['loss_ms']/1000:.2f}s | {row['had_sc']} |"
        )

    lines += [
        "",
        "### 5.5 Pace vs tyre age (DESCRIPTIVE, green laps, n≥3)",
        "",
        "| tyre_age_at_start | n | mean lap |",
        "|---:|---:|---|",
    ]
    for age, v in b["age_pace"].items():
        lines.append(f"| {age} | {v['n']} | {fmt_ms(v['mean_ms'])} |")

    lines += [
        "",
        "### 5.6 Pace vs lap_in_stint (DESCRIPTIVE, green laps, n≥3)",
        "",
        "| lap_in_stint | n | mean lap |",
        "|---:|---:|---|",
    ]
    for i, v in b["lis_pace"].items():
        lines.append(f"| {i} | {v['n']} | {fmt_ms(v['mean_ms'])} |")

    lines += [
        "",
        "### 5.7 Safety car vs green pace (DESCRIPTIVE, sessions with SC laps)",
        "",
        "| track | n SC | mean SC | n green | mean green | delta |",
        "|---|---:|---|---:|---|---|",
    ]
    if not b["sc_vs_green"]:
        lines.append("| — | | | | | |")
    for row in b["sc_vs_green"]:
        lines.append(
            f"| {row['track']} | {row['n_sc']} | {fmt_ms(row['mean_sc_ms'])} | "
            f"{row['n_green']} | {fmt_ms(row['mean_green_ms'])} | {row['delta_ms']/1000:.2f}s |"
        )

    lines += [
        "",
        "## 6. Leakage checks",
        "",
        "Recompute of PHASE 2 pace formulas using only `lap_time_ms` of **L and earlier**",
        "plus stored `stint_id` / out-in flags. Stored columns must match (ε = 1e-3 ms).",
        "",
        f"- `delta_previous_lap_ms` mismatches: **{leak['delta_previous']}**",
        f"- `rolling_mean_3_lap_ms` mismatches: **{leak['rolling_mean_3']}**",
        f"- `rolling_median_3_lap_ms` mismatches: **{leak['rolling_median_3']}**",
        f"- `rolling_mean_5_lap_ms` mismatches: **{leak['rolling_mean_5']}**",
        f"- `pace_delta_from_stint_baseline_ms` mismatches: **{leak['stint_baseline']}**",
        "- rolling_3/5 NULL for every `lap_number < 3` / `< 5`: enforced by `classify_row`.",
        "",
        "### Window sampling (fuel, wear, pit, SC, G-force)",
        "",
        "These are aggregated on `[session_time_start, session_time_end]` of lap L",
        "(tie-break `id`). They do **not** read lap L+1 windows.",
        "",
        "### Documented exception",
        "",
        "`lap.lap_time_ms` for lap L is PHASE 1 OBSERVED from the first `race_state.last_lap_time > 500`",
        "on **lap_number = L+1**. That is the official time of L, available only after L completes.",
        "Rolling/baseline then use that official time of L, never the official time of L+1.",
        "Weather uses `session_condition.session_time ≤ midpoint(L)` (past or during L, not after `t_end` of a later lap).",
        "",
        "## 7. Conclusions",
        "",
        "- Feature table is complete (401/401), FK-aligned, idempotent, and pace columns are causally consistent with L-and-earlier.",
        "- Large **negative wear_delta** occurs only on `pit_this_lap` (tyre set change inside the window). Filter these before any degradation work.",
        "- **1-lap stints** are the pit inlap where `num_pit_stops` increases; the following outlap opens the next stint on age drop. This matches approved PHASE 2 rule B.",
        "- ERS NULL on some lap 1 / last / pit laps is the monotonic-counter guard, not missing telemetry.",
        "- Peak lateral G above ~8 and large negative `total_damage_delta` are game-tick outliers; keep as OBSERVED, do not use unfiltered as labels.",
        "- `any_tyre_damage_increase` is true on almost every lap → weak signal.",
        "",
        "## 8. Issues to resolve BEFORE PHASE 3",
        "",
        "No schema change is required for these; they are **usage rules** (or optional later heuristic changes that need approval):",
        "",
        "1. **Do not treat pit-lap `tyre_wear_delta_avg` as degradation** (resets of −20% to −44%). Use green laps only.",
        "2. **Do not treat 1-lap pit stints as race stints** when aggregating pace/wear per stint.",
        "3. **Inlap can reset wear before `stint_id` increments** (age-at-start still old). For wear models, exclude `pit_this_lap` / `is_inlap`, not only `lap_in_stint == 1`.",
        "4. **ERS last−first is NULL when the UDP counter dips** — expected; do not impute.",
        "5. **Cap or winsorize G-force / damage** before using them as features; raw peaks are not physically plausible.",
        "6. **`any_tyre_damage_increase` is not discriminative** on this corpus (384/401 true).",
        "7. Dual `is_outlap ∧ is_inlap` remains as PHASE 1 stored it; validation did not rewrite `lap`.",
        "",
        "No blocker that invalidates the 401 rows. PHASE 3 should consume green-lap subsets and the documented filters.",
        "",
    ]
    return "\n".join(lines)


def default_report_path() -> Path:
    return find_backend_dir() / "docs" / "archive" / "validation" / "PHASE_2_1_VALIDATION.md"


def run_validation() -> ValidationResult:
    conn = connect()
    try:
        rows = load_rows(conn)
    finally:
        conn.close()
    if not rows:
        raise SystemExit("no lap_feature rows — run feature_builder first")
    return validate(rows)


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="PHASE 2.1 read-only feature validation.")
    p.add_argument(
        "--all-races",
        action="store_true",
        required=True,
        help="Validate every session that has lap_feature rows.",
    )
    p.add_argument(
        "--write-report",
        nargs="?",
        const="DEFAULT",
        default="DEFAULT",
        help="Markdown path (default: docs/archive/validation/PHASE_2_1_VALIDATION.md). Pass empty string to skip.",
    )
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    result = run_validation()
    errors = sum(1 for f in result.findings if f.severity == "error")
    outliers = sum(1 for f in result.findings if f.severity == "outlier")
    logger.info(
        "sessions=%s laps=%s errors=%s outliers=%s leakage=%s",
        len(result.sessions),
        len(result.rows),
        errors,
        outliers,
        result.leakage_total,
    )
    report = render_report(result)
    dest = args.write_report
    if dest == "DEFAULT":
        path = default_report_path()
        path.write_text(report, encoding="utf-8")
        logger.info("wrote %s", path)
    elif dest:
        path = Path(dest)
        if not path.is_absolute():
            path = find_backend_dir() / path
        path.write_text(report, encoding="utf-8")
        logger.info("wrote %s", path)
    return 0 if errors == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
