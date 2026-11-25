"""
PHASE 3 — Race State Engine.

Deterministic, descriptive snapshot of one completed lap. No predictions,
no writes to ``lap`` / ``lap_feature``, no schema changes.

CLI (from the Backend directory)::

    python -m telemetry.race_state --session-uid 6150552979700733157 --lap 25
    python -m telemetry.race_state --all-races --write-report

Taxonomy
--------
OBSERVED            copied from ``lap`` / ``lap_feature``
DERIVED             green-lap flag, wear-reset flag, race-stint flag,
                    recent fuel mean, completeness ratio
BASELINE_RELATIVE   ``pace_delta_from_stint_baseline_ms`` (already stored)
PREDICTED           not produced

Green lap (default, PHASE 2.1)
------------------------------
lap_time_ms is not NULL
AND is_outlap is False
AND is_inlap is False
AND pit_this_lap is False
AND had_safety_car is False

``is_valid`` is ignored (not FIA validity).

Race stint
----------
A stint with exactly one lap that is an inlap with ``pit_this_lap`` is a
singleton pit stint, not a race stint.

Wear
----
``tyre_wear_delta_avg < -1`` AND ``pit_this_lap`` → plausible tyre-set reset.
Those deltas are never treated as degradation.

Fuel recent mean
----------------
Mean of ``fuel_consumed_kg`` on the last up to 3 **green** laps with
non-NULL consumption among laps 1..L. NULL if none. No imputation.

JSON
----
``session_uid`` is a decimal string (signed bigint is not JS-safe).
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Iterable, Iterator, Optional, Sequence

from telemetry.feature_validator import (
    COMPOUND_NAMES,
    DAMAGE_DROP,
    G_LAT_OUTLIER,
    G_LONG_OUTLIER,
    WEAR_RESET_THRESHOLD,
    LapView,
    load_rows,
)
from telemetry.lap_builder import connect, find_backend_dir

logger = logging.getLogger("telemetry.race_state")

SCHEMA_VERSION = "race_state_v1"
FUEL_RECENT_WINDOW = 3

COMPLETENESS_FIELDS: tuple[str, ...] = (
    "lap_time_ms",
    "compound_at_start",
    "tyre_age_at_start",
    "wear_avg_start",
    "wear_avg_end",
    "fuel_at_start_kg",
    "fuel_at_end_kg",
    "fuel_consumed_kg",
    "stint_id",
    "end_position",
    "weather",
    "track_temperature",
    "air_temperature",
)


@dataclass(frozen=True)
class LapSnapshot:
    """Minimal per-lap input. Missing numeric fields stay None."""

    session_uid: int
    vehicle_idx: int
    lap_number: int
    track: Optional[str] = None
    lap_time_ms: Optional[int] = None
    is_outlap: bool = False
    is_inlap: bool = False
    compound_at_start: Optional[int] = None
    tyre_age_at_start: Optional[int] = None
    fuel_at_start_kg: Optional[float] = None
    fuel_at_end_kg: Optional[float] = None
    fuel_consumed_kg: Optional[float] = None
    delta_previous_lap_ms: Optional[int] = None
    rolling_mean_3_lap_ms: Optional[float] = None
    rolling_median_3_lap_ms: Optional[float] = None
    rolling_mean_5_lap_ms: Optional[float] = None
    pace_delta_from_stint_baseline_ms: Optional[float] = None
    stint_id: Optional[int] = None
    lap_in_stint: Optional[int] = None
    wear_avg_start: Optional[float] = None
    wear_avg_end: Optional[float] = None
    wear_delta_avg: Optional[float] = None
    wear_worst_start: Optional[float] = None
    wear_worst_end: Optional[float] = None
    wear_delta_worst: Optional[float] = None
    pit_this_lap: bool = False
    had_safety_car: bool = False
    max_sector_flag: Optional[int] = None
    start_position: Optional[int] = None
    end_position: Optional[int] = None
    positions_gained: Optional[int] = None
    weather: Optional[int] = None
    track_temperature: Optional[int] = None
    air_temperature: Optional[int] = None
    total_damage_delta: Optional[float] = None
    any_tyre_damage_increase: Optional[bool] = None
    max_g_force_lat: Optional[float] = None
    min_g_force_long: Optional[float] = None
    # Lap in progress at a lights-out (LGOT) event; None = the session has no start event stored.
    standing_start: Optional[bool] = None

    @classmethod
    def from_view(cls, row: LapView) -> "LapSnapshot":
        return cls(
            session_uid=row.session_uid,
            vehicle_idx=row.vehicle_idx,
            lap_number=row.lap_number,
            track=row.track,
            lap_time_ms=row.lap_time_ms,
            is_outlap=row.is_outlap,
            is_inlap=row.is_inlap,
            compound_at_start=row.compound_at_start,
            tyre_age_at_start=row.tyre_age_at_start,
            fuel_at_start_kg=row.fuel_at_start_kg,
            fuel_at_end_kg=row.fuel_at_end_kg,
            fuel_consumed_kg=row.fuel_consumed_kg,
            delta_previous_lap_ms=row.delta_previous_lap_ms,
            rolling_mean_3_lap_ms=row.rolling_mean_3_lap_ms,
            rolling_median_3_lap_ms=row.rolling_median_3_lap_ms,
            rolling_mean_5_lap_ms=row.rolling_mean_5_lap_ms,
            pace_delta_from_stint_baseline_ms=row.pace_delta_from_stint_baseline_ms,
            stint_id=row.stint_id,
            lap_in_stint=row.lap_in_stint,
            wear_avg_start=row.tyre_wear_avg_start,
            wear_avg_end=row.tyre_wear_avg_end,
            wear_delta_avg=row.tyre_wear_delta_avg,
            pit_this_lap=bool(row.pit_this_lap),
            had_safety_car=bool(row.had_safety_car),
            max_sector_flag=row.max_sector_flag,
            start_position=row.start_position,
            end_position=row.end_position,
            positions_gained=row.positions_gained,
            weather=row.weather,
            track_temperature=row.track_temperature,
            air_temperature=row.air_temperature,
            total_damage_delta=row.total_damage_delta,
            any_tyre_damage_increase=row.any_tyre_damage_increase,
            max_g_force_lat=row.max_g_force_lat,
            min_g_force_long=row.min_g_force_long,
        )


def is_green_lap(s: LapSnapshot) -> bool:
    """Usable for descriptive baselines. Does not read ``is_valid``."""
    return (
        s.lap_time_ms is not None
        and not s.is_outlap
        and not s.is_inlap
        and not s.pit_this_lap
        and not s.had_safety_car
    )


# Race-start laps in pace / degradation fits (PHASE 6, telemetry/race_start.py):
#   off             every green lap is used (phase5_v2 as deployed)
#   standing_start  the lap in progress at lights-out is not a tyre sample: it starts from
#                   standstill on the grid, off the timing line. Race lap 1 when the session has
#                   no start event (labelled fallback). Lap 2 and restart laps are kept.
#   first_two_laps  sensitivity only: race laps 1-2 (and the lap after a standing restart) dropped
RACE_START_RULES: tuple[str, ...] = ("off", "standing_start", "first_two_laps")
_race_start_rule = "off"


def get_race_start_rule() -> str:
    return _race_start_rule


def set_race_start_rule(rule: str) -> None:
    global _race_start_rule
    if rule not in RACE_START_RULES:
        raise ValueError(f"unknown race-start rule {rule!r}; one of {RACE_START_RULES}")
    _race_start_rule = rule


@contextmanager
def race_start_rule(rule: str) -> Iterator[None]:
    previous = get_race_start_rule()
    set_race_start_rule(rule)
    try:
        yield
    finally:
        set_race_start_rule(previous)


def start_lap_source(s: LapSnapshot) -> Optional[str]:
    """Why ``s`` is a standing-start lap: "event" (lights-out during it), "lap1_fallback" (race lap 1,
    no start event stored for the session), or None."""
    if s.standing_start:
        return "event"
    if s.standing_start is None and s.lap_number == 1:
        return "lap1_fallback"
    return None


def is_start_affected(s: LapSnapshot, history: Sequence[LapSnapshot] = ()) -> bool:
    """Excluded from pace / degradation fits under the active race-start rule.

    ``history`` (same car and session) is only read by ``first_two_laps``, for the lap after a
    standing restart."""
    rule = _race_start_rule
    if rule == "off":
        return False
    if start_lap_source(s) is not None:
        return True
    if rule == "first_two_laps":
        if s.lap_number == 2:
            return True
        prev = next((h for h in history if h.lap_number == s.lap_number - 1), None)
        return prev is not None and bool(prev.standing_start)
    return False


def mark_standing_starts(
    snaps: Sequence[LapSnapshot],
    lights_out: dict[int, Sequence[float]],
    lap_end_time: dict[tuple[int, int, int], Optional[float]],
) -> list[LapSnapshot]:
    """Set ``standing_start`` from lights-out times per session.

    The standing-start lap is the first lap of the car whose end time is after the lights-out
    time (the lap in progress, or about to start, at lights-out). Sessions without a
    lights-out event keep None.
    """
    out: list[LapSnapshot] = []
    by_car = group_by_car(snaps)
    flagged: set[tuple[int, int, int]] = set()
    for (uid, vid), laps in by_car.items():
        times = lights_out.get(uid)
        if not times:
            continue
        ordered = sorted(laps, key=lambda s: s.lap_number)
        for t in times:
            hit = next(
                (s for s in ordered if (lap_end_time.get((uid, vid, s.lap_number)) or float("-inf")) > float(t)),
                None,
            )
            if hit is not None:
                flagged.add((uid, vid, hit.lap_number))
    for s in snaps:
        if not lights_out.get(s.session_uid):
            out.append(s)
            continue
        out.append(replace(s, standing_start=(s.session_uid, s.vehicle_idx, s.lap_number) in flagged))
    return out


def is_wear_reset_plausible(s: LapSnapshot) -> bool:
    """Old→new tyre set inside the lap window. Not a degradation sample."""
    if s.wear_delta_avg is None:
        return False
    if s.wear_delta_avg < WEAR_RESET_THRESHOLD and (s.pit_this_lap or s.is_inlap):
        return True
    return s.wear_delta_avg < WEAR_RESET_THRESHOLD * 10 and s.is_inlap


def is_singleton_pit_stint(members: Sequence[LapSnapshot]) -> bool:
    if len(members) != 1:
        return False
    only = members[0]
    return only.pit_this_lap and only.is_inlap


def is_race_stint(members: Sequence[LapSnapshot]) -> bool:
    return not is_singleton_pit_stint(members)


def is_g_force_outlier(s: LapSnapshot) -> bool:
    if s.max_g_force_lat is not None and s.max_g_force_lat > G_LAT_OUTLIER:
        return True
    if s.min_g_force_long is not None and s.min_g_force_long < G_LONG_OUTLIER:
        return True
    return False


def is_damage_outlier(s: LapSnapshot) -> bool:
    return s.total_damage_delta is not None and s.total_damage_delta < DAMAGE_DROP


def compound_name(code: Optional[int]) -> Optional[str]:
    if code is None:
        return None
    return COMPOUND_NAMES.get(int(code), f"code_{int(code)}")


def recent_fuel_mean_kg(
    history: Sequence[LapSnapshot], upto_lap: int, window: int = FUEL_RECENT_WINDOW
) -> tuple[Optional[float], int]:
    """Mean fuel_consumed on last ``window`` green laps with fuel, among 1..upto_lap.

    Returns (mean_or_None, n_used). Never looks at lap > upto_lap.
    """
    vals: list[float] = []
    for s in history:
        if s.lap_number > upto_lap:
            continue
        if not is_green_lap(s):
            continue
        if s.fuel_consumed_kg is None:
            continue
        vals.append(float(s.fuel_consumed_kg))
    if not vals:
        return None, 0
    used = vals[-window:]
    return sum(used) / len(used), len(used)


def _stint_members(
    history: Sequence[LapSnapshot], stint_id: Optional[int]
) -> list[LapSnapshot]:
    if stint_id is None:
        return []
    return [s for s in history if s.stint_id == stint_id]


def completeness(s: LapSnapshot) -> dict[str, Any]:
    values = {
        "lap_time_ms": s.lap_time_ms,
        "compound_at_start": s.compound_at_start,
        "tyre_age_at_start": s.tyre_age_at_start,
        "wear_avg_start": s.wear_avg_start,
        "wear_avg_end": s.wear_avg_end,
        "fuel_at_start_kg": s.fuel_at_start_kg,
        "fuel_at_end_kg": s.fuel_at_end_kg,
        "fuel_consumed_kg": s.fuel_consumed_kg,
        "stint_id": s.stint_id,
        "end_position": s.end_position,
        "weather": s.weather,
        "track_temperature": s.track_temperature,
        "air_temperature": s.air_temperature,
    }
    present = [name for name in COMPLETENESS_FIELDS if values[name] is not None]
    total = len(COMPLETENESS_FIELDS)
    return {
        "fields": list(COMPLETENESS_FIELDS),
        "present_fields": present,
        "present": len(present),
        "total": total,
        "ratio": len(present) / total if total else 0.0,
        "formula": "present / total over COMPLETENESS_FIELDS; NULL does not count as present",
    }


def build_race_state(current: LapSnapshot, history: Sequence[LapSnapshot]) -> dict[str, Any]:
    """Snapshot for ``current.lap_number``. ``history`` must be the same car/session.

    Only laps with ``lap_number <= current.lap_number`` are used for derived
    aggregates (recent fuel, stint length among seen laps). Callers should pass
    the full session; extra future laps are ignored, never read for pace.
    """
    seen = [
        s
        for s in history
        if s.lap_number <= current.lap_number
        and s.session_uid == current.session_uid
        and s.vehicle_idx == current.vehicle_idx
    ]
    seen = sorted(seen, key=lambda s: s.lap_number)
    stint_mem = _stint_members(seen, current.stint_id)
    race_stint = is_race_stint(stint_mem) if stint_mem else False
    wear_reset = is_wear_reset_plausible(current)
    green = is_green_lap(current)
    usable_deg = (
        green
        and not wear_reset
        and race_stint
        and current.wear_delta_avg is not None
        and current.wear_delta_avg >= WEAR_RESET_THRESHOLD
    )
    fuel_mean, fuel_n = recent_fuel_mean_kg(seen, current.lap_number)
    is_last_lap = current.lap_time_ms is None

    g_out = is_g_force_outlier(current)
    dmg_out = is_damage_outlier(current)

    indicators = {
        "has_lap_time": current.lap_time_ms is not None,
        "has_tyre_compound": current.compound_at_start is not None,
        "has_tyre_age": current.tyre_age_at_start is not None,
        "has_wear_start": current.wear_avg_start is not None,
        "has_wear_end": current.wear_avg_end is not None,
        "has_fuel_start": current.fuel_at_start_kg is not None,
        "has_fuel_end": current.fuel_at_end_kg is not None,
        "has_fuel_consumed": current.fuel_consumed_kg is not None,
        "has_rolling_mean_3": current.rolling_mean_3_lap_ms is not None,
        "has_stint_baseline": current.pace_delta_from_stint_baseline_ms is not None,
        "is_green_lap": green,
        "is_usable_for_tyre_degradation": usable_deg,
        "is_race_stint": race_stint,
        "is_singleton_pit_stint": is_singleton_pit_stint(stint_mem) if stint_mem else False,
        "is_pit_lap": current.pit_this_lap,
        "is_inlap": current.is_inlap,
        "is_outlap": current.is_outlap,
        "is_safety_car": current.had_safety_car,
        "is_last_lap": is_last_lap,
        "wear_reset_plausible": wear_reset,
        "g_force_outlier": g_out,
        "damage_outlier": dmg_out,
    }

    return {
        "schema_version": SCHEMA_VERSION,
        "session_uid": str(current.session_uid),
        "vehicle_idx": current.vehicle_idx,
        "track": current.track,
        "lap": current.lap_number,
        "taxonomy": {
            "OBSERVED": [
                "tyres.compound",
                "tyres.tyre_age_at_start",
                "tyres.wear_avg_start",
                "tyres.wear_avg_end",
                "fuel.fuel_at_start_kg",
                "fuel.fuel_at_end_kg",
                "pace.lap_time_ms",
                "position.*",
                "conditions.*",
                "events.*",
                "damage.total_damage_delta",
            ],
            "DERIVED": [
                "tyres.wear_delta_avg",
                "tyres.wear_reset_plausible",
                "tyres.is_race_stint",
                "tyres.usable_for_degradation",
                "pace.is_green_lap",
                "fuel.fuel_consumed_kg",
                "fuel.recent_mean_consumed_kg",
                "data_quality.*",
            ],
            "BASELINE_RELATIVE": ["pace.pace_delta_from_stint_baseline_ms"],
            "PREDICTED": [],
        },
        "tyres": {
            "compound": current.compound_at_start,
            "compound_name": compound_name(current.compound_at_start),
            "tyre_age_at_start": current.tyre_age_at_start,
            "wear_avg_start": current.wear_avg_start,
            "wear_avg_end": current.wear_avg_end,
            "wear_delta_avg": current.wear_delta_avg,
            "wear_reset_plausible": wear_reset,
            "usable_for_degradation": usable_deg,
            "stint_id": current.stint_id,
            "lap_in_stint": current.lap_in_stint,
            "stint_length_laps": len(stint_mem),
            "is_race_stint": race_stint,
        },
        "pace": {
            "lap_time_ms": current.lap_time_ms,
            "delta_previous_lap_ms": current.delta_previous_lap_ms,
            "rolling_mean_3_lap_ms": current.rolling_mean_3_lap_ms,
            "rolling_median_3_lap_ms": current.rolling_median_3_lap_ms,
            "rolling_mean_5_lap_ms": current.rolling_mean_5_lap_ms,
            "pace_delta_from_stint_baseline_ms": current.pace_delta_from_stint_baseline_ms,
            "is_green_lap": green,
        },
        "fuel": {
            "fuel_at_start_kg": current.fuel_at_start_kg,
            "fuel_at_end_kg": current.fuel_at_end_kg,
            "fuel_consumed_kg": current.fuel_consumed_kg,
            "recent_mean_consumed_kg": fuel_mean,
            "recent_mean_n": fuel_n,
            "recent_mean_window": FUEL_RECENT_WINDOW,
            "recent_mean_rule": "mean of last <=3 green laps with non-NULL fuel_consumed among 1..L",
        },
        "position": {
            "start": current.start_position,
            "end": current.end_position,
            "gained": current.positions_gained,
        },
        "conditions": {
            "weather": current.weather,
            "track_temperature": current.track_temperature,
            "air_temperature": current.air_temperature,
        },
        "events": {
            "pit_this_lap": current.pit_this_lap,
            "is_outlap": current.is_outlap,
            "is_inlap": current.is_inlap,
            "had_safety_car": current.had_safety_car,
            "max_sector_flag": current.max_sector_flag,
        },
        "damage": {
            "total_damage_delta": current.total_damage_delta,
            "any_tyre_damage_increase": current.any_tyre_damage_increase,
            "outlier": dmg_out,
        },
        "data_quality": {
            "indicators": indicators,
            "completeness": completeness(current),
            "g_force_outlier": g_out,
        },
    }


def build_race_states(history: Sequence[LapSnapshot]) -> list[dict[str, Any]]:
    ordered = sorted(history, key=lambda s: s.lap_number)
    return [build_race_state(s, ordered) for s in ordered]


def group_by_car(rows: Iterable[LapSnapshot]) -> dict[tuple[int, int], list[LapSnapshot]]:
    grouped: dict[tuple[int, int], list[LapSnapshot]] = defaultdict(list)
    for s in rows:
        grouped[(s.session_uid, s.vehicle_idx)].append(s)
    return grouped


def build_all_race_states(rows: Iterable[LapSnapshot]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for key in sorted(group_by_car(rows)):
        out.extend(build_race_states(group_by_car(rows)[key]))
    return out


def to_json(state: dict[str, Any]) -> str:
    return json.dumps(state, sort_keys=True, ensure_ascii=True, default=str)


def snapshots_from_db(session_uid: Optional[int] = None) -> list[LapSnapshot]:
    conn = connect()
    try:
        views = load_rows(conn)
        lights_out, lap_end = load_start_events(conn, session_uid)
    finally:
        conn.close()
    snaps = [LapSnapshot.from_view(v) for v in views]
    if session_uid is not None:
        snaps = [s for s in snaps if s.session_uid == session_uid]
    from telemetry.lap_stint_reconcile import reconcile_snapshots

    snaps = reconcile_snapshots(mark_standing_starts(snaps, lights_out, lap_end))
    return snaps


def load_start_events(
    conn: Any, session_uid: Optional[int] = None
) -> tuple[dict[int, list[float]], dict[tuple[int, int, int], Optional[float]]]:
    """Lights-out (LGOT) session times per session and each lap's end session time."""
    cur = conn.cursor()
    where, args = ("and session_uid = %s", (session_uid,)) if session_uid is not None else ("", ())
    cur.execute(
        f"select session_uid, session_time from session_event where event_type = 'LGOT' {where} order by 1, 2",
        args,
    )
    lights_out: dict[int, list[float]] = defaultdict(list)
    for uid, t in cur.fetchall():
        if t is not None:
            lights_out[int(uid)].append(float(t))
    cur.execute(f"select session_uid, vehicle_idx, lap_number, session_time_end from lap where true {where}", args)
    lap_end = {
        (int(u), int(v), int(n)): (None if t is None else float(t)) for u, v, n, t in cur.fetchall()
    }
    return dict(lights_out), lap_end


