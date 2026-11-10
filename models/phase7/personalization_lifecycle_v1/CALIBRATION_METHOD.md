# Calibration method

Real production path:

- 5–7 eligible real F1 26 races.
- Synthetic session UIDs rejected.
- Snapshots loaded read-only.
- Estimator: Phase 5 v2 `fit_prior` (Ridge on softness + track temperature for slope when ≥4 stints; wear Ridge when ≥20 usable laps; mean green-lap fuel).
- Diagnostics: residual MAD of clean stints (not a point-forecast input); compound grid evaluations of the fitted prior; coverage counts.
- If a parameter is not identifiable, the JSON flag is false and Phase 5 already falls back to its scalar mean or 0.

Synthetic harness may use 3 same-track variants. That floor is **not** applied to the real API.
