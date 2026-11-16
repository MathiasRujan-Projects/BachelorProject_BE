"""
Lap feature engine (PHASE 2).

Writes one ``lap_feature`` row per existing ``lap`` row. Does not write raw
telemetry, does not modify ``lap``, and does not produce predictions.

CLI (from the Backend directory)::

    python -m telemetry.feature_builder --session-uid 6150552979700733157
    python -m telemetry.feature_builder --all-races

Idempotency: ``INSERT … ON CONFLICT (lap_id) DO UPDATE``.

Alignment: ``(session_uid, vehicle_idx, session_time)`` plus ``id`` tie-break.
``frame_id`` is never used.

Classifications
---------------
OBSERVED
    Copied or sampled from a hypertable / ``lap`` without extra assumptions:
    wear start/end, fuel end, positions, deltas, pit flag, weather, SC, flags,
    driver-input and motion aggregates, damage start/end.

DERIVED
    Deterministic functions of observed values: wear/fuel/position deltas,
    ERS last−first, yaw rate with wrap, stint_id, lap_in_stint, previous-lap
    delta, rolling 3/5.

BASELINE_RELATIVE
    ``pace_delta_from_stint_baseline_ms``.

PREDICTED is not produced.

Stint
-----
New stint (stint_id starts at 1, lap_in_stint starts at 1) iff:

    lap_number = 1
    OR compound_at_start changes
    OR tyre_age_at_start < previous tyre_age_at_start

Pit-stop counter increments without compound or age change do **not** open a stint.
``is_outlap`` is not used to open a stint. Dual in+out flags are left as in
``lap``.

Pace
----
Rolling windows are {L−k+1 … L} and require every slot to have a non-NULL
``lap_time_ms``. L+1 is never read.

Stint baseline for L: mean of ``lap_time_ms`` on **previous** laps of the same
``stint_id``, excluding NULL times, outlaps, and inlaps. L is excluded.

ERS
---
``ers_deployed_this_lap`` / harvest fields are per-lap running totals.
Value = last − first if the series is non-decreasing (ε = 1e-3 J), else NULL.
Samples are never summed.

Yaw
---
``max_yaw_rate`` = max |atan2(sin(Δyaw), cos(Δyaw)) / dt| over consecutive
motion samples with dt > 0. Duplicate ``session_time`` uses ``id`` order.
"""
from __future__ import annotations

import argparse
import logging
import math
import sys
from dataclasses import dataclass, field
from statistics import median
from typing import Any, Optional, Sequence, TypeVar

from telemetry.lap_builder import connect

logger = logging.getLogger("telemetry.feature_builder")

FEATURE_VERSION = "v1"
_COUNTER_EPS = 1e-3

T = TypeVar("T")


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested)
# ---------------------------------------------------------------------------


def pick_first(rows: Sequence[tuple[float, int, T]]) -> Optional[T]:
    """Value of the earliest ``(session_time, id)`` triple. Empty → None."""
    if not rows:
        return None
    return min(rows, key=lambda r: (r[0], r[1]))[2]


def pick_last(rows: Sequence[tuple[float, int, T]]) -> Optional[T]:
    """Value of the latest ``(session_time, id)`` triple. Empty → None."""
    if not rows:
        return None
    return max(rows, key=lambda r: (r[0], r[1]))[2]


def wrapped_yaw_delta(yaw: float, prev_yaw: float) -> float:
    """Shortest signed angle from ``prev_yaw`` to ``yaw`` in radians."""
    return math.atan2(math.sin(yaw - prev_yaw), math.cos(yaw - prev_yaw))


def yaw_rate(
    yaw: float, prev_yaw: float, session_time: float, prev_time: float
) -> Optional[float]:
    dt = session_time - prev_time
    if dt <= 0:
        return None
    return wrapped_yaw_delta(yaw, prev_yaw) / dt


def max_abs_yaw_rate(samples: Sequence[tuple[float, int, float]]) -> Optional[float]:
    """``samples`` are ``(session_time, id, yaw)``. Peak |rate| with wrap; dt>0."""
    ordered = sorted(samples, key=lambda r: (r[0], r[1]))
    peak: Optional[float] = None
    for i in range(1, len(ordered)):
        rate = yaw_rate(ordered[i][2], ordered[i - 1][2], ordered[i][0], ordered[i - 1][0])
        if rate is None:
            continue
        mag = abs(rate)
        if peak is None or mag > peak:
            peak = mag
    return peak


def counter_delta(
    first: Optional[float], last: Optional[float], decreased: bool
) -> Optional[float]:
    """Last − first for a running total. NULL if missing, decreasing, or last<first."""
    if decreased or first is None or last is None:
        return None
    if last + _COUNTER_EPS < first:
        return None
    return float(last - first)


def fuel_consumed_kg(
    fuel_start: Optional[float], fuel_end: Optional[float]
) -> Optional[float]:
    if fuel_start is None or fuel_end is None:
        return None
    if fuel_end > fuel_start:
        return None
    return float(fuel_start - fuel_end)


def wear_delta(
    start: Optional[float], end: Optional[float]
) -> Optional[float]:
    if start is None or end is None:
        return None
    return float(end - start)


def is_new_stint(
    *,
    lap_number: int,
    tyre_age: Optional[int],
    prev_tyre_age: Optional[int],
    pit_stops: Optional[int],
    prev_pit_stops: Optional[int],
    compound: Optional[int] = None,
    prev_compound: Optional[int] = None,
    has_previous: bool,
) -> bool:
    """Primary stint rule. ``is_outlap`` is intentionally not an input.

    Pit-stop counters alone do not open a stint (phantom counter ticks). A new
  stint opens on lap 1, compound change, or tyre-age reset after a stop.
    """
    del pit_stops, prev_pit_stops  # counters are not stint boundaries
    if not has_previous or lap_number == 1:
        return True
    if compound is not None and prev_compound is not None and int(compound) != int(prev_compound):
        return True
    if (
        tyre_age is not None
        and prev_tyre_age is not None
        and tyre_age < prev_tyre_age
    ):
        return True
    return False


