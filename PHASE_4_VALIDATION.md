# PHASE 4 — Predictive ML + Decision Engine + Historical Replay

Generated `2026-09-21 17:27 UTC`. Read-only over `lap` ⋈ `lap_feature`. No new tables. No GPT. No PHASE 5.

Proof-of-concept on **seven** races (one per track). Not a definitive statistical validation.

```
Race State (≤ L)
    → ML Prediction Layer (Ridge / RF / HGB vs naive)
        → Decision Engine (actions + scores + confidence)
            → Historical Replay (then, only then, post-hoc evaluation)
```

## 1. Models

Version `phase4_v1`. Decision Engine consumes **Ridge** (`ridge`), chosen **a priori** (small n, residual-friendly). RF and HistGradientBoosting are comparison only. No deep learning. No external checkpoints. No hyperparameter search on the test races.

| model | role |
|---|---|
| naive_previous | L value as forecast of L+1 |
| naive_rolling | rolling mean 3 (lap time) / recent fuel mean / last wear delta |
| naive_compound | train mean of the target by compound (wear-relevant; reported for all targets) |
| ridge | median impute + StandardScaler + Ridge(α=1) |
| random_forest | median impute + RF(80 trees, depth 5, min_leaf 5, seed 0) |
| hist_gradient_boosting | HGB(depth 3, 80 iter, min_leaf 5, seed 0); native NaN |

Weights and model hyperparameters were **not** retuned after seeing test MAE.

## 2. Features

Only information available at lap **L**. No `track_id` one-hot (LORO would test an unseen circuit; absolute lap time does not transfer). Pit flags of L are unused in ML because the training subset is green-only (zero variance). Gap-to-front is **not** an ML feature; the Decision Engine may use it as OBSERVED context.

| feature | unit | origin | time |
| --- | --- | --- | --- |
| lap_time_ms | ms | lap.lap_time_ms | <=L |
| delta_previous_lap_ms | ms | lap_feature.delta_previous_lap_ms | <=L |
| rolling_mean_3_lap_ms | ms | lap_feature.rolling_mean_3_lap_ms | <=L |
| rolling_median_3_lap_ms | ms | lap_feature.rolling_median_3_lap_ms | <=L |
| rolling_mean_5_lap_ms | ms | lap_feature.rolling_mean_5_lap_ms | <=L |
| pace_delta_from_stint_baseline_ms | ms | lap_feature.pace_delta_from_stint_baseline_ms | <=L |
| tyre_age_at_start | laps | lap.tyre_age_at_start | L start |
| wear_avg_end | percent | lap_feature.tyre_wear_avg_end | L |
| wear_delta_avg | percent | lap_feature.tyre_wear_delta_avg | L |
| fuel_at_end_kg | kg | lap_feature.fuel_at_end_kg | L |
| fuel_consumed_kg | kg | lap_feature.fuel_consumed_kg | L |
| recent_fuel_mean_kg | kg | DERIVED race_state.recent_fuel_mean_kg | <=L |
| end_position | place | lap_feature.end_position | L |
| track_temperature | C | lap_feature.track_temperature | L |
| air_temperature | C | lap_feature.air_temperature | L |
| weather | enum | lap_feature.weather | L |
| lap_number | lap | lap.lap_number | L |
| lap_in_stint | laps | lap_feature.lap_in_stint | L |
| compound_c5 | flag | one-hot | L |
| compound_c4 | flag | one-hot | L |
| compound_c3 | flag | one-hot | L |
| compound_c2 | flag | one-hot | L |
| compound_c1 | flag | one-hot | L |
| compound_c0 | flag | one-hot | L |
| compound_inter | flag | one-hot | L |
| compound_wet | flag | one-hot | L |

Compound flags: `compound_c5`…`compound_wet` are 0/1 from `compound_at_start`. All zeros if compound is NULL.

## 3. Targets

A training/eval target is filled only when L+1 is a **comparable racing lap**. Otherwise it stays unused (not imputed).

