# PHASE 2.1 — Feature Validation & Baselines

Generated `2026-09-21 17:02 UTC`. Read-only over `lap` ⋈ `lap_feature` (7 sessions, 401 laps).
No predictions. No writes to `lap` / `lap_feature`. No PHASE 3.

## 1. Global summary

- Rows: **401** feature rows, **7** sessions, 1:1 with `lap`.
- Findings: **0 errors**, **30 outliers**, **30 expected-pattern notes**.
- Leakage recomputes (must be 0 mismatches): `{'delta_previous': 0, 'rolling_mean_3': 0, 'rolling_median_3': 0, 'rolling_mean_5': 0, 'stint_baseline': 0, 'n': 401}`.
- Green laps used for descriptive baselines: **349** (timed, not outlap/inlap/pit/SC).

Classification of stored columns: OBSERVED / DERIVED / BASELINE_RELATIVE as in PHASE 2.
The baselines in §5 are **DESCRIPTIVE** statistics of those columns, not model outputs.

## 2. Per-session results

### Jeddah

- session_uid: `-1614456595997852986`
- laps: **50** (timed 49, last-lap NULL expected)
- lap_time_ms min / median / max: 1:33.008 / 1:37.666 / 1:58.579
- delta_previous_lap_ms min / median / max: -25571 / 185 / 16104
- wear_delta min / median / max: -44.35 / 2.04 / 3.66 %
- fuel_consumed_kg min / median / max: 1.434 / 1.487 / 1.540
- ERS deployed J median: 6550212
- ERS harvested J median: 6402221
- G-force peak lat / min long: 17.73 / -7.82
- damage_delta min / max: -204 / 30
- positions_gained min / max: -17 / 5
- pit_this_lap: 6 · SC: 0 · outlap: 3 · inlap: 6
- stints: 7 (max stint_id=7)
- compounds: C4=35, C5=15
- leakage mismatches (stored vs recompute on L and earlier): {'delta_previous': 0, 'rolling_mean_3': 0, 'rolling_median_3': 0, 'rolling_mean_5': 0, 'stint_baseline': 0, 'n': 50}

NULL rates (%):

| feature | NULL % | expected empty? |
|---|---:|:---|
| `lap_time_ms` | 2.00 | yes |
| `delta_previous_lap_ms` | 4.00 | yes |
| `rolling_mean_3_lap_ms` | 6.00 | yes |
| `rolling_mean_5_lap_ms` | 10.00 | yes |
| `pace_delta_from_stint_baseline_ms` | 22.00 | yes |
| `tyre_wear_delta_avg` | 0.00 | no |
| `fuel_consumed_kg` | 0.00 | no |
| `fuel_at_end_kg` | 0.00 | no |
| `ers_deployed_total_j` | 2.00 | yes |
| `ers_harvested_total_j` | 4.00 | yes |
| `avg_g_force_lat` | 0.00 | no |
| `total_damage_delta` | 0.00 | no |
| `positions_gained` | 0.00 | no |
| `pit_this_lap` | 0.00 | no |
| `had_safety_car` | 0.00 | no |
| `stint_id` | 0.00 | no |
| `compound_at_start` | 0.00 | no |
| `tyre_age_at_start` | 0.00 | no |
| `weather` | 0.00 | no |

### Melbourne

- session_uid: `-4715357987510556745`
- laps: **58** (timed 57, last-lap NULL expected)
- lap_time_ms min / median / max: 1:22.544 / 1:24.773 / 1:41.844
- delta_previous_lap_ms min / median / max: -13747 / -223 / 15868
- wear_delta min / median / max: -44.38 / 1.33 / 1.75 %
- fuel_consumed_kg min / median / max: 1.258 / 1.300 / 1.432
- ERS deployed J median: 6077805
- ERS harvested J median: 6032138
- G-force peak lat / min long: 12.94 / -7.78
- damage_delta min / max: -175 / 7
- positions_gained min / max: 0 / 11
- pit_this_lap: 2 · SC: 0 · outlap: 1 · inlap: 2
- stints: 3 (max stint_id=3)
- compounds: C4=30, C3=28
- leakage mismatches (stored vs recompute on L and earlier): {'delta_previous': 0, 'rolling_mean_3': 0, 'rolling_median_3': 0, 'rolling_mean_5': 0, 'stint_baseline': 0, 'n': 58}

NULL rates (%):

