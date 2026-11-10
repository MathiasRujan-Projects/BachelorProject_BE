# Phase 7.2 — Personalized ML Forecasting

Generated `2026-11-10 05:35 UTC`. Offline experiment. Phase 5 v2, live decisions, Driver DNA v1 JSON, and ns1 freeze are unchanged.

## Protocol

- Forward-chronological, race-held-out.
- Phase 5 prior, scalers and residual models fitted on earlier races only.
- Historical Driver DNA rebuilt from the most recent 5–7 earlier eligible races. The stored seven-race profile is not an input.
- Locked ns1 development sessions only. Synthetic Barcelona sessions excluded.
- Residual Ridge (α = 10), predefined. Exploratory; not independent confirmation.
- Practical bar: 50 ms MAE vs Phase 5 on matched h=1 pace, with race-clustered CI excluding zero.

## Dataset

- Locked development UIDs: 20
- Eligible races used: 20
- Player laps: 1167 (green 1002)
- Player snapshots: 1167
- Excluded sessions: 0
- Circuits: Austria, Baku (Azerbaijan), Catalunya, Hungaroring, Jeddah, Madrid, Melbourne, Miami, Monaco, Montreal, Monza, Sakhir (Bahrain), Shanghai, Silverstone, Singapore, Spa, Suzuka, Texas, Zandvoort
- Compounds: C1, C2, C3, C4, C5, Intermediate
- Causal predictions (all horizons): 2285
- Folds with historical profile (C/D): 15 / 19

A single human driver cannot identify between-driver style effects. Historical DNA features vary only as the sliding earlier-race window changes, and are confounded with circuit, compound and calendar time.

## Pace — horizon 1 (matched C/D folds)

### Matched A/B/C/D

Predictions: 718 · races: 15 · stints: 49

| Approach | MAE (ms/lap) | Bias | Median abs | P90 abs | RMSE | Coverage | ΔMAE vs A | Rel |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A Phase 5 v2 | 636.7 | -5.4 | 399.9 | 1317.9 | 1116.1 | 1.00 | — | — |
| B + current inputs | 720.6 | -16.4 | 534.7 | 1396.2 | 1152.4 | 1.00 | 83.9 | 0.132 |
| C + historical DNA | 701.8 | 16.9 | 488.8 | 1409.1 | 1158.1 | 0.93 | 65.1 | 0.102 |
| D combined | 789.7 | 271.9 | 615.0 | 1528.3 | 1177.5 | 0.93 | 153.1 | 0.240 |

- B vs A race-clustered MAE difference: 72.7 (SE 26.8, CI [20.145306812264216, 125.20736497147504], n_races=15).
- C vs A race-clustered MAE difference: 60.0 (SE 29.9, CI [1.4105983604007832, 118.68231598026597], n_races=15).
- D vs A race-clustered MAE difference: 134.3 (SE 31.3, CI [72.90855125587544, 195.67381049086228], n_races=15).

### Broader A/B coverage (all chronological folds)

Predictions: 885 · races: 19 · stints: 62

| Approach | MAE (ms/lap) | Bias | Median abs | P90 abs | RMSE | Coverage | ΔMAE vs A | Rel |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A Phase 5 v2 | 666.3 | -46.7 | 420.4 | 1373.9 | 1128.1 | 1.00 | — | — |
| B + current inputs | 750.4 | -75.8 | 550.1 | 1447.1 | 1172.6 | 0.95 | 84.1 | 0.126 |
| C + historical DNA | 719.2 | -28.7 | 499.7 | 1446.7 | 1162.0 | 0.76 | 52.8 | 0.079 |
| D combined | 806.5 | 158.2 | 624.1 | 1587.1 | 1192.7 | 0.76 | 140.2 | 0.210 |

- B vs A race-clustered MAE difference: 75.2 (SE 26.9, CI [22.495745220470717, 127.98039929868978], n_races=19).
- C vs A race-clustered MAE difference: 47.4 (SE 24.1, CI [0.08649954553021644, 94.72369598657512], n_races=19).
- D vs A race-clustered MAE difference: 123.9 (SE 30.1, CI [64.86975282521496, 182.89298903315483], n_races=19).

