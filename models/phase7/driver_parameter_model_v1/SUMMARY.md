# Phase 7.3 — Driver-Specific Parameter Model

Generated `2026-11-10 05:52 UTC`. Offline. Phase 5 v2, live strategy, Driver DNA JSON, ns1 freeze, and Phase 7.2 artifacts are unchanged.

## Architecture assessment

Historical priors cannot be separated into 'this driver' vs 'F1 26 cars'. Variant B therefore uses Phase 5's empty-corpus fallbacks (slope 0, wear 0, no fuel prior), not a multi-driver population model.

Phase 5 already personalizes this corpus:

- **historical_slope_prior**: fit_prior Ridge(softness, track_temperature) on this driver's earlier stints. With one human in the corpus this IS historical personalization.
- **historical_wear_prior**: Wear Ridge exists but Phase 5 v2 only uses it when the current stint has no usable wear lap. Live wear dominates.
- **historical_fuel_prior**: Mean green-lap burn from earlier races; live recent mean overrides it.
- **online_pace_anchor**: Last ≤3 clean laps of the current stint (fuel-corrected).
- **online_slope_blend**: Prior weight 8 laps vs observed OLS on current-stint clean laps.
- **online_wear**: Recency-weighted current-stint wear; prior is fallback only.
- **online_fuel**: Recent green mean; historical mean only if none.

This experiment adds explicit parameters Phase 5 does not store: hierarchical compound slope, residual MAD, fresh-tyre offset, and between-stint adaptation. Intensity is measured but not applied to wear unless identifiable after circuit/compound control (it is not).

## Dataset

- Eligible races: 20
- Player laps: 1167 (green 1002)
- Causal predictions: 2285
- C/D folds with ≥5 earlier races: 15 / 19
- Circuits: Austria, Baku (Azerbaijan), Catalunya, Hungaroring, Jeddah, Madrid, Melbourne, Miami, Monaco, Montreal, Monza, Sakhir (Bahrain), Shanghai, Silverstone, Singapore, Spa, Suzuka, Texas, Zandvoort

Exploratory. Not independent confirmation.

## Pace — horizon 1

### Matched A/B/C/D

Predictions: 718 · races: 15

| Approach | MAE (ms/lap) | Bias | Median abs | P90 | RMSE | Δ vs A |
|---|---:|---:|---:|---:|---:|---:|
| A Phase 5 v2 | 636.7 | -5.4 | 399.9 | 1317.9 | 1116.1 | — |
| B reduced-history prior | 660.5 | -142.7 | 442.2 | 1327.1 | 1129.8 | 23.9 |
| C historical driver params | 635.5 | -10.5 | 411.4 | 1311.9 | 1107.8 | -1.2 |
| D C + live stint adapt | 635.6 | -10.7 | 414.3 | 1310.8 | 1107.8 | -1.1 |

- B vs A race-clustered MAE diff 27.4 (SE 8.2, CI [11.28124714769698, 43.47081510327913], n=15).
- C vs A race-clustered MAE diff -2.0 (SE 2.8, CI [-7.364790461305626, 3.464701261252406], n=15).
- D vs A race-clustered MAE diff -1.8 (SE 2.8, CI [-7.281667686675603, 3.626218882378992], n=15).

### Broader A/B

Predictions: 885 · races: 19

| Approach | MAE (ms/lap) | Bias | Median abs | P90 | RMSE | Δ vs A |
|---|---:|---:|---:|---:|---:|---:|
| A Phase 5 v2 | 666.3 | -46.7 | 420.4 | 1373.9 | 1128.1 | — |
| B reduced-history prior | 683.8 | -163.9 | 459.3 | 1357.5 | 1140.0 | 17.4 |
| C historical driver params | 665.4 | -50.9 | 432.4 | 1384.7 | 1121.4 | -1.0 |
| D C + live stint adapt | 665.5 | -51.0 | 432.4 | 1389.3 | 1121.5 | -0.9 |

- B vs A race-clustered MAE diff 20.1 (SE 8.6, CI [3.1242964621794123, 36.99276610722838], n=19).
- C vs A race-clustered MAE diff -1.5 (SE 2.2, CI [-5.798390537778625, 2.7193727482629253], n=19).
- D vs A race-clustered MAE diff -1.4 (SE 2.2, CI [-5.730512528125912, 2.8446318931549026], n=19).

### Matched horizon 3

Predictions: 618 · races: 15

| Approach | MAE (ms/lap) | Bias | Median abs | P90 | RMSE | Δ vs A |
|---|---:|---:|---:|---:|---:|---:|
| A Phase 5 v2 | 537.1 | -9.6 | 337.9 | 1057.7 | 920.4 | — |
| B reduced-history prior | 595.4 | -225.2 | 395.7 | 1201.3 | 957.2 | 58.2 |
| C historical driver params | 538.9 | -16.0 | 341.2 | 1072.3 | 917.7 | 1.8 |
| D C + live stint adapt | 538.6 | -16.2 | 338.6 | 1077.4 | 917.7 | 1.4 |

