# ns1 independent validation protocol

Candidate: **ns1** (`compound+race_current`), engineer_model `ns1`.
Benchmark freeze commit: `4224a7d3dcaca9ac1ae5c3d33f3965a7ff6bf5f1`.
Primary protocol: **locked_development**.

## What is frozen

- Prediction algorithm: log-slope vs softness, empirical-Bayes race factor, softness clip to train range.
- Coefficients in `models/phase6/next_stint/ns1/model.json` (do not retune on development results).
- Calibration *method*: isotonic delay-cost threshold + U(k) from `pit_window.fit_calibration`.
- Development session list and temporal cutoff.

## Temporal cutoff

- Inclusive development cutoff: `None`.
- Every F1 26 race whose `session_uid` is in the freeze is development.
- A later-recorded race (new uid, first_seen_at after the cutoff) is validation.
- Validation races are **not** added to ns1 fitting or pit-window calibration during the validation period.

## Training rules

- Phase 5 prior, ns1 curve, and both locked calibrations use **development races only**.
- The evaluated validation session is never in `train_session_uids`.
- Current-stint features at lap L use only that race's laps `<= L`.
- Pit-loss profiles remain chronological (`first_seen_at` of the evaluated race).

## Comparison

- Baseline A: phase5_v2 future-stint model + locked development calibration (`engineer_model=phase5_v2`).
- Candidate C: ns1 slope + locked development calibration (`engineer_model=ns1`).
- Identical race states, compounds, pit loss, and judge.
- The production v1 calibration is **not** used for ns1 and is not the validation baseline.
- If the ns1 locked calibration has no threshold, the matched-calibrated comparison is **unavailable** (no cheapest-now mix-in).

## Commands

```
python -m telemetry.ns1_validation prepare   # freeze + isolated development calibrations
python -m telemetry.ns1_validation status    # list new races; no fabricated scores
python -m telemetry.ns1_validation evaluate  # scores only races after the cutoff
```

Replay for new races is written under this folder, never to `models/phase6/pit_window/replay.json`.

## Out of scope

- Do not promote (`next_stint/active.json` must stay absent).
- Do not change live Phase 5 strategy.
- Safety-car / VSC stops stay on the separate SC path; they are not ns1 labels.