Anomaly-filtered matched table drops rows where |true − Phase 5| ≥ 2500 ms. That filter is documented sensitivity, not the primary result.

### Matched, anomaly-filtered

Predictions: 701 · races: 15 · stints: 49

| Approach | MAE (ms/lap) | Bias | Median abs | P90 abs | RMSE | Coverage | ΔMAE vs A | Rel |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A Phase 5 v2 | 530.9 | -21.5 | 390.7 | 1198.9 | 700.0 | 1.00 | — | — |
| B + current inputs | 624.0 | -21.2 | 515.4 | 1307.6 | 789.6 | 1.00 | 93.1 | 0.175 |
| C + historical DNA | 598.8 | -3.0 | 475.4 | 1298.7 | 776.4 | 0.93 | 67.9 | 0.128 |
| D combined | 700.0 | 268.2 | 598.3 | 1417.4 | 870.2 | 0.93 | 169.2 | 0.319 |

- B vs A race-clustered MAE difference: 81.3 (SE 27.4, CI [27.661162175068412, 134.92356761712693], n_races=15).
- C vs A race-clustered MAE difference: 62.7 (SE 31.6, CI [0.7721601153773463, 124.60516568032746], n_races=15).
- D vs A race-clustered MAE difference: 149.4 (SE 33.7, CI [83.31297127051586, 215.40105695369124], n_races=15).

### Matched horizon 3 mean pace

Predictions: 618 · races: 15 · stints: 47

| Approach | MAE (ms/lap) | Bias | Median abs | P90 abs | RMSE | Coverage | ΔMAE vs A | Rel |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A Phase 5 v2 | 537.1 | -9.6 | 337.9 | 1057.7 | 920.4 | 1.00 | — | — |
| B + current inputs | 625.6 | -45.9 | 454.9 | 1233.2 | 946.2 | 1.00 | 88.5 | 0.165 |
| C + historical DNA | 603.2 | 9.5 | 407.8 | 1120.0 | 968.0 | 0.93 | 66.1 | 0.123 |
| D combined | 695.8 | 274.8 | 532.6 | 1263.6 | 972.8 | 0.93 | 158.7 | 0.295 |

- B vs A race-clustered MAE difference: 76.7 (SE 42.3, CI [-6.301953941904202, 159.6241879198216], n_races=15).
- C vs A race-clustered MAE difference: 62.6 (SE 36.8, CI [-9.408581529717011, 134.701674774077], n_races=15).
- D vs A race-clustered MAE difference: 141.6 (SE 37.2, CI [68.67369028301563, 214.55110798399875], n_races=15).

### Matched horizon 5 mean pace

Predictions: 522 · races: 15 · stints: 45

| Approach | MAE (ms/lap) | Bias | Median abs | P90 abs | RMSE | Coverage | ΔMAE vs A | Rel |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A Phase 5 v2 | 536.4 | -8.5 | 334.7 | 1135.7 | 904.6 | 1.00 | — | — |
| B + current inputs | 622.1 | -38.0 | 444.5 | 1264.7 | 921.5 | 1.00 | 85.7 | 0.160 |
| C + historical DNA | 584.4 | -37.3 | 393.1 | 1136.8 | 933.0 | 0.93 | 47.9 | 0.089 |
| D combined | 687.4 | 223.9 | 563.6 | 1248.2 | 952.2 | 0.93 | 151.0 | 0.282 |

- B vs A race-clustered MAE difference: 75.2 (SE 42.5, CI [-7.9792911657100944, 158.43794079496735], n_races=15).
- C vs A race-clustered MAE difference: 44.9 (SE 31.3, CI [-16.421801970282452, 106.27186179644792], n_races=15).
- D vs A race-clustered MAE difference: 137.8 (SE 37.9, CI [63.452302332200446, 212.06244305825768], n_races=15).