def rolling_mean(times: Sequence[Optional[int]], end_idx: int, window: int) -> Optional[float]:
    start = end_idx - window + 1
    if start < 0:
        return None
    chunk = times[start : end_idx + 1]
    if len(chunk) != window or any(v is None for v in chunk):
        return None
    return float(sum(chunk)) / window


def rolling_median(times: Sequence[Optional[int]], end_idx: int, window: int) -> Optional[float]:
    start = end_idx - window + 1
    if start < 0:
        return None
    chunk = times[start : end_idx + 1]
    if len(chunk) != window or any(v is None for v in chunk):
        return None
    return float(median(chunk))


def previous_lap_delta(
    times: Sequence[Optional[int]], idx: int
) -> Optional[int]:
    if idx <= 0:
        return None
    cur = times[idx]
    prev = times[idx - 1]
    if cur is None or prev is None:
        return None
    return int(cur) - int(prev)


@dataclass
class PaceLap:
    lap_number: int
    lap_time_ms: Optional[int]
    is_outlap: bool
    is_inlap: bool
    tyre_age_at_start: Optional[int]
    pit_stops_end: Optional[int]
    compound_at_start: Optional[int] = None
    stint_id: int = 0
    lap_in_stint: int = 0
    delta_previous_lap_ms: Optional[int] = None
    rolling_mean_3_lap_ms: Optional[float] = None
    rolling_median_3_lap_ms: Optional[float] = None
    rolling_mean_5_lap_ms: Optional[float] = None
    pace_delta_from_stint_baseline_ms: Optional[float] = None


def assign_stints(laps: Sequence[PaceLap]) -> None:
    """Fill ``stint_id`` / ``lap_in_stint`` in lap-number order (in-place)."""
    ordered = sorted(laps, key=lambda r: r.lap_number)
    prev: Optional[PaceLap] = None
    stint_id = 0
    lap_in = 0
    for lap in ordered:
        new = is_new_stint(
            lap_number=lap.lap_number,
            tyre_age=lap.tyre_age_at_start,
            prev_tyre_age=None if prev is None else prev.tyre_age_at_start,
            pit_stops=lap.pit_stops_end,
            prev_pit_stops=None if prev is None else prev.pit_stops_end,
            compound=lap.compound_at_start,
            prev_compound=None if prev is None else prev.compound_at_start,
            has_previous=prev is not None,
        )
        if new:
            stint_id += 1
            lap_in = 1
        else:
            lap_in += 1
        lap.stint_id = stint_id
        lap.lap_in_stint = lap_in
        prev = lap


def assign_pace(laps: Sequence[PaceLap]) -> None:
    """Fill pace columns. Requires ``stint_id`` already set. No L+1 reads."""
    ordered = sorted(laps, key=lambda r: r.lap_number)
    times: list[Optional[int]] = [r.lap_time_ms for r in ordered]
    for i, lap in enumerate(ordered):
        lap.delta_previous_lap_ms = previous_lap_delta(times, i)
        lap.rolling_mean_3_lap_ms = rolling_mean(times, i, 3)
        lap.rolling_median_3_lap_ms = rolling_median(times, i, 3)
        lap.rolling_mean_5_lap_ms = rolling_mean(times, i, 5)
        baseline_vals: list[int] = []
        for prev in ordered[:i]:
            if prev.stint_id != lap.stint_id:
                continue
            if prev.lap_time_ms is None or prev.is_outlap or prev.is_inlap:
                continue
            baseline_vals.append(int(prev.lap_time_ms))
        if lap.lap_time_ms is None or not baseline_vals:
            lap.pace_delta_from_stint_baseline_ms = None
        else:
            baseline = sum(baseline_vals) / len(baseline_vals)
            lap.pace_delta_from_stint_baseline_ms = float(lap.lap_time_ms) - baseline


def damage_delta(
    start: Optional[Sequence[Optional[float]]],
    end: Optional[Sequence[Optional[float]]],
) -> tuple[Optional[float], Optional[bool]]:
    """Return (sum of component deltas, any tyre-damage increase).

    ``start``/``end`` are 11 fields: FL, FR, RL, RR, FW, RW, floor, diffuser,
    sidepod, engine, gearbox. First four are tyres.
    """
    if start is None or end is None:
        return None, None
    if len(start) != 11 or len(end) != 11:
        return None, None
    total = 0.0
    for s, e in zip(start, end):
        if s is None or e is None:
            return None, None
        total += float(e) - float(s)
    tyre_up = False
    for s, e in zip(start[:4], end[:4]):
        if float(e) > float(s):
            tyre_up = True
            break
    return total, tyre_up


# ---------------------------------------------------------------------------
# SQL — one parameter: session_uid. Tie-break is always session_time, id.
# ---------------------------------------------------------------------------

