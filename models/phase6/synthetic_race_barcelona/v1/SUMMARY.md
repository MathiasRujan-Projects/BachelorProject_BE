# Synthetic Barcelona Race Validation

Isolated evaluation. Synthetic sessions are **not** in production tables,
training data, ns1 validation, Phase 4 eval, or Driver DNA calibration.

## A. Git and environment
- Branch: `feature/synthetic-race-validation`
- HEAD: `9333cc5874a504902c8a65b00aee3780743c8b89`
- Generator: `synthetic_race_v1`
- Engine: `phase4_de_v4`
- Pit-window active: `v1`
- Pit-loss active: `v1`
- Config hash: `0c35360a6f66c7b71b7b8361b4a34b69d73597cced6b7e3e83da4f4416ca6a97`
- ns1 promoted: `False`
- fp1 promoted: `False`
- Database: read-only SELECT for calibration and historical snapshots. No INSERT/UPDATE.

### Adapter limits
- No UDP, no live tyre_set packets (synthetic PitContext), no ElevenLabs voice.
- Radio uses plan_radio in memory; does not write models/phase4/race_brief.json.
- Damage cost is assumed_damage_cost(), not a per-session wing fit.
- Closed-loop driver always executes a valid BOX at end of L+1; no driver refusal.
- SC handling calls decide_under_track_status (production SC module) at SC onset.
- Synthetic PitContext does not deplete tyre sets after a stop (adapter limit).
- previous_call hysteresis is passed into simulate, matching live_race_engineer.

## B. Historical calibration
- Source session: `-2501946464933704248`
- Track: Catalunya
- Configured race distance: **66 laps** (session.total_laps_configured)
- Recorded laps / green / in-laps / SC flags: 66 / 59 / 4 / 3
- Start fuel: 79.30 kg; median green burn 1.156 kg/lap
- Residual SD: 1617.4 ms
- Wear rate by compound: `{'16': 1.15, '17': 2.3832500000000003, '18': 1.6904999999999992, '19': 1.377999999999999}`
- Age slope ms/lap by compound: `{'16': 45.0, '17': 444.45908333333284, '18': 173.3125789473684, '19': 53.12167630700773}`
- Fuel-corrected intercept ms: `{'16': 82000.0, '17': 75393.12366666668, '18': 76441.1182368421, '19': 77113.28395939933}`

### Learned
- Barcelona green-lap fuel-corrected intercept and age slope by compound (OLS, n_stint-limited)
- median per-lap wear_delta by compound on green laps
- median green fuel_consumed_kg
- lap-time residual SD around the compound age line
- driver-input means from lap_feature on non-pit laps
- total_laps_configured=66 from session metadata (matches recorded max_lap=66; full GP, not 50%)

### Assumed
- FUEL_EFFECT_MS_PER_KG=30 (same production Phase 5 assumption; circular with the simulator)
- style wear_scale and pace_offset for B/C/D (not identified from throttle vs wear)
- SC lap-time ×1.38 and wear ×0.45 (not enough Barcelona SC green-pace pairs to fit)
- in-lap + pit-loss and out-lap +1800 ms
- traffic gap noise independent of tyre state

### Fallbacks
- slope for compound 16 used assumed 45 ms/lap (insufficient clean laps)
- base pace for compound 16 used 82s (no fuel-corrected green laps)
- non-Catalunya races (19 sessions) used only as unused reserve; Barcelona sample was sufficient for C4/C3/C2 wear and C4 pace

### Limitations
- Single Barcelona race (session -2501946464933704248); circuit effects are not cross-validated
- Recorded 66 laps vs configured 66; generator uses configured 66
- Historical pits include a wing change (lap 10) and SC stop (lap 43); those are NOT cloned
- Sector times are not stored on LapSnapshot; thirds of lap time are synthetic splits

## C. Four simulated races (Mode 1 fixed telemetry)

| Scenario | Laps | Scripted pits | Compounds | SC laps | Next-lap MAE ms | Wear MAE | Fuel MAE kg | BOX rec. entry | BOX flicker | Radio | Degraded |
|---|---:|---|---|---|---:|---:|---:|---|---:|---:|---:|
| A_normal | 66 | [28] | [{'stint_id': 1, 'compound': 17, 'name': 'C4'}, {'stint_id': 2, 'compound': 18, 'name': 'C3'}] | [] | 1119.6 | 0.104 | 0.024 | [22, 23, 24, 25, 26, 27, 28, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60, 61, 62] | 2 | 64 | 6 |
| B_aggressive | 66 | [18, 41] | [{'stint_id': 1, 'compound': 17, 'name': 'C4'}, {'stint_id': 2, 'compound': 19, 'name': 'C2'}, {'stint_id': 3, 'compound': 18, 'name': 'C3'}] | [] | 1667.8 | 0.088 | 0.035 | [58, 59, 60] | 1 | 64 | 8 |
| C_smooth | 66 | [36] | [{'stint_id': 1, 'compound': 17, 'name': 'C4'}, {'stint_id': 2, 'compound': 18, 'name': 'C3'}] | [] | 550.0 | 0.082 | 0.029 | [22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 57, 58, 59, 60] | 2 | 61 | 6 |
| D_unpredictable | 66 | [24] | [{'stint_id': 1, 'compound': 17, 'name': 'C4'}, {'stint_id': 2, 'compound': 18, 'name': 'C3'}] | [18, 19, 20] | 1695.5 | 0.085 | 0.058 | [22, 23, 24, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60, 61, 62, 63, 64, 65, 66, 67] | 1 | 65 | 9 |

