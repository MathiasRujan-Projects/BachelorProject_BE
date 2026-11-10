# PHASE 3 — Race State Engine

Generated `2026-09-21 17:13 UTC`. Read-only over `lap` ⋈ `lap_feature`. No writes. No ML. No PHASE 4.

## Architecture

`telemetry/race_state.py` builds a JSON-serialisable snapshot per `(session_uid, vehicle_idx, lap_number)`.

```
lap + lap_feature  →  LapSnapshot  →  build_race_state(current, history<=L)
```

- No new tables. State is computed in process memory.
- `session_uid` is emitted as a **decimal string** (signed bigint is not safe in JSON Number).
- `schema_version`: `race_state_v1`.
- Future laps in `history` are ignored for derived aggregates. Pace fields are copied from stored PHASE 2 columns (already causal).

Corpus used for the example: **401** lap snapshots across **7** sessions.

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

- Wear reset plausible: `wear_delta_avg < -1.0` **and** `pit_this_lap`. Not degradation.
- Singleton pit stint: stint length = 1 **and** that lap is inlap + pit → `is_race_stint = false`.
- `usable_for_degradation`: green ∧ ¬wear_reset ∧ race_stint ∧ wear_delta ≥ -1.0.
- SC laps are never green.

## Pace

Copied from `lap_feature`. No recomputation that could see L+1. Rolling/baseline NULL stay NULL.

## Fuel

No imputation. `recent_mean_consumed_kg` = mean of the last ≤ 3 green laps with non-NULL `fuel_consumed_kg` among **1..L**. If none, NULL.

## Data quality

Not a ML score. Two documented parts:

1. **Indicators** — booleans listed in `data_quality.indicators` (completeness of each channel, green/pit/SC/last-lap, outliers).
2. **Completeness ratio** — `present / 13` over `COMPLETENESS_FIELDS` = ['lap_time_ms', 'compound_at_start', 'tyre_age_at_start', 'wear_avg_start', 'wear_avg_end', 'fuel_at_start_kg', 'fuel_at_end_kg', 'fuel_consumed_kg', 'stint_id', 'end_position', 'weather', 'track_temperature', 'air_temperature']. A field counts only if it is not NULL.

Outlier thresholds (same as PHASE 2.1): peak lat G > 8.0, min long G < -8.0, damage delta < -50.0.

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
{
  "conditions": {
    "air_temperature": 20,
    "track_temperature": 27,
    "weather": 1
  },
  "damage": {
    "any_tyre_damage_increase": true,
    "outlier": false,
    "total_damage_delta": 7.0
  },
  "data_quality": {
    "completeness": {
      "fields": [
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
        "air_temperature"
      ],
      "formula": "present / total over COMPLETENESS_FIELDS; NULL does not count as present",
      "present": 13,
      "present_fields": [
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
        "air_temperature"
      ],
      "ratio": 1.0,
      "total": 13
    },
    "g_force_outlier": false,
    "indicators": {
      "damage_outlier": false,
      "g_force_outlier": false,
      "has_fuel_consumed": true,
      "has_fuel_end": true,
      "has_fuel_start": true,
      "has_lap_time": true,
      "has_rolling_mean_3": true,
      "has_stint_baseline": true,
      "has_tyre_age": true,
      "has_tyre_compound": true,
      "has_wear_end": true,
      "has_wear_start": true,
      "is_green_lap": true,
      "is_inlap": false,
      "is_last_lap": false,
      "is_outlap": false,
      "is_pit_lap": false,
      "is_race_stint": true,
      "is_safety_car": false,
      "is_singleton_pit_stint": false,
      "is_usable_for_tyre_degradation": true,
      "wear_reset_plausible": false
    }
  },
  "events": {
    "had_safety_car": false,
    "is_inlap": false,
    "is_outlap": false,
    "max_sector_flag": 0,
    "pit_this_lap": false
  },
  "fuel": {
    "fuel_at_end_kg": 50.751,
    "fuel_at_start_kg": 51.804,
    "fuel_consumed_kg": 1.0530000000000044,
    "recent_mean_consumed_kg": 1.076666666666668,
    "recent_mean_n": 3,
    "recent_mean_rule": "mean of last <=3 green laps with non-NULL fuel_consumed among 1..L",
    "recent_mean_window": 3
  },
  "lap": 25,
  "pace": {
    "delta_previous_lap_ms": -1139,
    "is_green_lap": true,
    "lap_time_ms": 75510,
    "pace_delta_from_stint_baseline_ms": 247.0,
    "rolling_mean_3_lap_ms": 75810.33333333333,
    "rolling_mean_5_lap_ms": 75616.6,
    "rolling_median_3_lap_ms": 75510.0
  },
  "position": {
    "end": 1,
    "gained": 0,
    "start": 1
  },
  "schema_version": "race_state_v1",
  "session_uid": "6150552979700733157",
  "taxonomy": {
    "BASELINE_RELATIVE": [
      "pace.pace_delta_from_stint_baseline_ms"
    ],
    "DERIVED": [
      "tyres.wear_delta_avg",
      "tyres.wear_reset_plausible",
      "tyres.is_race_stint",
      "tyres.usable_for_degradation",
      "pace.is_green_lap",
      "fuel.fuel_consumed_kg",
      "fuel.recent_mean_consumed_kg",
      "data_quality.*"
    ],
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
      "damage.total_damage_delta"
    ],
    "PREDICTED": []
  },
  "track": "Montreal",
  "tyres": {
    "compound": 16,
    "compound_name": "C5",
    "is_race_stint": true,
    "lap_in_stint": 9,
    "stint_id": 3,
    "stint_length_laps": 9,
    "tyre_age_at_start": 8,
    "usable_for_degradation": true,
    "wear_avg_end": 14.9295,
    "wear_avg_start": 13.1235,
    "wear_delta_avg": 1.806000000000001,
    "wear_reset_plausible": false
  },
  "vehicle_idx": 21
}
```
