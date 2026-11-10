# Personalized Driver Model architecture

Two profiles remain distinct:

1. **Driver DNA** — six descriptive scores. Not forecast multipliers.
2. **Personalized Driver Model (PDM)** — Phase 5 v2 `fit_prior` on a user-selected 5–7 race subset, plus inspectable diagnostics (units, sample sizes, identifiability, residual MAD).

Lifecycle: select races → validate (real, eligible, 5–7, no synthetics) → `fit_prior` → immutable `model.json` + `prior.joblib` → registry → **select for shadow** → isolated `_phase5_prediction`.

Live BOX activation is blocked. When no model is selected, the live engineer still uses `load_strategy_excluding` / corpus `fit_prior`.

Historical vs live: slope blends with prior weight 8 laps vs `n_clean - 2` live OLS laps. Wear uses recency-weighted current-stint deltas when present. Fuel uses recent green mean when present.

Reproduction: `python -m telemetry.driver_model_eval` from the backend directory.

Local `models/phase7/driver_models/` and `synthetic_driver_models/` registries are gitignored. They are shadow-selection state, not production models.