| feature | NULL % | expected empty? |
|---|---:|:---|
| `lap_time_ms` | 1.72 | yes |
| `delta_previous_lap_ms` | 3.45 | yes |
| `rolling_mean_3_lap_ms` | 5.17 | yes |
| `rolling_mean_5_lap_ms` | 8.62 | yes |
| `pace_delta_from_stint_baseline_ms` | 8.62 | yes |
| `tyre_wear_delta_avg` | 0.00 | no |
| `fuel_consumed_kg` | 0.00 | no |
| `fuel_at_end_kg` | 0.00 | no |
| `ers_deployed_total_j` | 3.45 | yes |
| `ers_harvested_total_j` | 3.45 | yes |
| `avg_g_force_lat` | 0.00 | no |
| `total_damage_delta` | 0.00 | no |
| `positions_gained` | 0.00 | no |
| `pit_this_lap` | 0.00 | no |
| `had_safety_car` | 0.00 | no |
| `stint_id` | 0.00 | no |
| `compound_at_start` | 0.00 | no |
| `tyre_age_at_start` | 0.00 | no |
| `weather` | 0.00 | no |

### Miami

- session_uid: `7953282041055238750`
- laps: **57** (timed 56, last-lap NULL expected)
- lap_time_ms min / median / max: 1:31.177 / 1:33.253 / 2:19.091
- delta_previous_lap_ms min / median / max: -47717 / 334 / 27461
- wear_delta min / median / max: -36.12 / 1.68 / 3.03 %
- fuel_consumed_kg min / median / max: 0.915 / 1.246 / 1.297
- ERS deployed J median: 6305327
- ERS harvested J median: 6401382
- G-force peak lat / min long: 25.44 / -4.63
- damage_delta min / max: -142 / 13
- positions_gained min / max: -2 / 5
- pit_this_lap: 4 · SC: 4 · outlap: 2 · inlap: 4
- stints: 3 (max stint_id=3)
- compounds: C5=10, C4=47
- leakage mismatches (stored vs recompute on L and earlier): {'delta_previous': 0, 'rolling_mean_3': 0, 'rolling_median_3': 0, 'rolling_mean_5': 0, 'stint_baseline': 0, 'n': 57}

NULL rates (%):

| feature | NULL % | expected empty? |
|---|---:|:---|
| `lap_time_ms` | 1.75 | yes |
| `delta_previous_lap_ms` | 3.51 | yes |
| `rolling_mean_3_lap_ms` | 5.26 | yes |
| `rolling_mean_5_lap_ms` | 8.77 | yes |
| `pace_delta_from_stint_baseline_ms` | 10.53 | yes |
| `tyre_wear_delta_avg` | 0.00 | no |
| `fuel_consumed_kg` | 0.00 | no |
| `fuel_at_end_kg` | 0.00 | no |
| `ers_deployed_total_j` | 5.26 | yes |
| `ers_harvested_total_j` | 7.02 | yes |
| `avg_g_force_lat` | 0.00 | no |
| `total_damage_delta` | 0.00 | no |
| `positions_gained` | 0.00 | no |
| `pit_this_lap` | 0.00 | no |
| `had_safety_car` | 0.00 | no |
| `stint_id` | 0.00 | no |
| `compound_at_start` | 0.00 | no |
| `tyre_age_at_start` | 0.00 | no |
| `weather` | 0.00 | no |

### Montreal

- session_uid: `6150552979700733157`
- laps: **70** (timed 69, last-lap NULL expected)
- lap_time_ms min / median / max: 1:13.967 / 1:15.524 / 1:34.890
- delta_previous_lap_ms min / median / max: -18890 / 108 / 18012
- wear_delta min / median / max: -26.20 / 1.12 / 2.10 %
- fuel_consumed_kg min / median / max: 0.934 / 1.062 / 1.151
- ERS deployed J median: 6001327
- ERS harvested J median: 5948737
- G-force peak lat / min long: 4.87 / -6.60
- damage_delta min / max: -103 / 9
- positions_gained min / max: -3 / 5
- pit_this_lap: 6 · SC: 0 · outlap: 3 · inlap: 6
- stints: 7 (max stint_id=7)
- compounds: C5=32, C4=38
- leakage mismatches (stored vs recompute on L and earlier): {'delta_previous': 0, 'rolling_mean_3': 0, 'rolling_median_3': 0, 'rolling_mean_5': 0, 'stint_baseline': 0, 'n': 70}

NULL rates (%):

| feature | NULL % | expected empty? |
|---|---:|:---|
| `lap_time_ms` | 1.43 | yes |
| `delta_previous_lap_ms` | 2.86 | yes |
| `rolling_mean_3_lap_ms` | 4.29 | yes |
| `rolling_mean_5_lap_ms` | 7.14 | yes |
| `pace_delta_from_stint_baseline_ms` | 15.71 | yes |
| `tyre_wear_delta_avg` | 0.00 | no |
| `fuel_consumed_kg` | 0.00 | no |
| `fuel_at_end_kg` | 0.00 | no |
| `ers_deployed_total_j` | 8.57 | yes |
| `ers_harvested_total_j` | 8.57 | yes |
| `avg_g_force_lat` | 0.00 | no |
| `total_damage_delta` | 0.00 | no |
| `positions_gained` | 0.00 | no |
| `pit_this_lap` | 0.00 | no |
| `had_safety_car` | 0.00 | no |
| `stint_id` | 0.00 | no |
| `compound_at_start` | 0.00 | no |
| `tyre_age_at_start` | 0.00 | no |
| `weather` | 0.00 | no |