- B vs A race-clustered MAE diff 67.7 (SE 14.9, CI [38.48682691703074, 96.89656328826707], n=15).
- C vs A race-clustered MAE diff 0.9 (SE 4.1, CI [-7.253600880845511, 8.987562756814597], n=15).
- D vs A race-clustered MAE diff 0.5 (SE 4.0, CI [-7.282157910036513, 8.348137677571321], n=15).

### Matched horizon 5

Predictions: 522 · races: 15

| Approach | MAE (ms/lap) | Bias | Median abs | P90 | RMSE | Δ vs A |
|---|---:|---:|---:|---:|---:|---:|
| A Phase 5 v2 | 536.4 | -8.5 | 334.7 | 1135.7 | 904.6 | — |
| B reduced-history prior | 640.7 | -304.3 | 449.9 | 1340.9 | 968.7 | 104.2 |
| C historical driver params | 544.9 | -17.1 | 341.2 | 1186.0 | 904.6 | 8.4 |
| D C + live stint adapt | 543.9 | -17.4 | 342.9 | 1182.9 | 904.6 | 7.5 |

- B vs A race-clustered MAE diff 115.0 (SE 19.3, CI [77.27305051693435, 152.80405619554597], n=15).
- C vs A race-clustered MAE diff 8.9 (SE 5.8, CI [-2.546357912717685, 20.384089327734294], n=15).
- D vs A race-clustered MAE diff 8.0 (SE 5.3, CI [-2.349787459496743, 18.316995701043744], n=15).

## Wear — horizon 1

### Matched wear_end_pct

Predictions: 718 · races: 15

| Approach | MAE (percent) | Bias | Median abs | P90 | RMSE | Δ vs A |
|---|---:|---:|---:|---:|---:|---:|
| A Phase 5 v2 | 0.1 | 0.0 | 0.1 | 0.2 | 0.1 | — |
| B reduced-history prior | 0.1 | 0.0 | 0.1 | 0.2 | 0.1 | 0.0 |
| C historical driver params | 0.1 | 0.0 | 0.1 | 0.2 | 0.1 | 0.0 |
| D C + live stint adapt | 0.1 | 0.0 | 0.1 | 0.2 | 0.1 | 0.0 |

- B vs A race-clustered MAE diff 0.0 (SE 0.0, CI [0.0, 0.0], n=15).
- C vs A race-clustered MAE diff 0.0 (SE 0.0, CI [0.0, 0.0], n=15).
- D vs A race-clustered MAE diff 0.0 (SE 0.0, CI [0.0, 0.0], n=15).

## Fuel

### Matched fuel_end_kg h=1

Predictions: 718 · races: 15

| Approach | MAE (kg) | Bias | Median abs | P90 | RMSE | Δ vs A |
|---|---:|---:|---:|---:|---:|---:|
| A Phase 5 v2 | 0.0 | -0.0 | 0.0 | 0.0 | 0.0 | — |
| B reduced-history prior | 0.0 | -0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| C historical driver params | 0.0 | -0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| D C + live stint adapt | 0.0 | -0.0 | 0.0 | 0.0 | 0.0 | 0.0 |

- B vs A race-clustered MAE diff 0.0 (SE 0.0, CI [0.0, 0.0], n=15).
- C vs A race-clustered MAE diff 0.0 (SE 0.0, CI [0.0, 0.0], n=15).
- D vs A race-clustered MAE diff 0.0 (SE 0.0, CI [0.0, 0.0], n=15).

### Matched next-lap burn h=1

Predictions: 718 · races: 15

| Approach | MAE (kg) | Bias | Median abs | P90 | RMSE | Δ vs A |
|---|---:|---:|---:|---:|---:|---:|
| A Phase 5 v2 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | — |
| B reduced-history prior | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| C historical driver params | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| D C + live stint adapt | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |

- B vs A race-clustered MAE diff 0.0 (SE 0.0, CI [0.0, 0.0], n=15).
- C vs A race-clustered MAE diff 0.0 (SE 0.0, CI [0.0, 0.0], n=15).
- D vs A race-clustered MAE diff 0.0 (SE 0.0, CI [0.0, 0.0], n=15).

## Future-stint slope (OLS of held-out stint)

### Stint slope ms/lap

Predictions: 47 · races: 15

| Approach | MAE (ms/lap) | Bias | Median abs | P90 | RMSE | Δ vs A |
|---|---:|---:|---:|---:|---:|---:|
| A Phase 5 v2 | 83.1 | -14.9 | 54.2 | 184.1 | 112.1 | — |
| B reduced-history prior | 158.2 | -145.3 | 129.3 | 334.2 | 195.0 | — |
| C historical driver params | 82.0 | -18.0 | 68.6 | 170.1 | 113.5 | — |
| D C + live stint adapt | 81.9 | -18.1 | 61.8 | 165.3 | 113.6 | — |