def render_phase3_report(example: dict[str, Any], n_states: int, n_sessions: int) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    example_json = json.dumps(example, indent=2, sort_keys=True, ensure_ascii=True, default=str)
    return f"""# PHASE 3 — Race State Engine

Generated `{now}`. Read-only over `lap` ⋈ `lap_feature`. No writes. No ML. No PHASE 4.

## Architecture

`telemetry/race_state.py` builds a JSON-serialisable snapshot per `(session_uid, vehicle_idx, lap_number)`.

```
lap + lap_feature  →  LapSnapshot  →  build_race_state(current, history<=L)
```

- No new tables. State is computed in process memory.
- `session_uid` is emitted as a **decimal string** (signed bigint is not safe in JSON Number).
- `schema_version`: `{SCHEMA_VERSION}`.
- Future laps in `history` are ignored for derived aggregates. Pace fields are copied from stored PHASE 2 columns (already causal).

Corpus used for the example: **{n_states}** lap snapshots across **{n_sessions}** sessions.

## Race State definition

Top-level keys: `session_uid`, `vehicle_idx`, `track`, `lap`, `tyres`, `pace`, `fuel`, `position`, `conditions`, `events`, `damage`, `data_quality`, `taxonomy`.

| Block | Contents | Class |
|---|---|---|
| tyres | compound, age, wear start/end/delta, stint, reset/race-stint flags | OBSERVED + DERIVED |
| pace | lap_time, delta prev, rolling 3/5, median 3, stint baseline delta | OBSERVED / DERIVED / BASELINE_RELATIVE |
| fuel | start, end, consumed, recent green mean | OBSERVED / DERIVED |
| position | start, end, gained | OBSERVED |
| conditions | weather, track/air temp | OBSERVED |
| events | pit, outlap, inlap, SC, sector flag | OBSERVED |
| damage | total delta, tyre-damage flag | OBSERVED |
| data_quality | boolean indicators + completeness ratio | DERIVED |

`taxonomy.PREDICTED` is always `[]`.

## Green lap rule

A lap is green iff **all** of:

1. `lap_time_ms` is not NULL
2. `is_outlap = false`
3. `is_inlap = false`
4. `pit_this_lap = false`
5. `had_safety_car = false`

`is_valid` is **not** used (PHASE 1: it only means “has a time”).

Green laps are the only laps that enter `fuel.recent_mean_consumed_kg` and `tyres.usable_for_degradation`.

## Tyres / pits / Safety Car

- Wear reset plausible: `wear_delta_avg < {WEAR_RESET_THRESHOLD}` **and** `pit_this_lap`. Not degradation.
- Singleton pit stint: stint length = 1 **and** that lap is inlap + pit → `is_race_stint = false`.
- `usable_for_degradation`: green ∧ ¬wear_reset ∧ race_stint ∧ wear_delta ≥ {WEAR_RESET_THRESHOLD}.
- SC laps are never green.

## Pace

Copied from `lap_feature`. No recomputation that could see L+1. Rolling/baseline NULL stay NULL.

## Fuel

No imputation. `recent_mean_consumed_kg` = mean of the last ≤ {FUEL_RECENT_WINDOW} green laps with non-NULL `fuel_consumed_kg` among **1..L**. If none, NULL.

## Data quality

Not a ML score. Two documented parts:

1. **Indicators** — booleans listed in `data_quality.indicators` (completeness of each channel, green/pit/SC/last-lap, outliers).
2. **Completeness ratio** — `present / {len(COMPLETENESS_FIELDS)}` over `COMPLETENESS_FIELDS` = {list(COMPLETENESS_FIELDS)}. A field counts only if it is not NULL.

Outlier thresholds (same as PHASE 2.1): peak lat G > {G_LAT_OUTLIER}, min long G < {G_LONG_OUTLIER}, damage delta < {DAMAGE_DROP}.

## Leakage

- Derived fuel mean uses only laps `<= L`.
- Pace numbers are PHASE 2 stored values (validated 0/401 vs L-and-earlier recompute).
- Exception unchanged from PHASE 1: `lap_time_ms` of L is official time taken from L+1’s first `last_lap_time`. Rolling of L uses that official time of L, not L+1’s own time.

## Tests

`python -m unittest discover -v` (see `tests/test_race_state.py`).

## Known limits

- State is not persisted (no `race_state` table; would need schema approval).
- No FastAPI route in this phase.
- Stint length is counted from the snapshots passed in; callers must supply the full car/session.
- Dual in+out flags stay as stored on `lap`.
- G-force / damage outliers are flagged, not clipped.

## Example (Montreal, lap 25)

```json
{example_json}
```
"""


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="PHASE 3 race state engine (read-only).")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--session-uid", type=int)
    g.add_argument("--all-races", action="store_true")
    p.add_argument("--lap", type=int, help="Emit a single lap (requires --session-uid).")
    p.add_argument("--write-report", action="store_true", help="Write Backend/PHASE_3_VALIDATION.md")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    snaps = snapshots_from_db(None if args.all_races else args.session_uid)
    if not snaps:
        logger.error("no snapshots loaded")
        return 1
    grouped = group_by_car(snaps)
    states: list[dict[str, Any]] = []
    for key in sorted(grouped):
        states.extend(build_race_states(grouped[key]))

    selected = states
    if args.lap is not None:
        selected = [s for s in states if s["lap"] == args.lap]
        if args.session_uid is not None:
            selected = [s for s in selected if s["session_uid"] == str(args.session_uid)]
        if not selected:
            logger.error("no state for lap %s", args.lap)
            return 1

    if args.lap is not None or not args.all_races:
        print(to_json(selected[0] if args.lap is not None else selected[-1]))
    else:
        logger.info("built %s race states for %s cars/sessions", len(states), len(grouped))

    if args.write_report:
        example = next(
            (s for s in states if s["track"] == "Montreal" and s["lap"] == 25),
            selected[0],
        )
        n_sessions = len({s["session_uid"] for s in states})
        path = find_backend_dir() / "PHASE_3_VALIDATION.md"
        path.write_text(
            render_phase3_report(example, len(states), n_sessions),
            encoding="utf-8",
        )
        logger.info("wrote %s", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