### Sakhir (Bahrain)

- session_uid: `6954570820955283546`
- laps: **57** (timed 56, last-lap NULL expected)
- lap_time_ms min / median / max: 1:32.554 / 1:34.240 / 1:55.069
- delta_previous_lap_ms min / median / max: -21472 / 75 / 17755
- wear_delta min / median / max: -39.06 / 2.00 / 2.48 %
- fuel_consumed_kg min / median / max: 1.282 / 1.328 / 1.400
- ERS deployed J median: 7444720
- ERS harvested J median: 7401382
- G-force peak lat / min long: 4.24 / -15.01
- damage_delta min / max: -156 / 12
- positions_gained min / max: -3 / 4
- pit_this_lap: 4 · SC: 0 · outlap: 2 · inlap: 4
- stints: 5 (max stint_id=5)
- compounds: C3=38, C2=19
- leakage mismatches (stored vs recompute on L and earlier): {'delta_previous': 0, 'rolling_mean_3': 0, 'rolling_median_3': 0, 'rolling_mean_5': 0, 'stint_baseline': 0, 'n': 57}

NULL rates (%):

| feature | NULL % | expected empty? |
|---|---:|:---|
| `lap_time_ms` | 1.75 | yes |
| `delta_previous_lap_ms` | 3.51 | yes |
| `rolling_mean_3_lap_ms` | 5.26 | yes |
| `rolling_mean_5_lap_ms` | 8.77 | yes |
| `pace_delta_from_stint_baseline_ms` | 14.04 | yes |
| `tyre_wear_delta_avg` | 0.00 | no |
| `fuel_consumed_kg` | 0.00 | no |
| `fuel_at_end_kg` | 0.00 | no |
| `ers_deployed_total_j` | 1.75 | yes |
| `ers_harvested_total_j` | 1.75 | yes |
| `avg_g_force_lat` | 0.00 | no |
| `total_damage_delta` | 0.00 | no |
| `positions_gained` | 0.00 | no |
| `pit_this_lap` | 0.00 | no |
| `had_safety_car` | 0.00 | no |
| `stint_id` | 0.00 | no |
| `compound_at_start` | 0.00 | no |
| `tyre_age_at_start` | 0.00 | no |
| `weather` | 0.00 | no |

### Shanghai

- session_uid: `-4697599036954504297`
- laps: **56** (timed 55, last-lap NULL expected)
- lap_time_ms min / median / max: 1:36.542 / 1:39.603 / 2:25.986
- delta_previous_lap_ms min / median / max: -47412 / 410 / 28888
- wear_delta min / median / max: -37.23 / 1.74 / 2.75 %
- fuel_consumed_kg min / median / max: 0.874 / 1.241 / 1.356
- ERS deployed J median: 8494963
- ERS harvested J median: 8501169
- G-force peak lat / min long: 4.15 / -13.11
- damage_delta min / max: -148 / 11
- positions_gained min / max: -2 / 2
- pit_this_lap: 6 · SC: 4 · outlap: 3 · inlap: 6
- stints: 7 (max stint_id=7)
- compounds: C3=34, C4=18, Intermediate=4
- leakage mismatches (stored vs recompute on L and earlier): {'delta_previous': 0, 'rolling_mean_3': 0, 'rolling_median_3': 0, 'rolling_mean_5': 0, 'stint_baseline': 0, 'n': 56}

NULL rates (%):

| feature | NULL % | expected empty? |
|---|---:|:---|
| `lap_time_ms` | 1.79 | yes |
| `delta_previous_lap_ms` | 3.57 | yes |
| `rolling_mean_3_lap_ms` | 5.36 | yes |
| `rolling_mean_5_lap_ms` | 8.93 | yes |
| `pace_delta_from_stint_baseline_ms` | 19.64 | yes |
| `tyre_wear_delta_avg` | 0.00 | no |
| `fuel_consumed_kg` | 0.00 | no |
| `fuel_at_end_kg` | 0.00 | no |
| `ers_deployed_total_j` | 5.36 | yes |
| `ers_harvested_total_j` | 5.36 | yes |
| `avg_g_force_lat` | 0.00 | no |
| `total_damage_delta` | 0.00 | no |
| `positions_gained` | 0.00 | no |
| `pit_this_lap` | 0.00 | no |
| `had_safety_car` | 0.00 | no |
| `stint_id` | 0.00 | no |
| `compound_at_start` | 0.00 | no |
| `tyre_age_at_start` | 0.00 | no |
| `weather` | 0.00 | no |