FEATURES_SQL = """
SELECT
  l.lap_id,
  l.session_uid,
  l.vehicle_idx,
  l.lap_number,
  l.lap_time_ms,
  l.is_outlap,
  l.is_inlap,
  l.tyre_age_at_start,
  l.session_time_start,
  l.session_time_end,
  di.avg_speed_kmh,
  di.max_speed_kmh,
  di.pct_full_throttle,
  di.pct_heavy_brake,
  di.pct_coasting,
  di.pct_drs_open,
  di.avg_gear,
  di.avg_engine_rpm,
  di.steering_smoothness_rms,
  wear_s.wear_avg AS tyre_wear_avg_start,
  wear_e.wear_avg AS tyre_wear_avg_end,
  wear_s.tyre_wear_fl AS wear_fl_s,
  wear_s.tyre_wear_fr AS wear_fr_s,
  wear_s.tyre_wear_rl AS wear_rl_s,
  wear_s.tyre_wear_rr AS wear_rr_s,
  wear_e.tyre_wear_fl AS wear_fl_e,
  wear_e.tyre_wear_fr AS wear_fr_e,
  wear_e.tyre_wear_rl AS wear_rl_e,
  wear_e.tyre_wear_rr AS wear_rr_e,
  tw.avg_tyre_temp_surface,
  tw.avg_tyre_pressure,
  st.fuel_start,
  st.fuel_end,
  st.dep_first,
  st.dep_last,
  st.dep_decreased,
  st.k_first,
  st.k_last,
  st.k_decreased,
  st.h_first,
  st.h_last,
  st.h_decreased,
  st.avg_ers_deploy_mode,
  st.avg_fuel_mix,
  pos_s.position AS start_position,
  pos_e.position AS end_position,
  rs.avg_delta_to_leader_ms,
  rs.avg_delta_to_front_ms,
  rs.pit_this_lap,
  rs.pit_stops_end,
  mot.avg_g_force_lat,
  mot.max_g_force_lat,
  mot.avg_g_force_long,
  mot.min_g_force_long,
  mot.max_yaw_rate,
  dmg_s.tyre_damage_fl AS dmg_fl_s,
  dmg_s.tyre_damage_fr AS dmg_fr_s,
  dmg_s.tyre_damage_rl AS dmg_rl_s,
  dmg_s.tyre_damage_rr AS dmg_rr_s,
  dmg_s.front_wing_damage AS dmg_fw_s,
  dmg_s.rear_wing_damage AS dmg_rw_s,
  dmg_s.floor_damage AS dmg_floor_s,
  dmg_s.diffuser_damage AS dmg_diff_s,
  dmg_s.sidepod_damage AS dmg_side_s,
  dmg_s.engine_damage AS dmg_eng_s,
  dmg_s.gearbox_damage AS dmg_gb_s,
  dmg_e.tyre_damage_fl AS dmg_fl_e,
  dmg_e.tyre_damage_fr AS dmg_fr_e,
  dmg_e.tyre_damage_rl AS dmg_rl_e,
  dmg_e.tyre_damage_rr AS dmg_rr_e,
  dmg_e.front_wing_damage AS dmg_fw_e,
  dmg_e.rear_wing_damage AS dmg_rw_e,
  dmg_e.floor_damage AS dmg_floor_e,
  dmg_e.diffuser_damage AS dmg_diff_e,
  dmg_e.sidepod_damage AS dmg_side_e,
  dmg_e.engine_damage AS dmg_eng_e,
  dmg_e.gearbox_damage AS dmg_gb_e,
  wx.weather,
  wx.track_temperature,
  wx.air_temperature,
  scw.had_safety_car,
  scw.max_sector_flag
FROM lap l
LEFT JOIN LATERAL (
  SELECT
    AVG(x.speed)::double precision AS avg_speed_kmh,
    MAX(x.speed)::double precision AS max_speed_kmh,
    AVG((x.throttle >= 0.99)::int)::double precision AS pct_full_throttle,
    AVG((x.brake >= 0.80)::int)::double precision AS pct_heavy_brake,
    AVG((x.throttle < 0.01 AND x.brake < 0.01)::int)::double precision AS pct_coasting,
    AVG((x.drs = 1)::int)::double precision AS pct_drs_open,
    AVG(x.gear)::double precision AS avg_gear,
    AVG(x.engine_rpm)::double precision AS avg_engine_rpm,
    SQRT(AVG(
      CASE
        WHEN x.prev_t IS NOT NULL AND x.session_time > x.prev_t
        THEN POWER((x.steer - x.prev_steer) / (x.session_time - x.prev_t), 2)
      END
    )) AS steering_smoothness_rms
  FROM (
    SELECT
      d.speed, d.throttle, d.brake, d.steer, d.gear, d.engine_rpm, d.drs,
      d.session_time,
      LAG(d.steer) OVER (ORDER BY d.session_time ASC, d.id ASC) AS prev_steer,
      LAG(d.session_time) OVER (ORDER BY d.session_time ASC, d.id ASC) AS prev_t
    FROM driver_input d
    WHERE d.session_uid = l.session_uid
      AND d.vehicle_idx = l.vehicle_idx
      AND d.session_time >= l.session_time_start
      AND d.session_time <= l.session_time_end
  ) x
) di ON TRUE
LEFT JOIN LATERAL (
  SELECT
    (ts.tyre_wear_fl + ts.tyre_wear_fr + ts.tyre_wear_rl + ts.tyre_wear_rr) / 4.0 AS wear_avg,
    ts.tyre_wear_fl, ts.tyre_wear_fr, ts.tyre_wear_rl, ts.tyre_wear_rr
  FROM tyre_state ts
  WHERE ts.session_uid = l.session_uid
    AND ts.vehicle_idx = l.vehicle_idx
    AND ts.session_time >= l.session_time_start
    AND ts.session_time <= l.session_time_end
    AND ts.tyre_wear_fl IS NOT NULL AND ts.tyre_wear_fr IS NOT NULL
    AND ts.tyre_wear_rl IS NOT NULL AND ts.tyre_wear_rr IS NOT NULL
  ORDER BY ts.session_time ASC, ts.id ASC
  LIMIT 1
) wear_s ON TRUE
LEFT JOIN LATERAL (
  SELECT
    (ts.tyre_wear_fl + ts.tyre_wear_fr + ts.tyre_wear_rl + ts.tyre_wear_rr) / 4.0 AS wear_avg,
    ts.tyre_wear_fl, ts.tyre_wear_fr, ts.tyre_wear_rl, ts.tyre_wear_rr
  FROM tyre_state ts
  WHERE ts.session_uid = l.session_uid
    AND ts.vehicle_idx = l.vehicle_idx
    AND ts.session_time >= l.session_time_start
    AND ts.session_time <= l.session_time_end
    AND ts.tyre_wear_fl IS NOT NULL AND ts.tyre_wear_fr IS NOT NULL
    AND ts.tyre_wear_rl IS NOT NULL AND ts.tyre_wear_rr IS NOT NULL
  ORDER BY ts.session_time DESC, ts.id DESC
  LIMIT 1
) wear_e ON TRUE
LEFT JOIN LATERAL (
  SELECT
    AVG((ts.tyre_temp_surface_fl + ts.tyre_temp_surface_fr
       + ts.tyre_temp_surface_rl + ts.tyre_temp_surface_rr) / 4.0)
      FILTER (
        WHERE ts.tyre_temp_surface_fl IS NOT NULL
          AND ts.tyre_temp_surface_fr IS NOT NULL
          AND ts.tyre_temp_surface_rl IS NOT NULL
          AND ts.tyre_temp_surface_rr IS NOT NULL
      ) AS avg_tyre_temp_surface,
    AVG((ts.tyre_pressure_fl + ts.tyre_pressure_fr
       + ts.tyre_pressure_rl + ts.tyre_pressure_rr) / 4.0)
      FILTER (
        WHERE ts.tyre_pressure_fl IS NOT NULL
          AND ts.tyre_pressure_fr IS NOT NULL
          AND ts.tyre_pressure_rl IS NOT NULL
          AND ts.tyre_pressure_rr IS NOT NULL
      ) AS avg_tyre_pressure
  FROM tyre_state ts
  WHERE ts.session_uid = l.session_uid
    AND ts.vehicle_idx = l.vehicle_idx
    AND ts.session_time >= l.session_time_start
    AND ts.session_time <= l.session_time_end
) tw ON TRUE
LEFT JOIN LATERAL (
  SELECT
    (ARRAY_AGG(x.fuel ORDER BY x.session_time ASC, x.id ASC))[1] AS fuel_start,
    (ARRAY_AGG(x.fuel ORDER BY x.session_time DESC, x.id DESC))[1] AS fuel_end,
    (ARRAY_AGG(x.dep ORDER BY x.session_time ASC, x.id ASC))[1] AS dep_first,
    (ARRAY_AGG(x.dep ORDER BY x.session_time DESC, x.id DESC))[1] AS dep_last,
    (ARRAY_AGG(x.k ORDER BY x.session_time ASC, x.id ASC))[1] AS k_first,
    (ARRAY_AGG(x.k ORDER BY x.session_time DESC, x.id DESC))[1] AS k_last,
    (ARRAY_AGG(x.h ORDER BY x.session_time ASC, x.id ASC))[1] AS h_first,
    (ARRAY_AGG(x.h ORDER BY x.session_time DESC, x.id DESC))[1] AS h_last,
    BOOL_OR(x.prev_dep IS NOT NULL AND x.dep + 0.001 < x.prev_dep) AS dep_decreased,
    BOOL_OR(x.prev_k IS NOT NULL AND x.k + 0.001 < x.prev_k) AS k_decreased,
    BOOL_OR(x.prev_h IS NOT NULL AND x.h + 0.001 < x.prev_h) AS h_decreased,
    MODE() WITHIN GROUP (ORDER BY x.ers_deploy_mode) AS avg_ers_deploy_mode,
    MODE() WITHIN GROUP (ORDER BY x.fuel_mix) AS avg_fuel_mix
  FROM (
    SELECT
      st.session_time,
      st.id,
      st.fuel_in_tank AS fuel,
      st.ers_deployed_this_lap AS dep,
      st.ers_harvested_mguk AS k,
      st.ers_harvested_mguh AS h,
      st.ers_deploy_mode,
      st.fuel_mix,
      LAG(st.ers_deployed_this_lap) OVER (ORDER BY st.session_time ASC, st.id ASC) AS prev_dep,
      LAG(st.ers_harvested_mguk) OVER (ORDER BY st.session_time ASC, st.id ASC) AS prev_k,
      LAG(st.ers_harvested_mguh) OVER (ORDER BY st.session_time ASC, st.id ASC) AS prev_h
    FROM strategy_state st
    WHERE st.session_uid = l.session_uid
      AND st.vehicle_idx = l.vehicle_idx
      AND st.session_time >= l.session_time_start
      AND st.session_time <= l.session_time_end
  ) x
) st ON TRUE
LEFT JOIN LATERAL (
  SELECT r.position
  FROM race_state r
  WHERE r.session_uid = l.session_uid
    AND r.vehicle_idx = l.vehicle_idx
    AND r.session_time >= l.session_time_start
    AND r.session_time <= l.session_time_end
  ORDER BY r.session_time ASC, r.id ASC
  LIMIT 1
) pos_s ON TRUE
LEFT JOIN LATERAL (
  SELECT r.position
  FROM race_state r
  WHERE r.session_uid = l.session_uid
    AND r.vehicle_idx = l.vehicle_idx
    AND r.session_time >= l.session_time_start
    AND r.session_time <= l.session_time_end
  ORDER BY r.session_time DESC, r.id DESC
  LIMIT 1
) pos_e ON TRUE
LEFT JOIN LATERAL (
  SELECT
    AVG(r.delta_to_leader)::double precision AS avg_delta_to_leader_ms,
    AVG(r.delta_to_car_in_front)::double precision AS avg_delta_to_front_ms,
    BOOL_OR(r.pit_status <> 0) AS pit_this_lap,
    MAX(r.num_pit_stops) AS pit_stops_end
  FROM race_state r
  WHERE r.session_uid = l.session_uid
    AND r.vehicle_idx = l.vehicle_idx
    AND r.session_time >= l.session_time_start
    AND r.session_time <= l.session_time_end
) rs ON TRUE
LEFT JOIN LATERAL (
  SELECT
    AVG(x.g_force_lat)::double precision AS avg_g_force_lat,
    MAX(x.g_force_lat)::double precision AS max_g_force_lat,
    AVG(x.g_force_long)::double precision AS avg_g_force_long,
    MIN(x.g_force_long)::double precision AS min_g_force_long,
    MAX(ABS(ATAN2(SIN(x.yaw - x.prev_yaw), COS(x.yaw - x.prev_yaw))
            / (x.session_time - x.prev_t)))
      FILTER (WHERE x.prev_t IS NOT NULL AND x.session_time > x.prev_t)
      AS max_yaw_rate
  FROM (
    SELECT
      m.g_force_lat, m.g_force_long, m.yaw, m.session_time,
      LAG(m.yaw) OVER (ORDER BY m.session_time ASC, m.id ASC) AS prev_yaw,
      LAG(m.session_time) OVER (ORDER BY m.session_time ASC, m.id ASC) AS prev_t
    FROM car_motion m
    WHERE m.session_uid = l.session_uid
      AND m.vehicle_idx = l.vehicle_idx
      AND m.session_time >= l.session_time_start
      AND m.session_time <= l.session_time_end
  ) x
) mot ON TRUE
LEFT JOIN LATERAL (
  SELECT
    cd.tyre_damage_fl, cd.tyre_damage_fr, cd.tyre_damage_rl, cd.tyre_damage_rr,
    cd.front_wing_damage, cd.rear_wing_damage, cd.floor_damage,
    cd.diffuser_damage, cd.sidepod_damage, cd.engine_damage, cd.gearbox_damage
  FROM car_damage cd
  WHERE cd.session_uid = l.session_uid
    AND cd.vehicle_idx = l.vehicle_idx
    AND cd.session_time >= l.session_time_start
    AND cd.session_time <= l.session_time_end
  ORDER BY cd.session_time ASC, cd.id ASC
  LIMIT 1
) dmg_s ON TRUE
LEFT JOIN LATERAL (
  SELECT
    cd.tyre_damage_fl, cd.tyre_damage_fr, cd.tyre_damage_rl, cd.tyre_damage_rr,
    cd.front_wing_damage, cd.rear_wing_damage, cd.floor_damage,
    cd.diffuser_damage, cd.sidepod_damage, cd.engine_damage, cd.gearbox_damage
  FROM car_damage cd
  WHERE cd.session_uid = l.session_uid
    AND cd.vehicle_idx = l.vehicle_idx
    AND cd.session_time >= l.session_time_start
    AND cd.session_time <= l.session_time_end
  ORDER BY cd.session_time DESC, cd.id DESC
  LIMIT 1
) dmg_e ON TRUE
LEFT JOIN LATERAL (
  SELECT sc.weather, sc.track_temperature, sc.air_temperature
  FROM session_condition sc
  WHERE sc.session_uid = l.session_uid
    AND sc.session_time <= (l.session_time_start + l.session_time_end) / 2.0
  ORDER BY sc.session_time DESC, sc.id DESC
  LIMIT 1
) wx ON TRUE
LEFT JOIN LATERAL (
  SELECT
    BOOL_OR(sc.safety_car_status <> 0) AS had_safety_car,
    MAX(GREATEST(sc.sector1_flag, sc.sector2_flag, sc.sector3_flag)) AS max_sector_flag
  FROM session_condition sc
  WHERE sc.session_uid = l.session_uid
    AND sc.session_time >= l.session_time_start
    AND sc.session_time <= l.session_time_end
) scw ON TRUE
WHERE l.session_uid = %s
ORDER BY l.vehicle_idx, l.lap_number
"""

