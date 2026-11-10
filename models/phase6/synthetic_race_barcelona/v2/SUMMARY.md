# Synthetic Barcelona Race Validation v2

Isolated evaluation. Synthetic sessions are **not** in production tables,
training data, ns1 validation, Phase 4 eval, or Driver DNA calibration.

## A. Git and environment
- Branch: `feature/synthetic-race-validation`
- HEAD: `9333cc5874a504902c8a65b00aee3780743c8b89`
- Generator: `synthetic_race_v2`
- Engine: `phase4_de_v4`
- Pit-window active: `v1`
- Pit-loss active: `v1`
- Config hash: `16b0185d19ace0f426f825b7613acf3d11e82c4152c2375a6af7cae6f8ee5eb8`
- ns1 promoted: `False`
- fp1 promoted: `False`
- Database: read-only SELECT for calibration and historical snapshots. No INSERT/UPDATE.

### Adapter limits
- No UDP, no live tyre_set packets (synthetic PitContext), no ElevenLabs voice.
- Radio uses plan_radio / plan_track_decision in memory; does not write models/phase4/race_brief.json.
- Damage cost is assumed_damage_cost(), not a per-session wing fit.
- Closed-loop driver_compliance=1.0 is deterministic full compliance for this evaluation; values below 1.0 skip optional Phase 5 BOX only (SC BOX still executes if legal).
- SC onset calls decide_under_track_status then plan_track_decision (live orchestration path).
- Synthetic PitContext depletes fitted sets after each executed stop; it never invents a set.
- previous_call hysteresis is passed into simulate, matching live_race_engineer.
- BOX after completed lap L executes as an in-lap at the end of L+1 only if L+1 < total_laps.

## B. Historical calibration
- Source session: `-2501946464933704248`
- Track: Catalunya
- Configured race distance: **66 laps** (session.total_laps_configured)
- Recorded laps / green / in-laps / SC flags: 66 / 59 / 4 / 3
- Start fuel: 79.30 kg; median green burn 1.155 kg/lap
- Residual SD: 1628.4 ms
- Wear rate by compound: `{'16': 1.15, '17': 2.3832500000000003, '18': 1.6904999999999992, '19': 1.377999999999999}`
- Age slope ms/lap by compound: `{'16': 334.5361863136859, '17': 120.00198475437588, '18': 125.65506499202554, '19': 53.12167630700773}`
- Slope source: `{'16': 'cross_race_median', '17': 'cross_race_median', '18': 'cross_race_median', '19': 'barcelona_clean_undamaged'}`
- Cross-race slope p25: `{'16': 302.61566666666596, '17': 83.80824999999871, '18': 46.78457142857114, '19': 62.6768461538461}`
- Cross-race slope p75: `{'16': 365.5108928571426, '17': 166.17690350877209, '18': 151.83849122807018, '19': 109.79314950980395}`
- Fuel-corrected intercept ms: `{'16': 82000.0, '17': 76974.93904573689, '18': 77065.46191507176, '19': 77113.28395939933}`
- Historical finish fuel: `4.858 kg`

### Before / after (v1 → v2)
- v1 C4 slope: `444.5` ms/lap
- v2 C4 slope: `120.0` ms/lap (source `cross_race_median`)
- v1 vs v2 fuel start: `79.30` → `79.30` kg
- v1 vs v2 fuel burn: `1.156` → `1.155` kg/lap
- v1 C4 slope 444 ms/lap was naive OLS on a wing-damaged 8-clean-lap stint; v2 does not use that stint as circuit ground truth.

### Learned
- start fuel 79.3 kg from Barcelona lap 1 (standing_start=True); this race finished with 4.858 kg remaining
- median green fuel_consumed_kg excluding start-affected laps
- median per-lap wear_delta by compound on green non-start laps
- driver-input means from lap_feature on non-pit laps
- total_laps_configured=66 from session metadata (full GP)
- C4 generator slope is NOT the v1 444 ms/lap naive OLS on the damaged short stint

### Assumed
- FUEL_EFFECT_MS_PER_KG=30 is a production Phase 5 assumption used only to fuel-correct historical lap times for slope estimation; generator pace still adds the same term (circular with Phase 5 on fuel, not on the C4 slope)
- style wear_scale and pace_offset for B/C/D (not identified from throttle vs wear)
- SC lap-time ×1.38 and wear ×0.45
- in-lap + pit-loss and out-lap +1800 ms
- empty-tank pace penalty 8000 ms/lap (not fitted)