### A_normal
- Session uid: `-7110261100000000001`
- Actions: `{'ATTACK': 7, 'STAY_OUT': 15, 'MANAGE_TYRES': 5, 'DEFEND': 14, 'BOX': 21, 'NOT_AVAILABLE': 2, 'PUSH': 2}`
- Box sources: `{'phase5_strategy_sim': 60, 'phase4_degraded_no_optional': 6}`
- Forecast bias next-lap / wear / fuel: -229.9 ms / 0.002 / 0.000 kg
- Radio codes: `{'attack': 4, 'pace_drop': 4, 'manage_tyres': 4, 'ahead_close': 9, 'quiet': 2, 'behind_close': 10, 'tyres_limit': 8, 'box': 7, 'pit_window:open': 2, 'pit_window:strategy_update': 5, 'pit_window:target': 3, 'pit_window:staying_out': 1, 'defend': 1, 'position_lead': 3, 'push': 1, 'pace_hold': 1, 'pit_window:expired': 1}`
- Illegality: `[]`

### B_aggressive
- Session uid: `-7110261100000000002`
- Actions: `{'STAY_OUT': 6, 'MANAGE_FUEL': 46, 'MANAGE_TYRES': 3, 'PUSH': 4, 'NOT_AVAILABLE': 4, 'BOX': 3}`
- Box sources: `{'phase5_strategy_sim': 58, 'phase4_degraded_no_optional': 8}`
- Forecast bias next-lap / wear / fuel: -168.8 ms / 0.000 / 0.007 kg
- Radio codes: `{'quiet': 2, 'fuel_critical': 36, 'manage_tyres': 1, 'tyres_limit': 18, 'ahead_close': 2, 'pit_window:approaching': 1, 'manage_fuel': 1, 'pit_window:strategy_update': 2, 'pit_window:open': 1, 'behind_close': 1, 'pit_window:target': 1}`
- Illegality: `[]`

### C_smooth
- Session uid: `-7110261100000000003`
- Actions: `{'STAY_OUT': 25, 'DEFEND': 11, 'ATTACK': 8, 'BOX': 19, 'NOT_AVAILABLE': 2, 'PUSH': 1}`
- Box sources: `{'phase5_strategy_sim': 60, 'phase4_degraded_no_optional': 6}`
- Forecast bias next-lap / wear / fuel: -306.3 ms / 0.001 / 0.001 kg
- Radio codes: `{'quiet': 5, 'defend': 5, 'pace_drop': 3, 'ahead_close': 8, 'behind_close': 7, 'attack': 5, 'manage_watch': 5, 'box': 15, 'pit_window:open': 2, 'pit_window:strategy_update': 6, 'pit_window:approaching': 1, 'pit_window:target': 2, 'pit_window:staying_out': 1, 'pit_window:expired': 1}`
- Illegality: `[]`

### D_unpredictable
- Session uid: `-7110261100000000004`
- Actions: `{'MANAGE_FUEL': 36, 'NOT_AVAILABLE': 5, 'BOX': 24, 'PUSH': 1}`
- Box sources: `{'phase5_strategy_sim': 57, 'phase4_degraded_no_optional': 5, 'phase4_critical_tyre': 4}`
- Forecast bias next-lap / wear / fuel: -265.6 ms / -0.004 / 0.034 kg
- Radio codes: `{'fuel_critical': 55, 'tyres_limit': 5, 'box': 3, 'quiet': 1, 'ahead_close': 1, 'manage_watch': 1}`
- Illegality: `[]`

Mode 1 does **not** measure race-time benefit of BOX. The telemetry is fixed.

## D. Comparison (decision-engine actions)

| Scenario | PUSH | ATTACK | DEFEND | MANAGE_TYRES | MANAGE_FUEL | BOX | STAY_OUT | NOT_AVAILABLE |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A_normal | 2 | 7 | 14 | 5 | 0 | 21 | 15 | 2 |
| B_aggressive | 4 | 0 | 0 | 3 | 46 | 3 | 6 | 4 |
| C_smooth | 1 | 8 | 11 | 0 | 0 | 19 | 25 | 2 |
| D_unpredictable | 1 | 0 | 0 | 0 | 36 | 24 | 0 | 5 |

## E. Closed-loop (Mode 2)
BOX after completed lap L is executed as an in-lap at the **end of L+1**.