### Suzuka

- session_uid: `2370231410238204587`
- laps: **53** (timed 52, last-lap NULL expected)
- lap_time_ms min / median / max: 1:32.917 / 1:35.829 / 1:59.661
- delta_previous_lap_ms min / median / max: -26744 / 127 / 20165
- wear_delta min / median / max: -41.06 / 1.94 / 2.46 %
- fuel_consumed_kg min / median / max: 1.310 / 1.398 / 1.461
- ERS deployed J median: 7662358
- ERS harvested J median: 7498356
- G-force peak lat / min long: 4.39 / -13.28
- damage_delta min / max: -163 / 41
- positions_gained min / max: -17 / 6
- pit_this_lap: 4 · SC: 0 · outlap: 2 · inlap: 4
- stints: 5 (max stint_id=5)
- compounds: C3=33, C2=20
- leakage mismatches (stored vs recompute on L and earlier): {'delta_previous': 0, 'rolling_mean_3': 0, 'rolling_median_3': 0, 'rolling_mean_5': 0, 'stint_baseline': 0, 'n': 53}

NULL rates (%):

| feature | NULL % | expected empty? |
|---|---:|:---|
| `lap_time_ms` | 1.89 | yes |
| `delta_previous_lap_ms` | 3.77 | yes |
| `rolling_mean_3_lap_ms` | 5.66 | yes |
| `rolling_mean_5_lap_ms` | 9.43 | yes |
| `pace_delta_from_stint_baseline_ms` | 15.09 | yes |
| `tyre_wear_delta_avg` | 0.00 | no |
| `fuel_consumed_kg` | 0.00 | no |
| `fuel_at_end_kg` | 0.00 | no |
| `ers_deployed_total_j` | 1.89 | yes |
| `ers_harvested_total_j` | 1.89 | yes |
| `avg_g_force_lat` | 0.00 | no |
| `total_damage_delta` | 0.00 | no |
| `positions_gained` | 0.00 | no |
| `pit_this_lap` | 0.00 | no |
| `had_safety_car` | 0.00 | no |
| `stint_id` | 0.00 | no |
| `compound_at_start` | 0.00 | no |
| `tyre_age_at_start` | 0.00 | no |
| `weather` | 0.00 | no |

## 3. Anomalies

Values are **not** auto-corrected. `expected` = explained by PHASE 1/2 rules.

### Errors (0)

None.

### Outliers (30)

- `G_LAT_OUTLIER` Jeddah lap 11: max_g_force_lat=9.86
- `DAMAGE_LARGE_DROP` Jeddah lap 11: total_damage_delta=-110.0
- `G_LAT_OUTLIER` Jeddah lap 23: max_g_force_lat=16.92
- `G_LAT_OUTLIER` Jeddah lap 29: max_g_force_lat=17.73
- `G_LAT_OUTLIER` Jeddah lap 35: max_g_force_lat=12.39
- `DAMAGE_LARGE_DROP` Jeddah lap 35: total_damage_delta=-139.0
- `G_LAT_OUTLIER` Jeddah lap 38: max_g_force_lat=10.70
- `G_LAT_OUTLIER` Jeddah lap 46: max_g_force_lat=8.24
- `DAMAGE_LARGE_DROP` Jeddah lap 47: total_damage_delta=-204.0
- `G_LAT_OUTLIER` Melbourne lap 21: max_g_force_lat=11.03
- `DAMAGE_LARGE_DROP` Melbourne lap 30: total_damage_delta=-175.0
- `G_LAT_OUTLIER` Melbourne lap 57: max_g_force_lat=12.94
- `DAMAGE_LARGE_DROP` Miami lap 10: total_damage_delta=-96.0
- `DAMAGE_LARGE_DROP` Miami lap 33: total_damage_delta=-142.0
- `G_LAT_OUTLIER` Miami lap 44: max_g_force_lat=25.44
- `DAMAGE_LARGE_DROP` Montreal lap 16: total_damage_delta=-103.0
- `DAMAGE_LARGE_DROP` Montreal lap 32: total_damage_delta=-99.0
- `DAMAGE_LARGE_DROP` Montreal lap 52: total_damage_delta=-81.0
- `DAMAGE_LARGE_DROP` Sakhir (Bahrain) lap 19: total_damage_delta=-156.0
- `DAMAGE_LARGE_DROP` Sakhir (Bahrain) lap 38: total_damage_delta=-151.0
- `G_LONG_OUTLIER` Sakhir (Bahrain) lap 52: min_g_force_long=-15.01
- `DAMAGE_LARGE_DROP` Shanghai lap 17: total_damage_delta=-101.0
- `DAMAGE_LARGE_DROP` Shanghai lap 35: total_damage_delta=-148.0
- `G_LONG_OUTLIER` Shanghai lap 37: min_g_force_long=-11.66
- `G_LONG_OUTLIER` Shanghai lap 43: min_g_force_long=-13.11
- `DAMAGE_LARGE_DROP` Shanghai lap 52: total_damage_delta=-98.0
- `G_LONG_OUTLIER` Suzuka lap 3: min_g_force_long=-13.28
- `G_LONG_OUTLIER` Suzuka lap 12: min_g_force_long=-12.34
- `DAMAGE_LARGE_DROP` Suzuka lap 21: total_damage_delta=-163.0
- `DAMAGE_LARGE_DROP` Suzuka lap 41: total_damage_delta=-163.0