### Fallbacks
- compound 16: no uncontaminated Barcelona stint with >=10 clean laps; using cross-race median 334.5 ms/lap (n=10, p25=302.6, p75=365.5)
- base pace for compound 16 used 82s (no fuel-corrected green laps)
- Barcelona compound 17 stint 1: clean=8 damaged=True naive_ols=42.0
- Barcelona compound 17 stint 2: clean=0 damaged=True naive_ols=None
- compound 17: no uncontaminated Barcelona stint with >=10 clean laps; using cross-race median 120.0 ms/lap (n=25, p25=83.8, p75=166.2)
- Barcelona compound 18 stint 5: clean=19 damaged=True naive_ols=151.8
- compound 18: no uncontaminated Barcelona stint with >=10 clean laps; using cross-race median 125.7 ms/lap (n=18, p25=46.8, p75=151.8)
- Barcelona compound 19 stint 3: clean=30 damaged=False naive_ols=53.1
- Barcelona compound 19 stint 4: clean=0 damaged=True naive_ols=None

### Limitations
- Single Barcelona race; C4 stint (laps 1–10) has standing start + wing damage and only 8 clean laps, so it is not used as circuit ground truth
- Recorded 66 laps vs configured 66
- Historical pits (wing lap 10, SC lap 43) are not cloned
- Generator slopes are a synthetic world, distinct from Phase 5's live prior+stint blend

## C. Four simulated races (Mode 1 fixed telemetry)

| Scenario | Laps | Scripted pits | Compounds | SC laps | Next-lap MAE ms | Wear MAE | Fuel MAE kg | BOX rec. entry | BOX flicker | Radio | Degraded |
|---|---:|---|---|---|---:|---:|---:|---|---:|---:|---:|
| A_normal | 66 | [28] | [{'stint_id': 1, 'compound': 17, 'name': 'C4'}, {'stint_id': 2, 'compound': 18, 'name': 'C3'}] | [] | 1112.5 | 0.104 | 0.024 | [28, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60] | 2 | 62 | 6 |
| B_aggressive | 66 | [18, 41] | [{'stint_id': 1, 'compound': 17, 'name': 'C4'}, {'stint_id': 2, 'compound': 19, 'name': 'C2'}, {'stint_id': 3, 'compound': 18, 'name': 'C3'}] | [] | 1654.0 | 0.088 | 0.033 | [] | 0 | 64 | 8 |
| C_smooth | 66 | [36] | [{'stint_id': 1, 'compound': 17, 'name': 'C4'}, {'stint_id': 2, 'compound': 18, 'name': 'C3'}] | [] | 490.9 | 0.082 | 0.029 | [22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36] | 1 | 61 | 6 |
| D_unpredictable | 66 | [24] | [{'stint_id': 1, 'compound': 17, 'name': 'C4'}, {'stint_id': 2, 'compound': 18, 'name': 'C3'}] | [18, 19, 20] | 1813.7 | 0.085 | 0.057 | [22, 23, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60, 61, 62, 64, 65] | 3 | 65 | 9 |

### A_normal
- Session uid: `-7110261100000000001`
- Actions: `{'ATTACK': 7, 'STAY_OUT': 20, 'MANAGE_TYRES': 4, 'DEFEND': 18, 'BOX': 13, 'NOT_AVAILABLE': 2, 'PUSH': 2}`
- Box sources: `{'phase5_strategy_sim': 60, 'phase4_degraded_no_optional': 6}`
- Forecast bias next-lap / wear / fuel: -66.0 ms / 0.002 / 0.000 kg
- Radio codes: `{'attack': 4, 'pace_drop': 3, 'quiet': 4, 'ahead_close': 6, 'manage_tyres': 2, 'pace_hold': 4, 'behind_close': 9, 'tyres_limit': 14, 'box': 1, 'pit_window:open': 2, 'pit_window:strategy_update': 5, 'pit_window:target': 2, 'pit_window:staying_out': 1, 'defend': 3, 'manage_watch': 1, 'position_lead': 3, 'push': 1, 'pit_window:expired': 1}`
- Illegality: `[]`

### B_aggressive
- Session uid: `-7110261100000000002`
- Actions: `{'STAY_OUT': 9, 'MANAGE_FUEL': 46, 'MANAGE_TYRES': 3, 'PUSH': 4, 'NOT_AVAILABLE': 4}`
- Box sources: `{'phase5_strategy_sim': 58, 'phase4_degraded_no_optional': 8}`
- Forecast bias next-lap / wear / fuel: -62.1 ms / 0.000 / 0.005 kg
- Radio codes: `{'quiet': 2, 'fuel_critical': 35, 'manage_tyres': 1, 'tyres_limit': 18, 'ahead_close': 2, 'manage_fuel': 2, 'pit_window:approaching': 1, 'pit_window:open': 1, 'pit_window:strategy_update': 1, 'push': 1, 'behind_close': 1, 'pit_window:target': 1}`
- Illegality: `[]`