UPSERT_SQL = """
INSERT INTO lap_feature (
    lap_id, feature_version, computed_at,
    avg_speed_kmh, max_speed_kmh, pct_full_throttle, pct_heavy_brake,
    pct_coasting, pct_drs_open, avg_gear, avg_engine_rpm, steering_smoothness_rms,
    tyre_wear_avg_start, tyre_wear_avg_end, tyre_wear_delta_avg,
    tyre_wear_delta_fl, tyre_wear_delta_fr, tyre_wear_delta_rl, tyre_wear_delta_rr,
    avg_tyre_temp_surface, avg_tyre_pressure,
    fuel_consumed_kg, fuel_at_end_kg, ers_deployed_total_j, ers_harvested_total_j,
    avg_ers_deploy_mode, avg_fuel_mix,
    start_position, end_position, positions_gained,
    avg_delta_to_leader_ms, avg_delta_to_front_ms, pit_this_lap,
    delta_previous_lap_ms, rolling_mean_3_lap_ms, rolling_median_3_lap_ms,
    rolling_mean_5_lap_ms, pace_delta_from_stint_baseline_ms,
    stint_id, lap_in_stint,
    had_safety_car, max_sector_flag,
    avg_g_force_lat, max_g_force_lat, avg_g_force_long, min_g_force_long, max_yaw_rate,
    total_damage_delta, any_tyre_damage_increase,
    weather, track_temperature, air_temperature
) VALUES (
    %s, %s, now(),
    %s, %s, %s, %s,
    %s, %s, %s, %s, %s,
    %s, %s, %s,
    %s, %s, %s, %s,
    %s, %s,
    %s, %s, %s, %s,
    %s, %s,
    %s, %s, %s,
    %s, %s, %s,
    %s, %s, %s,
    %s, %s,
    %s, %s,
    %s, %s,
    %s, %s, %s, %s, %s,
    %s, %s,
    %s, %s, %s
)
ON CONFLICT (lap_id) DO UPDATE SET
    feature_version = EXCLUDED.feature_version,
    computed_at = EXCLUDED.computed_at,
    avg_speed_kmh = EXCLUDED.avg_speed_kmh,
    max_speed_kmh = EXCLUDED.max_speed_kmh,
    pct_full_throttle = EXCLUDED.pct_full_throttle,
    pct_heavy_brake = EXCLUDED.pct_heavy_brake,
    pct_coasting = EXCLUDED.pct_coasting,
    pct_drs_open = EXCLUDED.pct_drs_open,
    avg_gear = EXCLUDED.avg_gear,
    avg_engine_rpm = EXCLUDED.avg_engine_rpm,
    steering_smoothness_rms = EXCLUDED.steering_smoothness_rms,
    tyre_wear_avg_start = EXCLUDED.tyre_wear_avg_start,
    tyre_wear_avg_end = EXCLUDED.tyre_wear_avg_end,
    tyre_wear_delta_avg = EXCLUDED.tyre_wear_delta_avg,
    tyre_wear_delta_fl = EXCLUDED.tyre_wear_delta_fl,
    tyre_wear_delta_fr = EXCLUDED.tyre_wear_delta_fr,
    tyre_wear_delta_rl = EXCLUDED.tyre_wear_delta_rl,
    tyre_wear_delta_rr = EXCLUDED.tyre_wear_delta_rr,
    avg_tyre_temp_surface = EXCLUDED.avg_tyre_temp_surface,
    avg_tyre_pressure = EXCLUDED.avg_tyre_pressure,
    fuel_consumed_kg = EXCLUDED.fuel_consumed_kg,
    fuel_at_end_kg = EXCLUDED.fuel_at_end_kg,
    ers_deployed_total_j = EXCLUDED.ers_deployed_total_j,
    ers_harvested_total_j = EXCLUDED.ers_harvested_total_j,
    avg_ers_deploy_mode = EXCLUDED.avg_ers_deploy_mode,
    avg_fuel_mix = EXCLUDED.avg_fuel_mix,
    start_position = EXCLUDED.start_position,
    end_position = EXCLUDED.end_position,
    positions_gained = EXCLUDED.positions_gained,
    avg_delta_to_leader_ms = EXCLUDED.avg_delta_to_leader_ms,
    avg_delta_to_front_ms = EXCLUDED.avg_delta_to_front_ms,
    pit_this_lap = EXCLUDED.pit_this_lap,
    delta_previous_lap_ms = EXCLUDED.delta_previous_lap_ms,
    rolling_mean_3_lap_ms = EXCLUDED.rolling_mean_3_lap_ms,
    rolling_median_3_lap_ms = EXCLUDED.rolling_median_3_lap_ms,
    rolling_mean_5_lap_ms = EXCLUDED.rolling_mean_5_lap_ms,
    pace_delta_from_stint_baseline_ms = EXCLUDED.pace_delta_from_stint_baseline_ms,
    stint_id = EXCLUDED.stint_id,
    lap_in_stint = EXCLUDED.lap_in_stint,
    had_safety_car = EXCLUDED.had_safety_car,
    max_sector_flag = EXCLUDED.max_sector_flag,
    avg_g_force_lat = EXCLUDED.avg_g_force_lat,
    max_g_force_lat = EXCLUDED.max_g_force_lat,
    avg_g_force_long = EXCLUDED.avg_g_force_long,
    min_g_force_long = EXCLUDED.min_g_force_long,
    max_yaw_rate = EXCLUDED.max_yaw_rate,
    total_damage_delta = EXCLUDED.total_damage_delta,
    any_tyre_damage_increase = EXCLUDED.any_tyre_damage_increase,
    weather = EXCLUDED.weather,
    track_temperature = EXCLUDED.track_temperature,
    air_temperature = EXCLUDED.air_temperature
RETURNING (xmax = 0) AS inserted
"""