- B vs A race-clustered MAE diff 71.0 (SE 15.1, CI [41.401777089249606, 100.57637077954499], n=15).
- C vs A race-clustered MAE diff 1.5 (SE 6.3, CI [-10.80920778215756, 13.732001012813061], n=15).
- D vs A race-clustered MAE diff 1.5 (SE 6.1, CI [-10.401860782256472, 13.431618752161176], n=15).

## Parameter stability (sliding causal windows)

| Parameter | n | mean | std | min | max | ident. rate |
|---|---:|---:|---:|---:|---:|---:|
| slope_global_ms | 15 | 114.2 | 17.7 | 84.7 | 137.6 | 1.00 |
| wear_global_pct | 15 | 1.6 | 0.1 | 1.3 | 1.8 | 1.00 |
| fuel_kg | 15 | 1.2 | 0.1 | 1.1 | 1.4 | 1.00 |
| residual_mad_ms | 15 | 343.1 | 63.4 | 291.4 | 507.4 | 1.00 |
| fresh_offset_ms | 7 | -8477.5 | 5623.1 | -15316.5 | -1030.9 | 0.07 |

Variation is sliding 5–7 race windows for one driver, plus live D updates are not included here. Not multi-driver stability.

## Leave-one-calibration-race-out

Refits: 7 on the most recent 7 eligible races (remaining 6 ≥ 5). Post-hoc diagnostic; prediction tables above were not rerun.

| Parameter | mean |Δ| | max |Δ| | min Δ | max Δ |
|---|---:|---:|---:|---:|
| slope_global_ms | 6.0 | 10.8 | -9.7 | 10.8 |
| wear_global_pct | 0.04 | 0.11 | -0.11 | 0.07 |
| fuel_kg | 0.06 | 0.10 | -0.10 | 0.01 |
| residual_mad_ms | 3.8 | 10.7 | -10.7 | 3.4 |

One-driver jackknife. Not a multi-driver stability check. Slope moves by at most ~11 ms/lap when one calibration race is removed.

## Recommendation

**1. Keep Phase 5 v2; treat the explicit parameter model as diagnostic**

Prefer C/D only if matched h=1 MAE drops by ≥50 ms and the race-clustered CI excludes zero. Exploratory; not independent confirmation.

## Last causal historical profile (held-out last race's calibration set)

- **slope_global_ms**: value=135.7077986756994 ms/lap · n=23 · identifiable=True · lap-weighted mean of stint OLS slopes
- **wear_global_pct**: value=1.6032499999999992 %/lap · n=351 · identifiable=True · mean_usable_laps
- **fuel_kg**: value=1.2790000000000106 kg/lap · n=351 · identifiable=True · green_lap_median
- **residual_mad_ms**: value=291.43333333331975 ms · n=23 · identifiable=True · Equal-stint median of clean-lap residual MAD. Not pooled across circuits as if i.i.d.
- **fresh_offset_ms**: value=None ms · n=0 · identifiable=False · Positive = first green laps slower than later-stint projection. Race-start stints excluded.
- **intensity_median**: value=0.5933316929133858 0-1 · n=421 · identifiable=True · green_lap_median
- **intensity_wear_corr**: value=0.37310909780930684 pearson_r · n=360 · identifiable=False · r=0.373 on 360 laps, not residualized by circuit/compound. Not applied to wear or slope.

## Answers

**1. What does the Race Engineer learn from 5–7 races?**  
A typical degradation slope of about 85–138 ms/lap (mean 114), wear of about 1.6 %/lap, fuel of about 1.2 kg/lap, and a clean-lap residual MAD of about 290–500 ms. Intensity is around 0.59. Fresh-tyre offset is **not** identifiable (confounded with outlaps). Intensity–wear correlation (r≈0.37) is **not** applied after circuit/compound confounding.

**2. How does it update those during a new race?**  
Phase 5 already blends live slope/wear/fuel inside the current stint. Variant D additionally shrinks compound slope/wear/fuel after each **completed** stint of ≥5 clean laps, ignoring outlier stints. That extra between-stint step changes almost nothing versus C.

**3. Which parameters are genuinely identifiable?**  
Identifiable: global slope, wear rate, fuel burn, residual MAD, intensity level, and (with pooling) some compound-softness slopes. Not identifiable as prediction features: fresh-tyre offset, intensity-conditioned wear, and a multi-driver population prior.

**4. Does explicit historical personalization improve anything over Phase 5 v2?**  
Not on next-lap pace, wear, or fuel. C/D are within ~2 ms of A on matched h=1 (CI includes 0). Wear and fuel are identical because Phase 5 v2 already uses live observations.

**5. If not, what prevents improvement, and what data would be needed?**  
Phase 5’s chronological slope prior **already is** this driver’s history. Removing it (B) is detectably worse (+27 ms h=1, CI [11, 43]; +71 ms/lap on future-stint slope). Extra explicit parameters duplicate that prior or are not identifiable. Improvement would need either another human driver (to separate style from the game) or much more within-driver contrast that is not confounded with circuit and compound.

Personalization as a **project requirement** is already satisfied by Phase 5 v2’s driver-derived priors plus the explicit diagnostic profile stored here. It should not be wired into live BOX until an independent test shows a real forecast gain.