### C_smooth
- Session uid: `-7110261100000000003`
- Actions: `{'STAY_OUT': 26, 'DEFEND': 11, 'PUSH': 3, 'ATTACK': 9, 'BOX': 15, 'NOT_AVAILABLE': 2}`
- Box sources: `{'phase5_strategy_sim': 60, 'phase4_degraded_no_optional': 6}`
- Forecast bias next-lap / wear / fuel: -107.0 ms / 0.001 / 0.001 kg
- Radio codes: `{'quiet': 5, 'defend': 5, 'pace_drop': 2, 'ahead_close': 7, 'push': 2, 'behind_close': 7, 'attack': 5, 'manage_watch': 2, 'pace_hold': 3, 'box': 15, 'pit_window:open': 2, 'pit_window:strategy_update': 6, 'pit_window:approaching': 1, 'pit_window:target': 2, 'pit_window:staying_out': 1, 'pit_window:expired': 1}`
- Illegality: `[]`

### D_unpredictable
- Session uid: `-7110261100000000004`
- Actions: `{'MANAGE_FUEL': 40, 'NOT_AVAILABLE': 5, 'BOX': 20, 'PUSH': 1}`
- Box sources: `{'phase5_strategy_sim': 57, 'phase4_degraded_no_optional': 5, 'phase4_critical_tyre': 4}`
- Forecast bias next-lap / wear / fuel: -270.2 ms / -0.004 / 0.033 kg
- Radio codes: `{'fuel_critical': 55, 'tyres_limit': 6, 'box': 2, 'quiet': 1, 'ahead_close': 1, 'manage_fuel': 1}`
- Illegality: `[]`

Mode 1 does **not** measure race-time benefit of BOX. The telemetry is fixed.

## D. Comparison (decision-engine actions)

| Scenario | PUSH | ATTACK | DEFEND | MANAGE_TYRES | MANAGE_FUEL | BOX | STAY_OUT | NOT_AVAILABLE |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A_normal | 2 | 7 | 18 | 4 | 0 | 13 | 20 | 2 |
| B_aggressive | 4 | 0 | 0 | 3 | 46 | 0 | 9 | 4 |
| C_smooth | 3 | 9 | 11 | 0 | 0 | 15 | 26 | 2 |
| D_unpredictable | 1 | 0 | 0 | 0 | 40 | 20 | 0 | 5 |

## E. Closed-loop (Mode 2)
BOX after completed lap L is executed as an in-lap at the **end of L+1**.

| Scenario | Executed pits | Compounds | Final time ms | Fuel finish kg | Wear @20 | Exhausted laps | BOX rec. | Flicker |
|---|---|---|---:|---:|---:|---:|---|---:|
| A_normal | [28] | [17, 19] | 5278479 | 2.96 | 50.7 | 0 | [28] | 1 |
| B_aggressive | [21, 59] | [16, 17, 19] | 5308558 | 0.00 | 63.4 | 1 | [21, 59] | 2 |
| C_smooth | [22] | [17, 19] | 5282549 | 5.35 | 39.7 | 0 | [22] | 1 |
| D_unpredictable | [18, 39, 53] | [16, 17, 18, 19] | 5455494 | 0.00 | 3.9 | 2 | [39, 53] | 2 |

### Smooth vs Normal first-stint diagnosis
- Race A executed pits `[28]`; wear at lap 20 `50.7%`.
- Race C executed pits `[22]`; wear at lap 20 `39.7%`.
- Phase 5 closed-loop stop laps differ between Normal and Smooth.
- Smooth wear is genuinely lower, but the first stop is **earlier**. That was not forced. `mandatory_stop=True` on **both** A and C from the two-compound rule (only C4 used; no-stop plans are illegal). It does **not** mean last legal opportunity (`last_stop` remains T-3). Race C's pit window collapsed to a singleton by lap 19; at completed lap 21 Phase 5 calls `window_closing` (box-now vs stay **-1.3 s**). Race A at the same lap stays out (window 22–28, box-now vs stay **+1.0 s**) and only boxes after lap 27 when its window shrinks to {28} (**-4.4 s**). The differentiator is the synthetic +140 ms pace offset / lower noise, not wear. Radio `Box, box` follows existing two-compound + window-closing policy, not a new defect.

### Policy comparison on Race A (same exogenous seed)