| target | unit | origin | validity |
| --- | --- | --- | --- |
| next_lap_time_ms | ms | lap.lap_time_ms of L+1 | L green AND L+1 green AND L+1.lap_time_ms not NULL |
| next_wear_delta | percent | lap_feature.tyre_wear_delta_avg of L+1 | L and L+1 usable_for_degradation, same stint_id, wear_delta not NULL |
| next_fuel_kg | kg | lap_feature.fuel_consumed_kg of L+1 | L green AND L+1 green AND both fuel_consumed_kg not NULL |

Coverage (samples with a following lap):

```
{
  "totals": {
    "n_with_next": 394,
    "next_lap_time_ms": 326,
    "next_wear_delta": 326,
    "next_fuel_kg": 326
  },
  "by_track": {
    "Jeddah": {
      "n_with_next": 49,
      "next_lap_time_ms": 36,
      "next_wear_delta": 36,
      "next_fuel_kg": 36
    },
    "Melbourne": {
      "n_with_next": 57,
      "next_lap_time_ms": 53,
      "next_wear_delta": 53,
      "next_fuel_kg": 53
    },
    "Miami": {
      "n_with_next": 56,
      "next_lap_time_ms": 47,
      "next_wear_delta": 47,
      "next_fuel_kg": 47
    },
    "Montreal": {
      "n_with_next": 69,
      "next_lap_time_ms": 59,
      "next_wear_delta": 59,
      "next_fuel_kg": 59
    },
    "Sakhir (Bahrain)": {
      "n_with_next": 56,
      "next_lap_time_ms": 47,
      "next_wear_delta": 47,
      "next_fuel_kg": 47
    },
    "Shanghai": {
      "n_with_next": 55,
      "next_lap_time_ms": 41,
      "next_wear_delta": 41,
      "next_fuel_kg": 41
    },
    "Suzuka": {
      "n_with_next": 52,
      "next_lap_time_ms": 43,
      "next_wear_delta": 43,
      "next_fuel_kg": 43
    }
  }
}
```

Pit-lap wear resets are never wear targets. If a target had been mostly NULL it would have been dropped; all three were constructible.

## 4. Holdout split (a priori)

Calendar of the stored corpus = 2025 rounds 1–7:

Melbourne, Shanghai, Suzuka, Sakhir (Bahrain), Jeddah, Miami, Montreal

- **train** = Melbourne, Shanghai, Suzuka, Sakhir (Bahrain), Jeddah
- **validation** = Miami
- **test** = Montreal

This split was locked from calendar order, not from test error. Primary protocol remains LORO.

Train = 2025 rounds 1–5 (Melbourne, Shanghai, Suzuka, Sakhir, Jeddah); val = Miami; test = Montreal. Chosen a priori from calendar order, not from test MAE.

Validation (Miami):

| target | model | n | MAE | RMSE | MAE_s | MAE_ms |
| --- | --- | --- | --- | --- | --- | --- |
| next_lap_time_ms | naive_previous | 47 | 1043.191 | 1366.974 | 1.0432 | 1043.2 |
| next_lap_time_ms | naive_rolling | 47 | 1273.730 | 2745.157 | 1.2737 | 1273.7 |
| next_lap_time_ms | naive_compound | 47 | 1363.731 | 1911.881 | 1.3637 | 1363.7 |
| next_lap_time_ms | ridge | 47 | 1241.178 | 1598.838 | 1.2412 | 1241.2 |
| next_lap_time_ms | random_forest | 47 | 1725.147 | 2359.944 | 1.7251 | 1725.1 |
| next_lap_time_ms | hist_gradient_boosting | 47 | 2653.249 | 3295.894 | 2.6532 | 2653.2 |
| next_wear_delta | naive_previous | 47 | 0.169 | 0.204 | — | — |
| next_wear_delta | naive_rolling | 47 | 0.169 | 0.204 | — | — |
| next_wear_delta | naive_compound | 47 | 0.295 | 0.353 | — | — |
| next_wear_delta | ridge | 47 | 0.189 | 0.240 | — | — |
| next_wear_delta | random_forest | 47 | 0.192 | 0.251 | — | — |
| next_wear_delta | hist_gradient_boosting | 47 | 0.178 | 0.228 | — | — |
| next_fuel_kg | naive_previous | 47 | 0.029 | 0.034 | — | — |
| next_fuel_kg | naive_rolling | 47 | 0.020 | 0.024 | — | — |
| next_fuel_kg | naive_compound | 47 | 0.139 | 0.145 | — | — |
| next_fuel_kg | ridge | 47 | 0.023 | 0.026 | — | — |
| next_fuel_kg | random_forest | 47 | 0.049 | 0.054 | — | — |
| next_fuel_kg | hist_gradient_boosting | 47 | 0.054 | 0.059 | — | — |