## Tyre wear — horizon 1 (matched)

### Matched wear_end_pct

Predictions: 718 · races: 15 · stints: 49

| Approach | MAE (percent) | Bias | Median abs | P90 abs | RMSE | Coverage | ΔMAE vs A | Rel |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A Phase 5 v2 | 0.1 | 0.0 | 0.1 | 0.2 | 0.1 | 1.00 | — | — |
| B + current inputs | 0.1 | -0.0 | 0.1 | 0.2 | 0.1 | 1.00 | 0.0 | 0.014 |
| C + historical DNA | 0.1 | -0.0 | 0.1 | 0.2 | 0.1 | 0.93 | 0.0 | 0.119 |
| D combined | 0.1 | -0.0 | 0.1 | 0.4 | 0.2 | 0.93 | 0.1 | 0.685 |
| Wear persistence | 0.1 | 0.0 | 0.1 | 0.2 | 0.1 | — | — | — |

- B vs A race-clustered MAE difference: 0.0 (SE 0.0, CI [-0.001220133742435518, 0.0041897544723844896], n_races=15).
- C vs A race-clustered MAE difference: 0.0 (SE 0.0, CI [-0.005966744487365913, 0.027772791003911897], n_races=15).
- D vs A race-clustered MAE difference: 0.1 (SE 0.0, CI [0.007158079553744208, 0.09486344302731683], n_races=15).

## Profile feature stability (sliding causal windows)

| Dimension | n | mean | std | min | max | range | identifiable |
|---|---:|---:|---:|---:|---:|---:|---|
| aggressiveness | 15 | 55.9 | 2.1 | 53.5 | 60.7 | 7.2 | True |
| smoothness | 15 | 74.8 | 3.2 | 69.2 | 79.7 | 10.5 | True |
| consistency | 15 | 66.8 | 9.8 | 50.6 | 79.0 | 28.4 | True |
| tyre_management | 15 | 37.9 | 16.4 | 16.4 | 63.7 | 47.3 | True |
| racecraft | 15 | 48.5 | 5.6 | 39.7 | 55.7 | 16.0 | True |
| adaptability | 15 | 51.0 | 2.4 | 45.1 | 53.2 | 8.1 | True |

Variation is sliding-window composition for one driver, not multi-driver contrast.

## Strategy sensitivity (offline, unmatched to pit-window calibration)

Offline scale check only. 10-lap remaining cost uses 10 × h=1 correction. This is not a production pit-window replay and is not a BOX label.

Reference BOX threshold (locked phase5_v2 ns1-dev cal): 1311.1 ms.

- B: mean h=1 correction -11.0 ms; mean |10-lap cost| proxy -110.3 ms; fraction |10×correction| > BOX 0.780.
- C: mean h=1 correction 22.2 ms; mean |10-lap cost| proxy 222.5 ms; fraction |10×correction| > BOX 0.526.
- D: mean h=1 correction 277.3 ms; mean |10-lap cost| proxy 2773.3 ms; fraction |10×correction| > BOX 0.865.

## Wear (exact)

Matched h=1 `wear_end_pct` (718 predictions, 15 races):

| Approach | MAE (%) | Bias | P90 abs | vs A (race-clustered) |
|---|---:|---:|---:|---|
| A Phase 5 v2 | 0.0888 | +0.0115 | 0.198 | — |
| Persistence (naive last delta) | 0.1066 | +0.0042 | 0.229 | worse than A |
| B current inputs | 0.0900 | −0.0025 | 0.198 | +0.0015, CI crosses 0 |
| C historical DNA | 0.0993 | −0.0109 | 0.220 | +0.0109, CI crosses 0 |
| D combined | 0.1496 | −0.0369 | 0.358 | +0.051, CI worse than A |

Phase 5 already beats causal wear persistence. Residual corrections do not help.

## Experimental questions