SESSIONS_SQL = """
SELECT DISTINCT session_uid FROM lap ORDER BY session_uid
"""


def _f(v: Any) -> Optional[float]:
    if v is None:
        return None
    return float(v)


def _i(v: Any) -> Optional[int]:
    if v is None:
        return None
    return int(v)


def _b(v: Any) -> Optional[bool]:
    if v is None:
        return None
    return bool(v)


@dataclass
class FeatureRow:
    lap_id: int
    session_uid: int
    vehicle_idx: int
    lap_number: int
    lap_time_ms: Optional[int]
    is_outlap: bool
    is_inlap: bool
    tyre_age_at_start: Optional[int]
    avg_speed_kmh: Optional[float] = None
    max_speed_kmh: Optional[float] = None
    pct_full_throttle: Optional[float] = None
    pct_heavy_brake: Optional[float] = None
    pct_coasting: Optional[float] = None
    pct_drs_open: Optional[float] = None
    avg_gear: Optional[float] = None
    avg_engine_rpm: Optional[float] = None
    steering_smoothness_rms: Optional[float] = None
    tyre_wear_avg_start: Optional[float] = None
    tyre_wear_avg_end: Optional[float] = None
    tyre_wear_worst_start: Optional[float] = None
    tyre_wear_worst_end: Optional[float] = None
    tyre_wear_delta_avg: Optional[float] = None
    tyre_wear_delta_worst: Optional[float] = None
    tyre_wear_delta_fl: Optional[float] = None
    tyre_wear_delta_fr: Optional[float] = None
    tyre_wear_delta_rl: Optional[float] = None
    tyre_wear_delta_rr: Optional[float] = None
    avg_tyre_temp_surface: Optional[float] = None
    avg_tyre_pressure: Optional[float] = None
    fuel_consumed_kg: Optional[float] = None
    fuel_at_end_kg: Optional[float] = None
    ers_deployed_total_j: Optional[float] = None
    ers_harvested_total_j: Optional[float] = None
    avg_ers_deploy_mode: Optional[float] = None
    avg_fuel_mix: Optional[float] = None
    start_position: Optional[int] = None
    end_position: Optional[int] = None
    positions_gained: Optional[int] = None
    avg_delta_to_leader_ms: Optional[float] = None
    avg_delta_to_front_ms: Optional[float] = None
    pit_this_lap: Optional[bool] = None
    pit_stops_end: Optional[int] = None
    delta_previous_lap_ms: Optional[int] = None
    rolling_mean_3_lap_ms: Optional[float] = None
    rolling_median_3_lap_ms: Optional[float] = None
    rolling_mean_5_lap_ms: Optional[float] = None
    pace_delta_from_stint_baseline_ms: Optional[float] = None
    stint_id: Optional[int] = None
    lap_in_stint: Optional[int] = None
    had_safety_car: Optional[bool] = None
    max_sector_flag: Optional[int] = None
    avg_g_force_lat: Optional[float] = None
    max_g_force_lat: Optional[float] = None
    avg_g_force_long: Optional[float] = None
    min_g_force_long: Optional[float] = None
    max_yaw_rate: Optional[float] = None
    total_damage_delta: Optional[float] = None
    any_tyre_damage_increase: Optional[bool] = None
    weather: Optional[int] = None
    track_temperature: Optional[int] = None
    air_temperature: Optional[int] = None
    extras: dict[str, Any] = field(default_factory=dict)


