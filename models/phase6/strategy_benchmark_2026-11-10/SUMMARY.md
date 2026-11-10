# Phase 5 strategy benchmark — 2026-11-10

Evaluation only. No model was promoted. Live strategy code was not modified.

## Dataset

- Replay races: 10
- Replay stints (measured dry stops): 16
- Replay decision laps: 299
- Next-stint transitions (dataset.json): 24 across 13 sessions
- Tracks in replay: Hungaroring, Jeddah, Miami, Monaco, Montreal, Monza, Sakhir (Bahrain), Shanghai, Suzuka, Zandvoort
- Replay stints are measured dry stops with pit_loss status ok and a fitted next stint (early_stop / pit_window_study). That is a subset of next_stint dataset transitions.

## Judge

The OLS judge prices alternative first-stop laps with the tyre behaviour the race then showed. It is not a counterfactual race: traffic, opponents, safety-car timing, driver response on a different stint, and unobserved spare-set performance are not reproduced. Judge-priced regret is a simulation metric, not measured real-world race-time improvement. The driver's actual in-lap is never used as the correct strategy label.

## Uncalibrated cheapest-now (all replay stints)

| ID | Model | BOX | STAY_OUT | regret mean/median/p90 (s) | unnecessary BOX | flicker flips | invalid |
|---|---|---:|---:|---|---:|---:|---:|
| A | phase5_v2 | 90 | 209 | 7.08/2.28/16.96 | 47 | 23 | 0 |
| B | phase5_v2+fp1 | 96 | 203 | 8.6/2.55/28.59 | 46 | 34 | 0 |
| C | ns1 | 73 | 226 | 6.63/4.66/10.57 | 32 | 22 | 0 |
| D | ns1+fp1 | 88 | 211 | 6.58/4.27/15.82 | 37 | 50 | 0 |

## Calibrated chronological (matched races only)

Matched races: 5 (excluded 5 because at least one A–D model had no valid earlier-race threshold).

| ID | Model | n stints | BOX | regret mean/median/p90 (s) | unnecessary BOX | flicker |
|---|---|---:|---:|---|---:|---:|
| A | phase5_v2 | 10 | 2 | 6.63/5.04/13.41 | 1 | 1 |
| B | phase5_v2+fp1 | 10 | 0 | 12.77/11.68/27.04 | 0 | 0 |
| C | ns1 | 10 | 1 | 4.81/1.96/11.89 | 0 | 1 |
| D | ns1+fp1 | 10 | 1 | 7.81/6.96/14.7 | 0 | 1 |

## Paired regret vs A (negative = better than phase5_v2)

### Uncalibrated
- B: mean 1.52 s, total 24.31 s, races +4/-4, stints +4/-5, 90% race bootstrap [-11.98, 64.82], n_stints=16 n_races=10
- C: mean -0.46 s, total -7.29 s, races +4/-5, stints +6/-9, 90% race bootstrap [-115.22, 74.98], n_stints=16 n_races=10
- D: mean -0.5 s, total -7.97 s, races +3/-7, stints +6/-9, 90% race bootstrap [-116.22, 80.91], n_stints=16 n_races=10

### Calibrated matched
- B: mean 6.14 s, total 61.37 s, races +0/-4, stints +0/-8, 90% race bootstrap [25.56, 96.48], n_stints=10 n_races=5
- C: mean -1.82 s, total -18.19 s, races +4/-0, stints +7/-2, 90% race bootstrap [-24.83, -10.23], n_stints=10 n_races=5
- D: mean 1.18 s, total 11.82 s, races +2/-3, stints +3/-5, 90% race bootstrap [-1.0, 31.45], n_stints=10 n_races=5

## Next-stint prediction (replay stints, age ≥ 5)

### slope
- phase5_v2: n=16 MAE 81.0 ms, bias -54.9 ms (lap MAE 80.9)
- ns1: n=16 MAE 57.3 ms, bias -42.8 ms (lap MAE 60.3)

### fresh
- phase5_v2: n=16 MAE 644.2 ms, bias 392.8 ms (lap MAE 632.2)
- fp1: n=16 MAE 540.3 ms, bias 215.7 ms (lap MAE 587.8)
- fp1_learned: n=16 MAE 509.3 ms, bias 58.0 ms (lap MAE 628.8)

## Within-stint residual variation (in-sample OLS, optimistic)

- Stints: 61 across 20 player-car sessions
- Median residual SD: 604.4 ms
- Median residual MAD: 334.3 ms

## Causal average-pace MAE (LORO, observations ≤ L)

- h=1: n=938 phase5 666.7 ms/lap (bias -12.2) vs naive last 789.1; beats naive=True
- h=3: n=809 phase5 556.1 ms/lap (bias -17.9) vs naive last 701.3; beats naive=True
- h=5: n=685 phase5 557.9 ms/lap (bias -1.3) vs naive last 708.6; beats naive=True
- Lag-1 error correlation: 0.055 (n=873)

## Noise vs systematic remaining-stint scale

- Uncorrelated sum SD (~18 laps): 2564.0 ms
- AR(1) sum SD: 2709.0 ms
- Compare these remaining-stint noise scales to next-stint fresh MAE (~0.5 s/lap × 18 laps) and slope MAE (~0.05 s/lap × 18×19/2 laps). Systematic future-stint errors dominate if they exceed the AR(1) sum.

## Recommendation

**C — Proceed toward ns1 validation**

ns1 slope improves judge-priced regret vs A more cleanly than fresh-pace alone.

Next implementation task: Do not promote. Next: chronological ns1 with a matching pit-window calibration on a frozen split; never reuse v1.

Do not promote on this corpus alone. Development choices already used these races.