| Scenario | Executed pits | Compounds used | Final time ms | BOX rec. | Flicker |
|---|---|---|---:|---|---:|
| A_normal | [22, 46] | [17, 18, 19] | 5320726 | [22, 46] | 2 |
| B_aggressive | [22, 49] | [17, 18, 19] | 5299682 | [22, 49] | 2 |
| C_smooth | [22, 46] | [17, 18, 19] | 5330005 | [22, 46] | 2 |
| D_unpredictable | [18] | [17, 19] | 5352769 | [66, 67] | 0 |

### Policy comparison on Race A (same exogenous seed)

| Policy | Engineer model | Executed pits | Final time ms | Compounds |
|---|---|---|---:|---|
| fixed_laps | phase5_v2 | [28] | 5415689 | [17, 18] |
| wear_heuristic | phase5_v2 | [17, 43] | 5296283 | [17, 18, 19] |
| ns1 | ns1 | [17, 54] | 5290726 | [17, 19] |
| phase5_v2 | phase5_v2 | [22, 46] | 5320726 | [17, 18, 19] |

**Circularity:** The generator uses the same 30 ms/kg fuel effect and a linear age-slope as Phase 5. Winning inside this world is not evidence on real F1 26 races.

Simulation-derived final times are **not** empirical F1 26 race evidence.

## F. Robustness
- Illegality flags: `[]`

## G. Radio
- `plan_radio` (production planner) is exercised in-memory.
- ElevenLabs / live voice path is **untested** in this adapter.
- `models/phase4/race_brief.json` is not written.
- SC BOX from `decide_under_track_status` is logged as `sc_action`; it does not replace the green-flag Decision Engine action or automatically emit a BOX radio line.

## H. Issues discovered (this run)
- **High — C4 OLS slope 444 ms/lap** is n=1 Barcelona (short/wing-affected stint). It dominates early BOX around lap 22 in A/C/D and closed-loop two-stops. Fragile, not a cross-validated circuit effect.
- **High — Historical start fuel 79.3 kg** at 1.156 kg/lap is tight for 66 laps; Race B/D spend most laps on MANAGE_FUEL / `fuel_critical` radio. May be first-snapshot fuel, not a full GP tank.
- **High — Race D closed-loop** executed only the SC stop (lap 18). Late cliff BOX at laps 66–67 was not executed (simulator refuses pits on the last two laps). Wear finished ~79% with fuel floored at 0.05 kg.
- **High — BOX after the flag:** Race D recommended pit entry lap 67 on a 66-lap race (critical-tyre BOX on the last completed lap).
- **Medium — Mode 1 BOX trains:** once the window closes, BOX is held for many laps because the fixed race never pits. That is expected in Mode 1, not flicker of a closed-loop driver.
- **Medium — `fuel_critical` radio (priority 5)** can outrank cliff BOX text. Production `plan_radio` behaviour; not changed here.
- **Medium — Phase 5 unusable when `box_now_vs_stay_s` is null** (plan `no stop` near the end) → degraded-mode cliff BOX even though a strategy payload exists.
- **Low — Catalunya pit-loss** used pooled fallback (`n_stops=0` on that track, 20855 ms).
- **Low — Generator fuel floor 0.05 kg** prevents true dry-out; fuel MAE on D is biased by that clip.
- **Adapter —** synthetic PitContext does not deplete sets; closed-loop always obeys BOX; no UDP/voice.

## I. Recommendations before Driver DNA
1. Phase 4 naive next-lap/wear/fuel ran on all four races; MAE is higher on B/D (noise/SC) than C. Quality indicator stayed ~0.76–0.94. NOT_AVAILABLE is confined to in-laps, out-laps and SC.
2. Phase 5 does react to C4 degradation (early window ~22) but the reaction is largely the n=1 444 ms/lap slope, not a style-specific wear model.
3. Closed-loop phase5_v2 used two dry compounds on A/B/C. D used C4+C2 after the SC stop (legal). No production strategy code was changed.
4. BOX after lap L executed at end of L+1 in closed-loop (verified in unit tests and Race A pits 22/46).
5. Radio planner is useful for window/tyre/fuel; voice untested; SC BOX radio is not wired in this adapter.
6. The engineer is conservative on C4 (BOX ~lap 22) and fuel-noisy when the historical tank is short. Smooth Race C still boxed at 22 in closed-loop — it did **not** extend the first stint.
7. Inside this circular simulator, wear-heuristic (5296.3 s) and ns1 (5290.7 s) beat phase5_v2 (5320.7 s) and the scripted one-stop (5415.7 s). That is **not** real-race evidence.
8. Before Driver DNA: treat Barcelona C4 slope as contaminated; do not use synthetic races for DNA calibration; consider a full-tank fuel prior separate from this session’s 79.3 kg start; wire SC BOX into the spoken radio path in the live orchestrator, not by changing Phase 5 maths.