def _row_from_sql(row: Sequence[Any]) -> FeatureRow:
    rec = FeatureRow(
        lap_id=int(row[0]),
        session_uid=int(row[1]),
        vehicle_idx=int(row[2]),
        lap_number=int(row[3]),
        lap_time_ms=_i(row[4]),
        is_outlap=bool(row[5]),
        is_inlap=bool(row[6]),
        tyre_age_at_start=_i(row[7]),
        avg_speed_kmh=_f(row[10]),
        max_speed_kmh=_f(row[11]),
        pct_full_throttle=_f(row[12]),
        pct_heavy_brake=_f(row[13]),
        pct_coasting=_f(row[14]),
        pct_drs_open=_f(row[15]),
        avg_gear=_f(row[16]),
        avg_engine_rpm=_f(row[17]),
        steering_smoothness_rms=_f(row[18]),
        tyre_wear_avg_start=_f(row[19]),
        tyre_wear_avg_end=_f(row[20]),
        avg_tyre_temp_surface=_f(row[29]),
        avg_tyre_pressure=_f(row[30]),
        fuel_at_end_kg=_f(row[32]),
        avg_ers_deploy_mode=_f(row[42]),
        avg_fuel_mix=_f(row[43]),
        start_position=_i(row[44]),
        end_position=_i(row[45]),
        avg_delta_to_leader_ms=_f(row[46]),
        avg_delta_to_front_ms=_f(row[47]),
        pit_this_lap=_b(row[48]),
        pit_stops_end=_i(row[49]),
        avg_g_force_lat=_f(row[50]),
        max_g_force_lat=_f(row[51]),
        avg_g_force_long=_f(row[52]),
        min_g_force_long=_f(row[53]),
        max_yaw_rate=_f(row[54]),
        weather=_i(row[77]),
        track_temperature=_i(row[78]),
        air_temperature=_i(row[79]),
        had_safety_car=_b(row[80]),
        max_sector_flag=_i(row[81]),
    )
    fl_s, fr_s, rl_s, rr_s = _f(row[21]), _f(row[22]), _f(row[23]), _f(row[24])
    fl_e, fr_e, rl_e, rr_e = _f(row[25]), _f(row[26]), _f(row[27]), _f(row[28])
    corner_st = [v for v in (fl_s, fr_s, rl_s, rr_s) if v is not None]
    corner_en = [v for v in (fl_e, fr_e, rl_e, rr_e) if v is not None]
    rec.tyre_wear_worst_start = max(corner_st) if corner_st else None
    rec.tyre_wear_worst_end = max(corner_en) if corner_en else None
    rec.tyre_wear_delta_avg = wear_delta(rec.tyre_wear_avg_start, rec.tyre_wear_avg_end)
    rec.tyre_wear_delta_worst = wear_delta(rec.tyre_wear_worst_start, rec.tyre_wear_worst_end)
    rec.tyre_wear_delta_fl = wear_delta(fl_s, fl_e)
    rec.tyre_wear_delta_fr = wear_delta(fr_s, fr_e)
    rec.tyre_wear_delta_rl = wear_delta(_f(row[23]), _f(row[27]))
    rec.tyre_wear_delta_rr = wear_delta(_f(row[24]), _f(row[28]))
    rec.fuel_consumed_kg = fuel_consumed_kg(_f(row[31]), rec.fuel_at_end_kg)
    rec.ers_deployed_total_j = counter_delta(_f(row[33]), _f(row[34]), bool(row[35]) if row[35] is not None else False)
    k_delta = counter_delta(_f(row[36]), _f(row[37]), bool(row[38]) if row[38] is not None else False)
    h_delta = counter_delta(_f(row[39]), _f(row[40]), bool(row[41]) if row[41] is not None else False)
    if k_delta is None or h_delta is None:
        rec.ers_harvested_total_j = None
    else:
        rec.ers_harvested_total_j = k_delta + h_delta
    if rec.start_position is not None and rec.end_position is not None:
        rec.positions_gained = rec.start_position - rec.end_position
    start_dmg = [row[i] for i in range(55, 66)]
    end_dmg = [row[i] for i in range(66, 77)]
    if any(v is not None for v in start_dmg) and any(v is not None for v in end_dmg):
        rec.total_damage_delta, rec.any_tyre_damage_increase = damage_delta(start_dmg, end_dmg)
    return rec


