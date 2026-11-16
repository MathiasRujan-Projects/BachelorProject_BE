# Phase 5 fixes — Build 2.1

## Scope

Strategy simulator, pit window, wear/stint modelling, `plan_for_pit`, unannounced-stop replan, **Phase 5 damage authority** (in-lap deferral, `damage_ack`, facts alignment), and P6 cliff **shadow trace** band.

Authority remains Phase 5 for optional BOX/STAY; severe damage is costed in `strategy_sim` (`repair_front_wing`).

## Before / after (Monza 27-lap 50% synthetic)

Baseline code at `feature/v2-orchestrator` **`7317099`** (same fixture via `telemetry/phase5_monza_fixture.py`, legacy replay loop in worktree).  
After metrics on this branch (`python -m telemetry.phase5_build21_backtest` → `docs/PHASE5_FIXES_BUILD21.json`).

| Metric | Before (`7317099`) | After (this PR) |
|--------|-------------------|-----------------|
| Plan legality (available laps, compound rule) | **1.0** (avg-wear fixture) | **1.0** |
| Wear cliff margin (new stints ≤ cliff − margin) | n/a | **1.0** |
| NOT_AVAILABLE laps | **2** | **1** (lap 27 — race over) |
| Unannounced stops | **1** | **2** (real stop + phantom lap 5 rule) |
| Lap 16 worst-corner rate error | n/a | **0.0** %/lap (48% @ age 10 → 4.36 %/lap) |

We do **not** claim the old 11-lap C5 final at 69% plan is legal; the cliff-margin filter removes those plans.

## Replay s3 (laps 22–26 BOX)

`s3_pit_stop` baseline updated: laps 22–26 show **BOX** when Phase 5 `box_now_cheaper` / in-window stop beats stay-out on the synthetic wear profile (not spurious DEFEND/MANAGE_TYRES). Compound change remains lap 28.

## Wear (Monza slice, C3 age 10)

Fixture lap 16: worst corner **48%** at tyre age 10. Live rate uses implied worst-corner level when deltas lag the level jump.

## Damage (item f)

- `damage_information_line` + score-4 radio (not priority-5 BOX) when Phase 5 is `STAY_OUT`.
- `damage_ack` requires explicit car/wing phrasing; tyre “feels fine” / plain “keep going” do not ack.

## P6 `forecast_tyre_cliff`

Shadow trace up to **8** laps (`FORECAST_TYRE_CLIFF_SHADOW_MAX_LAPS`); on-air speech still ≤3 laps.

## Validation

```bash
F1_RADIO_PLANNER=rules F1_PG_ENABLED=0 python -m unittest \
  tests.test_phase5_build21 tests.test_phase5_damage tests.test_phase5_review_outcomes \
  tests.test_race_distance_rules tests.test_feature_builder tests.test_pit_window -v
python -m telemetry.phase5_build21_backtest
python models/phase8/opponent_foundation_v1/run_safe_regression.py
```