**Q1. Can driving-input features improve next-lap pace beyond Phase 5 v2?**  
No. Matched h=1 MAE rises from 636.7 ms to 720.6 ms. Race-clustered CI on the MAE difference is [+20, +125] ms (B worse). Residual lag-1 autocorrelation rises from 0.02 (A) to 0.12 (B): the correction adds structured noise rather than removing it.

**Q2. Can historical driving-style features improve tyre-wear prediction?**  
No. Wear MAE is already 0.089%. DNA correction is 0.099%; combined is 0.150% and statistically worse. The stored Tyre Management score is not used as a wear multiplier.

**Q3. Can a profile built from previous races improve predictions in a new race?**  
Not on this corpus. C is worse than A on matched pace (701.8 vs 636.7 ms). Per-race C beats A on a few circuits (second Austria −39 ms, Catalunya −3 ms) but those gains are small and not stable.

**Q4. Does a personalized model reduce systematic bias, or fit human lap-time noise?**  
It fits noise. Phase 5 matched h=1 bias is −5.4 ms. B bias −16.4 ms. D bias **+272 ms**. D coefficients on the last fold are large and opposing (`coast_pct` −670, `dna_aggressiveness` +492, `dna_smoothness` +325): classic one-driver collinearity, not a transferable style effect. Within-stint residual scale remains hundreds of milliseconds.

**Q5. Are improvements stable across circuits and compounds?**  
There is no primary improvement to stabilize. C5 is the only compound where B is slightly better (728 vs 733 ms, n=80); C1 is much worse (859 vs 450 ms, n=39). Race-level B−A ranges from about −48 ms (Madrid, Spa) to +308 ms (Silverstone).

**Q6. Is there enough independent information to justify Driver DNA in future-stint strategy forecasting?**  
No. One human driver; DNA vectors only vary with the sliding 5–7 race window. Tyre Management range across those windows is 16.4–63.7. That is not identifiable personalization. Future-stint slope uncertainty is still a circuit/compound/fresh-tyre problem, which ns1 already studies separately and remains frozen.

## Driver-behavior findings

Last chronological fold (predefined Ridge, not selected on these coefficients):

- **Coast share and full-throttle share** get the largest B pace weights, but using them raises MAE. They likely proxy circuit layout and compound, which Phase 5 already sees via live slope, wear, and anchor.
- **Smoothness** does not explain residual pace or wear after Phase 5. Its C coefficient is non-zero only because the sliding window moves; the Smooth Driver label is not a predictive feature.
- **Tyre Management** is the least stable DNA dimension (range 47 points) and should not scale wear.
- **Steer RMS, intensity, recent wear, pace CV** are available and varying, but they do not beat the current-stint physics already inside Phase 5 v2.
- Missing driver-input laps fall back to Phase 5 (no invented correction).

Descriptive Driver DNA remains valid as a profile. It is not a forecasting feature on this evidence.

## Strategy relevance

Prediction quality did not improve, so strategy impact is **not supported**.

The 10-lap cost proxy moves a lot because the corrections are large and poorly targeted (B mean |h=1 correction| 367 ms; D 531 ms). That would flip many BOX/STAY_OUT comparisons against the 1311 ms locked phase5_v2 threshold, but those flips are **not** measured strategy gains: the corrected forecasts are less accurate, no matched pit-window calibration was fitted for the personalized engineer, and the actual pit lap is not an optimal label.

Do not change production BOX behavior from this experiment.

## Recommendation

**1. Keep Phase 5 v2 unchanged**

Promote research only if matched h=1 MAE drops by at least 50 ms and the race-clustered 95% CI on the MAE difference excludes zero. Otherwise keep Phase 5 v2.

This is not independent confirmation. Descriptive Driver DNA, predictive personalization, and strategic personalization are separate claims.

**Does knowing how I drive improve the Race Engineer’s forecasts?**  
Not with the current one-driver corpus. Phase 5 v2 already uses live stint slope, wear, and pace anchor, and that captures most of the useful information. Adding current inputs or a causal historical profile made next-lap forecasts worse, not better.