def derive_session_features(rows: list[FeatureRow]) -> list[FeatureRow]:
    by_car: dict[int, list[FeatureRow]] = {}
    for r in rows:
        by_car.setdefault(r.vehicle_idx, []).append(r)
    for _vid, group in by_car.items():
        group.sort(key=lambda x: x.lap_number)
        pace = [
            PaceLap(
                lap_number=r.lap_number,
                lap_time_ms=r.lap_time_ms,
                is_outlap=r.is_outlap,
                is_inlap=r.is_inlap,
                tyre_age_at_start=r.tyre_age_at_start,
                pit_stops_end=r.pit_stops_end,
            )
            for r in group
        ]
        assign_stints(pace)
        assign_pace(pace)
        by_lap = {p.lap_number: p for p in pace}
        for r in group:
            p = by_lap[r.lap_number]
            r.stint_id = p.stint_id
            r.lap_in_stint = p.lap_in_stint
            r.delta_previous_lap_ms = p.delta_previous_lap_ms
            r.rolling_mean_3_lap_ms = p.rolling_mean_3_lap_ms
            r.rolling_median_3_lap_ms = p.rolling_median_3_lap_ms
            r.rolling_mean_5_lap_ms = p.rolling_mean_5_lap_ms
            r.pace_delta_from_stint_baseline_ms = p.pace_delta_from_stint_baseline_ms
    return rows