Test (Montreal):

| target | model | n | MAE | RMSE | MAE_s | MAE_ms |
| --- | --- | --- | --- | --- | --- | --- |
| next_lap_time_ms | naive_previous | 59 | 621.051 | 997.352 | 0.6211 | 621.1 |
| next_lap_time_ms | naive_rolling | 59 | 878.610 | 1741.588 | 0.8786 | 878.6 |
| next_lap_time_ms | naive_compound | 59 | 19341.201 | 19430.023 | 19.3412 | 19341.2 |
| next_lap_time_ms | ridge | 59 | 1307.695 | 1705.433 | 1.3077 | 1307.7 |
| next_lap_time_ms | random_forest | 59 | 9119.322 | 9154.235 | 9.1193 | 9119.3 |
| next_lap_time_ms | hist_gradient_boosting | 59 | 9255.518 | 9283.066 | 9.2555 | 9255.5 |
| next_wear_delta | naive_previous | 59 | 0.087 | 0.119 | — | — |
| next_wear_delta | naive_rolling | 59 | 0.087 | 0.119 | — | — |
| next_wear_delta | naive_compound | 59 | 1.188 | 1.256 | — | — |
| next_wear_delta | ridge | 59 | 0.219 | 0.280 | — | — |
| next_wear_delta | random_forest | 59 | 0.194 | 0.262 | — | — |
| next_wear_delta | hist_gradient_boosting | 59 | 0.140 | 0.163 | — | — |
| next_fuel_kg | naive_previous | 59 | 0.016 | 0.021 | — | — |
| next_fuel_kg | naive_rolling | 59 | 0.013 | 0.018 | — | — |
| next_fuel_kg | naive_compound | 59 | 0.361 | 0.364 | — | — |
| next_fuel_kg | ridge | 59 | 0.022 | 0.026 | — | — |
| next_fuel_kg | random_forest | 59 | 0.224 | 0.224 | — | — |
| next_fuel_kg | hist_gradient_boosting | 59 | 0.232 | 0.233 | — | — |

## 5. Leave-one-race-out

Seven folds. Train = the other six races. **No test-session row in training.** Pooled metrics concatenate the seven test sets (each lap predicted exactly once).

Pooled LORO:

| target | model | n | MAE | RMSE | MAE_s | MAE_ms |
| --- | --- | --- | --- | --- | --- | --- |
| next_lap_time_ms | naive_previous | 326 | 863.960 | 1185.301 | 0.8640 | 864.0 |
| next_lap_time_ms | naive_rolling | 326 | 1112.521 | 2599.547 | 1.1125 | 1112.5 |
| next_lap_time_ms | naive_compound | 326 | 8794.340 | 10735.317 | 8.7943 | 8794.3 |
| next_lap_time_ms | ridge | 326 | 1696.538 | 2249.046 | 1.6965 | 1696.5 |
| next_lap_time_ms | random_forest | 326 | 3295.776 | 4690.736 | 3.2958 | 3295.8 |
| next_lap_time_ms | hist_gradient_boosting | 326 | 4618.833 | 6285.766 | 4.6188 | 4618.8 |
| next_wear_delta | naive_previous | 326 | 0.135 | 0.172 | — | — |
| next_wear_delta | naive_rolling | 326 | 0.135 | 0.172 | — | — |
| next_wear_delta | naive_compound | 326 | 0.501 | 0.647 | — | — |
| next_wear_delta | ridge | 326 | 0.179 | 0.223 | — | — |
| next_wear_delta | random_forest | 326 | 0.185 | 0.257 | — | — |
| next_wear_delta | hist_gradient_boosting | 326 | 0.198 | 0.271 | — | — |
| next_fuel_kg | naive_previous | 326 | 0.022 | 0.028 | — | — |
| next_fuel_kg | naive_rolling | 326 | 0.018 | 0.025 | — | — |
| next_fuel_kg | naive_compound | 326 | 0.127 | 0.170 | — | — |
| next_fuel_kg | ridge | 326 | 0.028 | 0.035 | — | — |
| next_fuel_kg | random_forest | 326 | 0.091 | 0.109 | — | — |
| next_fuel_kg | hist_gradient_boosting | 326 | 0.090 | 0.111 | — | — |