| Policy | Engineer model | Executed pits | Final time ms | Compounds |
|---|---|---|---:|---|
| fixed_laps | phase5_v2 | [28] | 5327658 | [17, 18] |
| wear_heuristic | phase5_v2 | [17, 43] | 5281465 | [17, 18, 19] |
| ns1 | ns1 | [28] | 5278479 | [17, 19] |
| phase5_v2 | phase5_v2 | [28] | 5278479 | [17, 19] |

**Circularity:** The generator uses the same 30 ms/kg fuel effect and a linear age-slope as Phase 5. Winning inside this world is not evidence on real F1 26 races. Generator C4 slope is a synthetic-world prior (cross-race median or clean Barcelona stint), not a copy of the live Phase 5 blend.

Simulation-derived final times are **not** empirical F1 26 race evidence.

## F. Sensitivity (Race A closed-loop, deterministic)
| Case | Executed pits | Final time ms | Fuel finish kg | Wear @20 |
|---|---|---:|---:|---:|
| c4_slope_60 | [28] | 5255799 | 2.96 | 50.7 |
| c4_slope_120 | [28] | 5278479 | 2.96 | 50.7 |
| c4_slope_180 | [21, 45] | 5296168 | 2.85 | 50.7 |
| fuel_burn_0p95 | [28] | 5282258 | 6.77 | 50.7 |
| fuel_burn_1p05 | [28] | 5274727 | 0.00 | 50.7 |
| fresh_pace_m200 | [28] | 5265279 | 2.96 | 50.7 |
| fresh_pace_p200 | [28] | 5291679 | 2.96 | 50.7 |
| pit_loss_0p85 | [21, 38, 57] | 5405160 | 2.90 | 50.7 |
| pit_loss_1p15 | [28] | 5278479 | 2.96 | 50.7 |

- BOX stop laps **move** with at least one uncertain parameter; treat the nominal stop lap as non-robust.

## G. Robustness
- Illegality flags: `[]`

## H. Radio
- Green-flag `plan_radio` is exercised in-memory.
- SC onset calls production `plan_track_decision` (importance 5, `track:decision:BOX`).
- ElevenLabs / live voice path is **untested**.
- `models/phase4/race_brief.json` is not written.
- Optional Phase 5 window BOX is remapped to STAY_OUT for spoken radio (expected).
- Cliff / unavailable-strategy BOX still speaks `Box, box` and outranks `fuel_critical` in `_PRIORITY`.
- A later green-lap `plan_radio` can speak `fuel_critical`; that is a **new** event, not suppression of the SC call.

## I. Defect triage (v1 findings)
- **C4 444 ms/lap — synthetic generator/calibration defect.** Naive OLS on a wing-damaged 8-clean-lap Barcelona C4 stint. Not Phase 5 live blending. Fixed in v2 hierarchy.
- **79.3 kg start fuel — expected historical observation**, not a generator invention. Barcelona lap 1 standing start; race finished ~4.9 kg. v1 B/D fuel crisis was 1.04 burn scale and D `fuel_start_scale=0.92`.
- **0.05 kg fuel clip — synthetic generator defect.** Removed; exhaustion is explicit with an 8000 ms empty-tank penalty (assumed).
- **BOX pit-entry lap 67 on a 66-lap race — proven production defect** in `telemetry/decision_engine.py` (`applicable_actions` / `decide` lacked `L+1 < total_laps`). Smallest fix: `pit_entry_before_finish`. Adapter also refuses illegal execution.
- **SC BOX not spoken — synthetic adapter defect.** Live path is `react_to_track_events` → `plan_track_decision`. v1 adapter only stored `sc_action`. v2 calls `plan_track_decision`.
- **Optional window BOX remapped to STAY_OUT — expected production radio behaviour.**
- **`fuel_critical` vs urgent BOX — expected:** `_PRIORITY` ranks `box` above `fuel_critical`. Optional BOX is not a `box` radio code. SC BOX is a separate track radio event.
- **Smooth and Normal same v1 pit lap — generator calibration defect** (fake 444 slope dominated). Re-evaluated in v2; not forced apart.
- **Mode 1 BOX trains after a missed stop — expected** (fixed telemetry).

## J. Trustworthiness for regression testing
- Safe for **isolation / leakage / pit-boundary / radio-path / no-DB-write** regressions.
- Not a substitute for real F1 26 races. Fuel effect 30 ms/kg is shared with Phase 5.
- C4 slope is a shrunk cross-race prior with p25–p75, not a precise Catalunya number.
- Do not feed these sessions into ML training, Driver DNA, or ns1 validation.