### Expected patterns (30)

- `PIT_WEAR_RESET` Jeddah lap 11: wear_delta=-19.34 on pit lap (old→new set)
- `PIT_WEAR_RESET` Jeddah lap 35: wear_delta=-44.35 on pit lap (old→new set)
- `PIT_WEAR_RESET` Jeddah lap 47: wear_delta=-36.73 on pit lap (old→new set)
- `SINGLETON_PIT_STINT` Jeddah lap 11: stint_id=2 is a 1-lap pit inlap (PHASE 2 pit-count rule)
- `SINGLETON_PIT_STINT` Jeddah lap 35: stint_id=4 is a 1-lap pit inlap (PHASE 2 pit-count rule)
- `SINGLETON_PIT_STINT` Jeddah lap 47: stint_id=6 is a 1-lap pit inlap (PHASE 2 pit-count rule)
- `PIT_WEAR_RESET` Melbourne lap 30: wear_delta=-44.38 on pit lap (old→new set)
- `SINGLETON_PIT_STINT` Melbourne lap 30: stint_id=2 is a 1-lap pit inlap (PHASE 2 pit-count rule)
- `PIT_WEAR_RESET` Miami lap 10: wear_delta=-24.69 on pit lap (old→new set)
- `PIT_WEAR_RESET` Miami lap 33: wear_delta=-36.12 on pit lap (old→new set)
- `PIT_WEAR_RESET` Montreal lap 16: wear_delta=-26.20 on pit lap (old→new set)
- `PIT_WEAR_RESET` Montreal lap 32: wear_delta=-25.21 on pit lap (old→new set)
- `PIT_WEAR_RESET` Montreal lap 52: wear_delta=-20.63 on pit lap (old→new set)
- `SINGLETON_PIT_STINT` Montreal lap 16: stint_id=2 is a 1-lap pit inlap (PHASE 2 pit-count rule)
- `SINGLETON_PIT_STINT` Montreal lap 32: stint_id=4 is a 1-lap pit inlap (PHASE 2 pit-count rule)
- `SINGLETON_PIT_STINT` Montreal lap 52: stint_id=6 is a 1-lap pit inlap (PHASE 2 pit-count rule)
- `PIT_WEAR_RESET` Sakhir (Bahrain) lap 19: wear_delta=-39.06 on pit lap (old→new set)
- `PIT_WEAR_RESET` Sakhir (Bahrain) lap 38: wear_delta=-37.68 on pit lap (old→new set)
- `SINGLETON_PIT_STINT` Sakhir (Bahrain) lap 19: stint_id=2 is a 1-lap pit inlap (PHASE 2 pit-count rule)
- `SINGLETON_PIT_STINT` Sakhir (Bahrain) lap 38: stint_id=4 is a 1-lap pit inlap (PHASE 2 pit-count rule)
- `PIT_WEAR_RESET` Shanghai lap 17: wear_delta=-25.36 on pit lap (old→new set)
- `PIT_WEAR_RESET` Shanghai lap 35: wear_delta=-37.23 on pit lap (old→new set)
- `PIT_WEAR_RESET` Shanghai lap 52: wear_delta=-24.27 on pit lap (old→new set)
- `SINGLETON_PIT_STINT` Shanghai lap 17: stint_id=2 is a 1-lap pit inlap (PHASE 2 pit-count rule)
- `SINGLETON_PIT_STINT` Shanghai lap 35: stint_id=4 is a 1-lap pit inlap (PHASE 2 pit-count rule)
- `SINGLETON_PIT_STINT` Shanghai lap 52: stint_id=6 is a 1-lap pit inlap (PHASE 2 pit-count rule)
- `PIT_WEAR_RESET` Suzuka lap 21: wear_delta=-41.06 on pit lap (old→new set)
- `PIT_WEAR_RESET` Suzuka lap 41: wear_delta=-28.68 on pit lap (old→new set)
- `SINGLETON_PIT_STINT` Suzuka lap 21: stint_id=2 is a 1-lap pit inlap (PHASE 2 pit-count rule)
- `SINGLETON_PIT_STINT` Suzuka lap 41: stint_id=4 is a 1-lap pit inlap (PHASE 2 pit-count rule)