Best learned model vs naive (pooled):

- `next_lap_time_ms`: ridge MAE=1696.538 — still worse than naive
- `next_wear_delta`: ridge MAE=0.179 — still worse than naive
- `next_fuel_kg`: ridge MAE=0.028 — still worse than naive

## 6. ML metrics (pooled LORO)

See the table in §5. Lap-time MAE is also in seconds (`MAE_s`) and milliseconds (`MAE_ms`). Fuel is kg. Wear is percentage points of average tyre wear per lap.

## 7. Comparison with baseline

- Ridge **does not improve** on naive previous-lap for `next_lap_time_ms` (MAE 1696.538 vs 863.960 ms).
- Ridge **does not improve** on naive previous-lap for `next_wear_delta` (MAE 0.179 vs 0.135 percent).
- Ridge **does not improve** on naive previous-lap for `next_fuel_kg` (MAE 0.028 vs 0.022 kg).

On pooled LORO, **naive rolling mean** is the best fuel predictor (see §5), ahead of naive previous and of Ridge. For lap time and wear, **naive previous** is best. Learned models are **not** called “good” unless they beat naive previous on the same rows.

## 8. Results per race (LORO test fold)

| track | session_uid | n | lt naive s | lt ridge s | lt RF s | lt HGB s | wear naive | wear ridge | fuel naive | fuel ridge |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Melbourne | -4715357987510556745 | 53 | 1.0472 | 0.9644 | 3.8673 | 7.0506 | 0.117 | 0.122 | 0.023 | 0.020 |
| Shanghai | -4697599036954504297 | 41 | 1.0605 | 3.7704 | 3.0758 | 3.7073 | 0.163 | 0.163 | 0.023 | 0.026 |
| Jeddah | -1614456595997852986 | 36 | 0.9662 | 1.9226 | 1.0425 | 1.3655 | 0.155 | 0.233 | 0.022 | 0.044 |
| Suzuka | 2370231410238204587 | 43 | 0.8683 | 0.8482 | 1.0690 | 1.4162 | 0.151 | 0.127 | 0.021 | 0.020 |
| Montreal | 6150552979700733157 | 59 | 0.6211 | 0.9745 | 9.3531 | 11.9937 | 0.087 | 0.168 | 0.016 | 0.024 |
| Sakhir (Bahrain) | 6954570820955283546 | 47 | 0.5292 | 2.3975 | 0.5283 | 0.6531 | 0.128 | 0.282 | 0.019 | 0.039 |
| Miami | 7953282041055238750 | 47 | 1.0432 | 1.5215 | 1.7698 | 2.8017 | 0.169 | 0.174 | 0.029 | 0.024 |

Unseen-track LORO is a harsh test for **absolute** lap time. Models are allowed to use `lap_time_ms` at L so they can learn a residual; if they still lose to naive, that is reported.

## 9. Decision Engine

Separate module. ML never emits an action.

Version `phase4_de_v1`. Pit loss **18000.0 ms** (PHASE 2.1 typical clean stop, not fitted per race).

Weights (not optimised on these seven races):

```
{
  "box_tyre_benefit_age": 0.5,
  "box_tyre_benefit_wear": 0.8,
  "box_pit_loss": 1.5,
  "box_position_risk": 0.4,
  "stay_reference": 0.0,
  "push_pace": 1.0,
  "manage_tyre": 1.0,
  "manage_fuel": 1.0,
  "attack_close": 1.0,
  "attack_pace": 0.5,
  "defend_lead": 1.0,
  "defend_gap": 0.5
}
```

BOX vs STAY_OUT: STAY_OUT is the reference (score 0). BOX must beat 0 after `tyre_benefit_age + tyre_benefit_wear − pit_loss − position_risk`. PUSH / MANAGE / ATTACK / DEFEND are modes on top of staying out. If BOX is not selected and no mode clears `min_mode_score` (0.15), the action is STAY_OUT. Ties inside `tie_margin` prefer STAY_OUT.