def _upsert_params(rec: FeatureRow) -> tuple[Any, ...]:
    return (
        rec.lap_id,
        FEATURE_VERSION,
        rec.avg_speed_kmh,
        rec.max_speed_kmh,
        rec.pct_full_throttle,
        rec.pct_heavy_brake,
        rec.pct_coasting,
        rec.pct_drs_open,
        rec.avg_gear,
        rec.avg_engine_rpm,
        rec.steering_smoothness_rms,
        rec.tyre_wear_avg_start,
        rec.tyre_wear_avg_end,
        rec.tyre_wear_delta_avg,
        rec.tyre_wear_delta_fl,
        rec.tyre_wear_delta_fr,
        rec.tyre_wear_delta_rl,
        rec.tyre_wear_delta_rr,
        rec.avg_tyre_temp_surface,
        rec.avg_tyre_pressure,
        rec.fuel_consumed_kg,
        rec.fuel_at_end_kg,
        rec.ers_deployed_total_j,
        rec.ers_harvested_total_j,
        rec.avg_ers_deploy_mode,
        rec.avg_fuel_mix,
        rec.start_position,
        rec.end_position,
        rec.positions_gained,
        rec.avg_delta_to_leader_ms,
        rec.avg_delta_to_front_ms,
        rec.pit_this_lap,
        rec.delta_previous_lap_ms,
        rec.rolling_mean_3_lap_ms,
        rec.rolling_median_3_lap_ms,
        rec.rolling_mean_5_lap_ms,
        rec.pace_delta_from_stint_baseline_ms,
        rec.stint_id,
        rec.lap_in_stint,
        rec.had_safety_car,
        rec.max_sector_flag,
        rec.avg_g_force_lat,
        rec.max_g_force_lat,
        rec.avg_g_force_long,
        rec.min_g_force_long,
        rec.max_yaw_rate,
        rec.total_damage_delta,
        rec.any_tyre_damage_increase,
        rec.weather,
        rec.track_temperature,
        rec.air_temperature,
    )


def fetch_feature_sources(conn, session_uid: int) -> list[FeatureRow]:
    with conn.cursor() as cur:
        cur.execute(FEATURES_SQL, (session_uid,))
        return [_row_from_sql(r) for r in cur.fetchall()]


def list_session_uids(conn) -> list[int]:
    with conn.cursor() as cur:
        cur.execute(SESSIONS_SQL)
        return [int(r[0]) for r in cur.fetchall()]


def upsert_features(conn, records: Sequence[FeatureRow]) -> dict[str, int]:
    inserted = 0
    updated = 0
    with conn.cursor() as cur:
        for rec in records:
            cur.execute(UPSERT_SQL, _upsert_params(rec))
            flag = cur.fetchone()
            if flag and flag[0]:
                inserted += 1
            else:
                updated += 1
    return {"inserted": inserted, "updated": updated, "written": inserted + updated}


def process_session(conn, session_uid: int) -> dict[str, Any]:
    rows = fetch_feature_sources(conn, session_uid)
    records = derive_session_features(rows)
    stats = upsert_features(conn, records)
    stats.update(
        {
            "session_uid": session_uid,
            "laps": len(records),
            "timed": sum(1 for r in records if r.lap_time_ms is not None),
        }
    )
    return stats


def process_session_txn(session_uid: int) -> dict[str, Any]:
    conn = connect()
    try:
        with conn.transaction():
            stats = process_session(conn, session_uid)
        return stats
    except Exception:
        logger.exception(
            "feature_builder failed for session_uid=%s; transaction rolled back",
            session_uid,
        )
        raise
    finally:
        conn.close()


def process_all_races() -> list[dict[str, Any]]:
    conn = connect()
    results: list[dict[str, Any]] = []
    try:
        uids = list_session_uids(conn)
        for uid in uids:
            try:
                with conn.transaction():
                    results.append(process_session(conn, uid))
            except Exception:
                logger.exception(
                    "feature_builder failed for session_uid=%s; rolled back that session",
                    uid,
                )
                raise
        return results
    finally:
        conn.close()


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Rebuild lap_feature rows from lap + hypertables.")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--session-uid", type=int, help="Signed session_uid as stored in Postgres.")
    g.add_argument("--all-races", action="store_true", help="Process every session that has lap rows.")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    if args.all_races:
        rows = process_all_races()
        for s in rows:
            logger.info(
                "session %s: written=%s inserted=%s updated=%s laps=%s timed=%s",
                s["session_uid"],
                s["written"],
                s["inserted"],
                s["updated"],
                s["laps"],
                s["timed"],
            )
        logger.info("sessions=%s total_written=%s", len(rows), sum(s["written"] for s in rows))
        return 0

    s = process_session_txn(args.session_uid)
    logger.info(
        "session %s: written=%s inserted=%s updated=%s laps=%s timed=%s",
        s["session_uid"],
        s["written"],
        s["inserted"],
        s["updated"],
        s["laps"],
        s["timed"],
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
