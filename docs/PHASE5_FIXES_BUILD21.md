# Phase 5 fixes — Build 2.1

## Scope

Strategy simulator, pit window, wear/stint modelling, `plan_for_pit`, unannounced-stop replan events. Authority remains Phase 5 for BOX/STAY; no LLM in what-if paths.

## Before / after (Monza 27-lap 50% synthetic + audit baseline)

| Metric | Before (audit / Build 2.0) | After (Build 2.1) |
|--------|---------------------------|-------------------|
| Plan legality rate (Monza 27) | 0.55 (audit; illegal C5–C5–C5 allowed) | **0.963** (`phase5_build21_backtest`) |
| NOT_AVAILABLE laps (Monza 27) | 2 | **1** (final lap only; lap 20 stop stays available + provisional) |
| Unannounced stops detected | — | 2 (compound change at laps 20 + 21 path) |
| Monza 50% compound rule | `COMPOUND_RULE_UNKNOWN` | `standard_50%` + mandatory two compounds |
| Phantom pit counter stint | Extra 1-lap stint | Ignored unless compound/age change |
| Pit window vs `box_now_vs_stay_ms` | `delay_cost` only | In-window flip when boxing ≥ margin cheaper |

## New APIs

- `plan_for_pit(state: PlanForPitState, pit_lap, compound=None)` — legal compound recommendation, rest-of-race plan, delta vs baseline, worst-corner wear projection, calibration uncertainty, trace record.
- Orchestrator tool `plan_for_pit` (read-only; `F1_ENGINEER_V2_TOOLS=1`).
- `build_new_plan_event` + `new_plan_radio_line` — one-shot radio after unannounced stop (compound change / age reset).

## Validation

```bash
F1_RADIO_PLANNER=rules F1_PG_ENABLED=0 python -m unittest \
  tests.test_phase5_build21 tests.test_race_distance_rules tests.test_feature_builder \
  tests.test_pit_window tests.test_strategy_sim tests.test_strategy_model -v
python -m telemetry.phase5_build21_backtest
```

## Not changed (and why)

- **E0 / `forecast_tyre_cliff` on air**: persistence gate still fails on corpus; cliff stays shadow (documented in Build 2 launch pack).
- **V1 `repair_box_reasons` full removal**: In-lap pulser still observes damage; Phase 5 damage costing in sim exists but full driver-ack wiring is follow-up.
- **DB lap_feature worst-corner columns**: Worst-corner wear is computed in Python for Phase 5 snapshots; SQL still stores mean for legacy consumers.