NOT_AVAILABLE: non-green laps (outlap / inlap / pit / SC / untimed).

ATTACK/DEFEND use `end_position` and, when loaded, OBSERVED `avg_delta_to_front_ms` at L. Historical pit strategy is **not** an input.

## 10. Decisions produced

Replay rows: **401**. Green laps: **349**.

| action | count |
| --- | --- |
| ATTACK | 14 |
| DEFEND | 126 |
| MANAGE_TYRES | 11 |
| NOT_AVAILABLE | 52 |
| PUSH | 91 |
| STAY_OUT | 107 |

Per race:

- **Jeddah**: ATTACK=5, DEFEND=4, MANAGE_TYRES=7, NOT_AVAILABLE=10, PUSH=18, STAY_OUT=6
- **Melbourne**: DEFEND=52, NOT_AVAILABLE=3, PUSH=2, STAY_OUT=1
- **Miami**: DEFEND=19, NOT_AVAILABLE=7, PUSH=16, STAY_OUT=15
- **Montreal**: ATTACK=6, DEFEND=47, NOT_AVAILABLE=7, PUSH=4, STAY_OUT=6
- **Sakhir (Bahrain)**: ATTACK=1, DEFEND=2, MANAGE_TYRES=1, NOT_AVAILABLE=7, PUSH=2, STAY_OUT=44
- **Shanghai**: NOT_AVAILABLE=11, PUSH=42, STAY_OUT=3
- **Suzuka**: ATTACK=2, DEFEND=2, MANAGE_TYRES=3, NOT_AVAILABLE=7, PUSH=7, STAY_OUT=32

Always-STAY_OUT baseline counts: `{'STAY_OUT': 349, 'NOT_AVAILABLE': 52}`.

Historical strategy (eval-only): `{'HISTORICAL_STAY_OUT': 333, 'HISTORICAL_BOX': 32, 'HISTORICAL_NOT_GREEN': 29, 'HISTORICAL_UNKNOWN': 7}`.

BOX on green: 0. Historical BOX on green: 16. BOX and pit within next 3 laps: 0 (reference tally, **not** a correctness label). Engine did not BOX but history boxed: 16.

## 11. Confidence

Not a probability. Mean of:

1. Race State completeness ratio
2. Fraction of ML features that are non-NULL at L
3. `1 / (1 + train_MAE / scale)` with scale 1000 ms / 0.5 wear % / 0.15 kg
4. Margin between the top two action scores, clipped to [0, 1]

Mean confidence on replay: **0.847**. High train MAE lowers term 3.

## 12. Replay

```
python -m telemetry.decision_replay --all-races
python -m telemetry.decision_replay --session-uid <uid>
```

At lap L: `build_race_state` and `extract_features` receive only laps `1..L`. `decide()` is called. Evaluation is attached afterwards from the full session. Models for session S are the LORO bundle trained on the other six races.

## 13. Post-hoc evaluation

The evaluator may read L+1. The engine may not.

Observed fields: next lap time, green flag, wear delta, fuel, position, pit on L+1 / L+2 / window of 3, pace delta, position delta. Position delta is **descriptive** — a gain does not mark the decision correct.

Replay-time MAE (LORO Ridge vs naive, **only comparable green L+1**; pit resets excluded from wear):

```
{
  "next_lap_time_ms": {
    "n": 326,
    "mae_ridge": 1696.5380047628335,
    "mae_naive_previous": 863.9601226993865
  },
  "next_wear_delta": {
    "n": 326,
    "mae_ridge": 0.17902385798961676,
    "mae_naive_previous": 0.1351518404907977
  },
  "next_fuel_kg": {
    "n": 326,
    "mae_ridge": 0.027563469412737258,
    "mae_naive_previous": 0.021570552147239738
  }
}
```

Alignment of BOX with a later observed pit is a reference tally, not a correctness label. Position change is never used as a verdict.

## 14. Interesting cases