## 4. NULL analysis

| feature | global NULL % | expected? | reason |
|---|---:|:---|---|
| `lap_time_ms` | 1.75 | yes | last lap of each race: no L+1 `last_lap_time` |
| `delta_previous_lap_ms` | 3.49 | yes | lap 1 + any NULL pair |
| `rolling_mean_3_lap_ms` | 5.24 | yes | needs 3 consecutive times ending at L |
| `rolling_mean_5_lap_ms` | 8.73 | yes | needs 5 consecutive times |
| `pace_delta_from_stint_baseline_ms` | 14.96 | yes | no eligible prior green-ish laps in stint |
| `ers_deployed_total_j` | 4.24 | yes | counter not monotonic in window (often lap 1 / last / pit) |
| `tyre_wear_delta_avg` | 0.00 | no | 0 observed |
| `fuel_consumed_kg` | 0.00 | no | 0 observed |
| `stint_id` / `weather` / G / damage | 0 | no | fully populated |

Unexpected NULL = a column marked `expected? no` with rate > 0. None found for wear/fuel/stint/weather.

## 5. Baseline analysis (DESCRIPTIVE)

Not predictions. Green-lap filter: timed ∧ ¬outlap ∧ ¬inlap ∧ ¬pit_this_lap ∧ ¬had_safety_car.
Pit-lap wear resets are excluded from degradation means (`wear_delta > -1`).

### 5.1 Pace per stint (DESCRIPTIVE mean/median of green laps)

| track | stint | compound | n | mean | median | mean wear % |
|---|---:|---|---:|---|---|---:|
| Jeddah | 1 | C4 | 9 | 1:37.356 | 1:37.444 | 2.098 |
| Jeddah | 3 | C4 | 21 | 1:37.665 | 1:37.868 | 1.972 |
| Jeddah | 5 | C5 | 9 | 1:37.105 | 1:37.483 | 3.302 |
| Jeddah | 7 | C5 | 1 | 1:35.537 | 1:35.537 | 2.654 |
| Melbourne | 1 | C4 | 29 | 1:25.548 | 1:25.451 | 1.530 |
| Melbourne | 3 | C3 | 26 | 1:23.909 | 1:23.787 | 1.127 |
| Miami | 1 | C5 | 9 | 1:33.940 | 1:33.571 | 2.742 |
| Miami | 2 | C4 | 19 | 1:33.907 | 1:34.321 | 1.761 |
| Miami | 3 | C4 | 22 | 1:32.587 | 1:32.681 | 1.606 |
| Montreal | 1 | C5 | 15 | 1:16.791 | 1:16.345 | 1.746 |
| Montreal | 3 | C5 | 14 | 1:15.722 | 1:15.993 | 1.701 |
| Montreal | 5 | C4 | 18 | 1:15.293 | 1:15.401 | 1.091 |
| Montreal | 7 | C4 | 16 | 1:14.777 | 1:14.862 | 1.032 |
| Sakhir (Bahrain) | 1 | C3 | 17 | 1:34.964 | 1:34.900 | 2.282 |
| Sakhir (Bahrain) | 3 | C3 | 16 | 1:34.136 | 1:34.207 | 2.053 |
| Sakhir (Bahrain) | 5 | C2 | 17 | 1:33.550 | 1:33.549 | 1.530 |
| Shanghai | 1 | C3 | 15 | 1:39.510 | 1:39.661 | 1.742 |
| Shanghai | 3 | C4 | 14 | 1:38.938 | 1:39.329 | 2.427 |
| Shanghai | 5 | C3 | 14 | 1:39.237 | 1:38.170 | 1.617 |
| Shanghai | 7 | Intermediate | 2 | 1:50.764 | 1:50.764 | 1.992 |
| Suzuka | 1 | C3 | 19 | 1:36.717 | 1:36.653 | 2.121 |
| Suzuka | 3 | C2 | 17 | 1:35.482 | 1:35.184 | 1.534 |
| Suzuka | 5 | C3 | 10 | 1:34.939 | 1:35.129 | 1.940 |

### 5.2 Wear per compound on green laps (OBSERVED mean of DERIVED `tyre_wear_delta_avg`)

| compound | n | mean % | median % |
|---|---:|---:|---:|
| C2 | 34 | 1.532 | 1.540 |
| C3 | 117 | 1.790 | 1.879 |
| C4 | 148 | 1.646 | 1.626 |
| C5 | 48 | 2.230 | 1.812 |
| Intermediate | 2 | 1.992 | 1.992 |

### 5.3 Fuel per green lap (OBSERVED `fuel_consumed_kg`)

