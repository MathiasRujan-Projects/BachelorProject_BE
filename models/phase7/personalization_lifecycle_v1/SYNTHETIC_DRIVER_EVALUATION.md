# Synthetic-driver evaluation

Same-track controlled tests. Not four human drivers.

## Encoded vs measured

- **A_normal**: encoded wear_scale=1.0, pace_offset=0.0 ms; measured wear 2.00 %/lap, lap SD 1253.3 ms, pits [28]
- **B_aggressive**: encoded wear_scale=1.28, pace_offset=-280.0 ms; measured wear 2.27 %/lap, lap SD 1625.9 ms, pits [18, 41]
- **C_smooth**: encoded wear_scale=0.78, pace_offset=140.0 ms; measured wear 1.60 %/lap, lap SD 1057.0 ms, pits [36]
- **D_unpredictable**: encoded wear_scale=1.08, pace_offset=40.0 ms; measured wear 2.07 %/lap, lap SD 1934.0 ms, pits [24]

Forecast matrix generalization label: `in_sample_sensitivity_same_track`.

Matched profile not-worse on 1 / 4 canonical races (sensitivity, not generalization).

## Smooth → aggressive transition

Wear rate before/after switch: 1.85 → 2.25 %/lap.

## Closed-loop

Status `ok`. Simulator-only. Not evidence of improved real-player strategy. Each replay uses `initial_world(cal, A_normal)` and the same exogenous/tyre RNGs; only `ctx.prior` is replaced. A slower matched run is a different BOX schedule, not a cost bug.

- Equivalent initial conditions: `True`; same scenario `A_normal`; same seed/disturbances `True`.
- Standard Phase 5: pits [28] · 5278479 ms.
- Matched Normal profile: pits [28, 44] · 5400416 ms.
- Mismatched Aggressive profile: pits [16, 58] · 5320670 ms.

## Limitations

- All scenarios share one Catalunya HistoricalCalibration.
- Wear and pace offsets are programmed StyleParams, not identified from throttle.
- Calibration variants change seed and pit script only; they are not new circuits.
- The four names are not four human drivers.
- Matched-vs-mismatched is a sensitivity test, not a cross-driver generalization result.