- `large_lap_time_error` Shanghai lap 20: {"kind": "large_lap_time_error", "track": "Shanghai", "lap": 20, "abs_error_ms": 13026.260328164557, "predicted_ms": 109791.26032816456, "actual_ms": 96765}
- `large_lap_time_error` Shanghai lap 49: {"kind": "large_lap_time_error", "track": "Shanghai", "lap": 49, "abs_error_ms": 9317.384593643903, "predicted_ms": 97460.6154063561, "actual_ms": 106778}
- `large_lap_time_error` Shanghai lap 54: {"kind": "large_lap_time_error", "track": "Shanghai", "lap": 54, "abs_error_ms": 7171.2157604581735, "predicted_ms": 103747.78423954183, "actual_ms": 110919}
- `large_lap_time_error` Shanghai lap 48: {"kind": "large_lap_time_error", "track": "Shanghai", "lap": 48, "abs_error_ms": 6873.599790302149, "predicted_ms": 96456.40020969785, "actual_ms": 103330}
- `large_lap_time_error` Montreal lap 1: {"kind": "large_lap_time_error", "track": "Montreal", "lap": 1, "abs_error_ms": 6301.400082648674, "predicted_ms": 81653.40008264867, "actual_ms": 75352}

## 15. Model failures

- `ridge` on `next_lap_time_ms` is worse than naive previous (MAE 1696.538 vs 863.960 ms).
- `random_forest` on `next_lap_time_ms` is worse than naive previous (MAE 3295.776 vs 863.960 ms).
- `hist_gradient_boosting` on `next_lap_time_ms` is worse than naive previous (MAE 4618.833 vs 863.960 ms).
- `ridge` on `next_wear_delta` is worse than naive previous (MAE 0.179 vs 0.135 percent).
- `random_forest` on `next_wear_delta` is worse than naive previous (MAE 0.185 vs 0.135 percent).
- `hist_gradient_boosting` on `next_wear_delta` is worse than naive previous (MAE 0.198 vs 0.135 percent).
- `ridge` on `next_fuel_kg` is worse than naive previous (MAE 0.028 vs 0.022 kg).
- `random_forest` on `next_fuel_kg` is worse than naive previous (MAE 0.091 vs 0.022 kg).
- `hist_gradient_boosting` on `next_fuel_kg` is worse than naive previous (MAE 0.090 vs 0.022 kg).

Random Forest / HGB on seven unseen-track folds often overfit absolute scale. Negative results are expected and are not hidden.

## 16. Dataset limits

- Seven races, one per track, player car only (`vehicle_idx` 21).
- LORO **is** a new circuit each fold. Residual models can still work; track-identity models would not.
- No remaining-lap / total-distance fuel window in Race State, so MANAGE_FUEL cannot use “fuel to the flag”.
- Safety Car and pit laps are excluded from targets; they are NOT_AVAILABLE at decision time.
- `is_valid` is not FIA validity.
- Dual in+out flags stay as stored.
- Gaps exist in `lap_feature` but were **not** used as ML features.
- n ≈ 326 labelled green→green pairs. That is enough for Ridge vs naive, not for a general Race Engineer.

## 17. Conclusion

These four claims are separate:

1. **ML vs baseline (lap time):** Ridge **does not improve** on naive previous-lap for `next_lap_time_ms` (MAE 1696.538 vs 863.960 ms).
2. **ML vs baseline (tyre):** Ridge **does not improve** on naive previous-lap for `next_wear_delta` (MAE 0.179 vs 0.135 percent).
3. **ML vs baseline (fuel):** Ridge **does not improve** on naive previous-lap for `next_fuel_kg` (MAE 0.028 vs 0.022 kg).
4. **Decision Engine produces decisions:** yes (401 replay rows). **Utility vs always-STAY_OUT:** The Decision Engine **produces decisions other than STAY_OUT** on some green laps (share=0.693, BOX=0). That is not statistical evidence of race-time utility with seven races; it is a proof-of-concept that the policy is not a constant. Ridge lost to naive previous on all three LORO targets, so PUSH/ATTACK/MANAGE scores that consume those predictions **do not constitute evidence of utility**.

Ridge **does not improve** on naive previous-lap for `next_lap_time_ms` (MAE 1696.538 vs 863.960 ms).
Ridge **does not improve** on naive previous-lap for `next_wear_delta` (MAE 0.179 vs 0.135 percent).
Ridge **does not improve** on naive previous-lap for `next_fuel_kg` (MAE 0.028 vs 0.022 kg).

