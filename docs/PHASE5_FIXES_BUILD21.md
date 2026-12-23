# Phase 5 fixes — Build 2.1

## Scope

Strategy simulator cliff/wear caps, `plan_for_pit`, damage authority, honest backtest metrics.

## Wear cap (cliff 70%, default margin 8% → cap **62%**)

Margin sized so a C5 at ~6.9%/lap cannot complete a 10-lap final stint under the cap (≈69% projected). Every stint projection (including the **current** stint) must stay ≤ cap unless every legal plan violates it; then the least-bad plan is published with flag **`cliff_exceeded`** (box-now preference, minimum peak wear).

Cost model adds `wear_above_cap` ms (configurable `F1_WEAR_ABOVE_CAP_MS_PER_PCT`, default 800 ms per % over cap) plus existing cliff lap penalties.

## Before / after (Monza 27-lap 50%, baseline `7317099` worktree)

See `docs/PHASE5_FIXES_BUILD21.json` for exact rates. Summary:

| Metric | Notes |
|--------|--------|
| Raw best plan legality (two compounds, forced rule) | Scored on unfiltered enumerate + `COMPOUND_CHANGE_REQUIRED` |
| Wear cap compliance | Every stint ≤ 62% or plan flagged `cliff_exceeded` |
| NOT_AVAILABLE laps | Reduced vs baseline when plans remain under cap |
| Lap 15→16 worst-corner prediction | Out-of-sample error documented (fixture step at lap 16); no in-sample 0% claim |

Lap 16 **in-sample rate match** is not claimed; see `lap15_to_16_wear_prediction` in `docs/PHASE5_FIXES_BUILD21.json`.

## Validation

```bash
F1_RADIO_PLANNER=rules F1_PG_ENABLED=0 python -m unittest \
  tests.test_phase5_monza_cliff_table tests.test_phase5_review_outcomes \
  tests.test_phase5_build21 tests.test_phase5_damage -v
python -m telemetry.phase5_build21_backtest
python models/phase8/opponent_foundation_v1/run_safe_regression.py
```

## Replay s3 (Catalunya synthetic, 66-lap source, scenario through lap 30)

With wear-cap economics, processed Phase 5 **BOX on laps 21–27**; **box** radio on **21, 23, 25, 26, 27** (`tests/replay/baselines/s3_pit_stop.json`). Laps 22 and 24 are still BOX decisions but use other radio codes (`pit_window:target`, `position_lead`).