| track | n | mean kg | median kg |
|---|---:|---:|---:|
| Jeddah | 40 | 1.489 | 1.488 |
| Melbourne | 55 | 1.302 | 1.300 |
| Miami | 50 | 1.251 | 1.254 |
| Montreal | 63 | 1.062 | 1.062 |
| Sakhir (Bahrain) | 50 | 1.327 | 1.328 |
| Shanghai | 45 | 1.249 | 1.243 |
| Suzuka | 46 | 1.401 | 1.402 |

### 5.4 Pit time-loss vs session green median (DESCRIPTIVE)

`loss_ms = pit_lap_time − median(green laps of that race)`. SC-overlapping pits are labelled.

| track | lap | pit lap | green median | loss | SC |
|---|---:|---|---|---|:---|
| Jeddah | 10 | 1:41.530 | 1:37.647 | 3.88s | False |
| Jeddah | 11 | 1:57.422 | 1:37.647 | 19.77s | False |
| Jeddah | 34 | 1:40.182 | 1:37.647 | 2.53s | False |
| Jeddah | 35 | 1:51.546 | 1:37.647 | 13.90s | False |
| Jeddah | 46 | 1:42.475 | 1:37.647 | 4.83s | False |
| Jeddah | 47 | 1:58.579 | 1:37.647 | 20.93s | False |
| Melbourne | 30 | 1:41.844 | 1:24.765 | 17.08s | False |
| Melbourne | 31 | 1:28.097 | 1:24.765 | 3.33s | False |
| Miami | 10 | 2:02.270 | 1:33.106 | 29.16s | True |
| Miami | 11 | 2:11.339 | 1:33.106 | 38.23s | True |
| Miami | 33 | 1:43.108 | 1:33.106 | 10.00s | False |
| Miami | 34 | 1:41.306 | 1:33.106 | 8.20s | False |
| Montreal | 16 | 1:34.890 | 1:15.413 | 19.48s | False |
| Montreal | 17 | 1:16.000 | 1:15.413 | 0.59s | False |
| Montreal | 32 | 1:32.833 | 1:15.413 | 17.42s | False |
| Montreal | 33 | 1:15.582 | 1:15.413 | 0.17s | False |
| Montreal | 52 | 1:32.443 | 1:15.413 | 17.03s | False |
| Montreal | 53 | 1:14.490 | 1:15.413 | -0.92s | False |
| Sakhir (Bahrain) | 18 | 1:37.955 | 1:34.105 | 3.85s | False |
| Sakhir (Bahrain) | 19 | 1:55.069 | 1:34.105 | 20.96s | False |
| Sakhir (Bahrain) | 37 | 1:37.120 | 1:34.105 | 3.02s | False |
| Sakhir (Bahrain) | 38 | 1:54.875 | 1:34.105 | 20.77s | False |
| Shanghai | 16 | 2:08.605 | 1:39.303 | 29.30s | True |
| Shanghai | 17 | 2:12.981 | 1:39.303 | 33.68s | True |
| Shanghai | 34 | 1:45.837 | 1:39.303 | 6.53s | False |
| Shanghai | 35 | 1:55.652 | 1:39.303 | 16.35s | False |
| Shanghai | 51 | 1:55.385 | 1:39.303 | 16.08s | False |
| Shanghai | 52 | 2:05.503 | 1:39.303 | 26.20s | False |
| Suzuka | 20 | 1:38.742 | 1:35.752 | 2.99s | False |
| Suzuka | 21 | 1:55.992 | 1:35.752 | 20.24s | False |
| Suzuka | 40 | 1:39.496 | 1:35.752 | 3.74s | False |
| Suzuka | 41 | 1:59.661 | 1:35.752 | 23.91s | False |

### 5.5 Pace vs tyre age (DESCRIPTIVE, green laps, n≥3)

| tyre_age_at_start | n | mean lap |
|---:|---:|---|
| 0 | 7 | 1:34.776 |
| 1 | 12 | 1:26.396 |
| 2 | 21 | 1:30.871 |
| 3 | 22 | 1:31.439 |
| 4 | 21 | 1:30.419 |
| 5 | 21 | 1:30.414 |
| 6 | 21 | 1:30.583 |
| 7 | 21 | 1:30.728 |
| 8 | 21 | 1:31.043 |
| 9 | 19 | 1:30.529 |
| 10 | 19 | 1:30.636 |
| 11 | 18 | 1:30.472 |
| 12 | 17 | 1:30.121 |
| 13 | 17 | 1:30.742 |
| 14 | 17 | 1:30.525 |
| 15 | 14 | 1:31.966 |
| 16 | 13 | 1:31.016 |
| 17 | 10 | 1:31.355 |
| 18 | 9 | 1:30.859 |
| 19 | 5 | 1:31.099 |
| 20 | 5 | 1:31.083 |
| 21 | 5 | 1:30.796 |
| 22 | 4 | 1:30.156 |