This is a **proof of concept**, not a claim that the stack is ready to call a race.

## Example decision (first green lap with a non-STAY_OUT action, else last row)

```json
{
  "engine_version": "phase4_de_v1",
  "action": "DEFEND",
  "reason": "highest score among applicable modes (1.000)",
  "not_available_reason": null,
  "confidence": 0.9107830278906462,
  "confidence_parts": {
    "race_state_completeness": 1.0,
    "input_feature_fraction": 0.8846153846153846,
    "prediction_mae_quality": 0.7585167269472005,
    "action_score_margin": 1.0
  },
  "confidence_is_probability": false,
  "scores": {
    "STAY_OUT": {
      "expected_pace": 0.0,
      "track_position_value": 0.0,
      "tyre_degradation_cost": 0.0,
      "total": 0.0
    },
    "PUSH": {
      "expected_pace_benefit_s": -0.793901566565808,
      "wear_cost": 0.0,
      "total": -1.043901566565808
    },
    "MANAGE_TYRES": {
      "recent_degradation": 1.475,
      "predicted_degradation": 1.4298656646749228,
      "total": -0.5701343353250772
    },
    "MANAGE_FUEL": {
      "predicted_over_current_ratio": 0.9833278321259195,
      "total": -0.13667216787408065
    },
    "DEFEND": {
      "is_leader": 1.0,
      "positions_gained": 1,
      "total": 1.0
    },
    "NO_ACTION": {
      "total": 0.0
    }
  },
  "alternatives": [
    {
      "action": "STAY_OUT",
      "total": 0.0
    },
    {
      "action": "NO_ACTION",
      "total": 0.0
    },
    {
      "action": "MANAGE_FUEL",
      "total": -0.13667216787408065
    },
    {
      "action": "MANAGE_TYRES",
      "total": -0.5701343353250772
    },
    {
      "action": "PUSH",
      "total": -1.043901566565808
    }
  ],
  "applicable": [
    "STAY_OUT",
    "PUSH",
    "MANAGE_TYRES",
    "MANAGE_FUEL",
    "DEFEND",
    "NO_ACTION"
  ],
  "predictions": {
    "model_name": "ridge",
    "next_lap_time_ms": 86873.90156656581,
    "next_wear_delta": 1.4298656646749228,
    "next_fuel_kg": 1.3442091465161363,
    "naive_next_lap_time_ms": 86080.0,
    "naive_next_wear_delta": 1.475,
    "naive_next_fuel_kg": 1.3020000000000067,
    "train_mae": {
      "next_lap_time_ms": 772.1505425710644,
      "next_wear_delta": 0.11442475594153528,
      "next_fuel_kg": 0.017131898641233958
    }
  },
  "weights": {
    "box_tyre_benefit_age": 0.5,
    "box_tyre_benefit_wear": 0.8,
    "box_pit_loss": 1.5,
    "box_position_risk": 0.4,
    "stay_reference": 0.0,
    "push_pace": 1.0,
    "manage_tyre": 1.0,
    "manage_fuel": 1.0,
    "attack_close": 1.0,
    "attack_pace": 0.5,
    "defend_lead": 1.0,
    "defend_gap": 0.5
  },
  "pit_loss_ms": 18000.0,
  "lap_number": 2,
  "session_uid": "-4715357987510556745",
  "evaluation": {
    "next_lap_exists": true,
    "next_lap_time_ms": 84349,
    "next_green": true,
    "next_wear_delta": 1.6437499999999998,
    "next_fuel_kg": 1.3059999999999974,
    "next_end_position": 1,
    "next_pit": false,
    "next2_pit": false,
    "pit_within_next_3": false,
    "observed_pace_delta_ms": -1731,
    "observed_positions_gained_to_next": 0,
    "historical_strategy": "HISTORICAL_STAY_OUT",
    "always_stay_out_baseline": "STAY_OUT",
    "note": "observed_positions_gained_to_next is descriptive. A position gain does not mark the decision as correct."
  },
  "track": "Melbourne",
  "baseline_always_stay_out": "STAY_OUT"
}
```