### 5.6 Pace vs lap_in_stint (DESCRIPTIVE, green laps, n≥3)

| lap_in_stint | n | mean lap |
|---:|---:|---|
| 1 | 7 | 1:34.776 |
| 2 | 21 | 1:30.755 |
| 3 | 21 | 1:31.305 |
| 4 | 21 | 1:30.408 |
| 5 | 21 | 1:30.618 |
| 6 | 21 | 1:30.217 |
| 7 | 21 | 1:30.793 |
| 8 | 21 | 1:30.641 |
| 9 | 21 | 1:31.239 |
| 10 | 19 | 1:30.417 |
| 11 | 18 | 1:30.529 |
| 12 | 17 | 1:29.953 |
| 13 | 17 | 1:30.603 |
| 14 | 17 | 1:30.805 |
| 15 | 17 | 1:30.599 |
| 16 | 13 | 1:30.800 |
| 17 | 12 | 1:30.424 |
| 18 | 9 | 1:30.907 |
| 19 | 7 | 1:29.685 |
| 20 | 5 | 1:31.212 |
| 21 | 5 | 1:30.718 |
| 22 | 5 | 1:31.039 |
| 23 | 3 | 1:27.602 |

### 5.7 Safety car vs green pace (DESCRIPTIVE, sessions with SC laps)

| track | n SC | mean SC | n green | mean green | delta |
|---|---:|---|---:|---|---|
| Miami | 4 | 2:01.019 | 50 | 1:33.332 | 27.69s |
| Shanghai | 4 | 2:15.425 | 45 | 1:39.747 | 35.68s |

## 6. Leakage checks

Recompute of PHASE 2 pace formulas using only `lap_time_ms` of **L and earlier**
plus stored `stint_id` / out-in flags. Stored columns must match (ε = 1e-3 ms).

- `delta_previous_lap_ms` mismatches: **0**
- `rolling_mean_3_lap_ms` mismatches: **0**
- `rolling_median_3_lap_ms` mismatches: **0**
- `rolling_mean_5_lap_ms` mismatches: **0**
- `pace_delta_from_stint_baseline_ms` mismatches: **0**
- rolling_3/5 NULL for every `lap_number < 3` / `< 5`: enforced by `classify_row`.

### Window sampling (fuel, wear, pit, SC, G-force)

These are aggregated on `[session_time_start, session_time_end]` of lap L
(tie-break `id`). They do **not** read lap L+1 windows.

### Documented exception

`lap.lap_time_ms` for lap L is PHASE 1 OBSERVED from the first `race_state.last_lap_time > 500`
on **lap_number = L+1**. That is the official time of L, available only after L completes.
Rolling/baseline then use that official time of L, never the official time of L+1.
Weather uses `session_condition.session_time ≤ midpoint(L)` (past or during L, not after `t_end` of a later lap).

## 7. Conclusions

- Feature table is complete (401/401), FK-aligned, idempotent, and pace columns are causally consistent with L-and-earlier.
- Large **negative wear_delta** occurs only on `pit_this_lap` (tyre set change inside the window). Filter these before any degradation work.
- **1-lap stints** are the pit inlap where `num_pit_stops` increases; the following outlap opens the next stint on age drop. This matches approved PHASE 2 rule B.
- ERS NULL on some lap 1 / last / pit laps is the monotonic-counter guard, not missing telemetry.
- Peak lateral G above ~8 and large negative `total_damage_delta` are game-tick outliers; keep as OBSERVED, do not use unfiltered as labels.
- `any_tyre_damage_increase` is true on almost every lap → weak signal.

## 8. Issues to resolve BEFORE PHASE 3

No schema change is required for these; they are **usage rules** (or optional later heuristic changes that need approval):

1. **Do not treat pit-lap `tyre_wear_delta_avg` as degradation** (resets of −20% to −44%). Use green laps only.
2. **Do not treat 1-lap pit stints as race stints** when aggregating pace/wear per stint.
3. **Inlap can reset wear before `stint_id` increments** (age-at-start still old). For wear models, exclude `pit_this_lap` / `is_inlap`, not only `lap_in_stint == 1`.
4. **ERS last−first is NULL when the UDP counter dips** — expected; do not impute.
5. **Cap or winsorize G-force / damage** before using them as features; raw peaks are not physically plausible.
6. **`any_tyre_damage_increase` is not discriminative** on this corpus (384/401 true).
7. Dual `is_outlap ∧ is_inlap` remains as PHASE 1 stored it; validation did not rewrite `lap`.

No blocker that invalidates the 401 rows. PHASE 3 should consume green-lap subsets and the documented filters.
