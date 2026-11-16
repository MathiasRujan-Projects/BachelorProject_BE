# Phase 5 fixes — Build 2.1

## Scope

Strategy simulator, pit window, wear/stint modelling, `plan_for_pit`, unannounced-stop replan, **Phase 5 damage authority** (in-lap deferral, `damage_ack`, facts alignment), and P6 cliff **shadow trace** band.

Authority remains Phase 5 for optional BOX/STAY; severe damage is costed in `strategy_sim` (`repair_front_wing`).

## Before / after (Monza 27-lap 50% synthetic)

| Metric | Before (audit / Build 2.0) | After (Build 2.1) |
|--------|---------------------------|-------------------|
| Plan legality (available laps only) | 0.55 (illegal C5 final stints) | **1.0** |
| NOT_AVAILABLE laps | 2 | **1** (lap 27: race over / no feasible plan — expected) |
| Call flips | — | 0 |
| Unannounced stops | — | 2 |
| Monza 50% compound rule | `COMPOUND_RULE_UNKNOWN` | `standard_50%` |

**Legality metric:** `plan_legality_rate_available` uses `_rule_ok` on the best plan’s stop compounds vs session rule. The old `n_stops >= 0` check wrongly reported **0.963**; laps with `available=false` are excluded from the rate.

## Wear (Monza slice, C3 age 10)

Observed worst-corner wear in the fixture lap 16: **FL 48 / FR 17 / RL 43 / RR 33** (worst **48%**). Simulator uses `wear_worst_end` on `LapSnapshot`. No **10-lap C5** final stint on the 27-lap 50% profile after compound enforcement.

## Damage (item f)

- `InLapPulser`: optional call from Phase 5 brief (`strategy.call`), not V1 `repair_box_reasons` forcing BOX.
- Damage radio: **once per incident**, re-airs only if damage **worsens**; `damage_ack` (conversation / tool `set_damage_ack`) suppresses nag.
- `get_race_facts.action` follows `strategy.call` when the brief is fresh.
- Monza replay: wing **51% lap 1** — action tracks Phase 5 (`tests/test_phase5_damage.py`).

## P6 `forecast_tyre_cliff` (item h)

**Why zero shadow candidates in race:** detector returned `cliff_band_clear` when `tyre_laps_to_cliff > 3` — no row was appended to shadow `candidates[]`.

**Fix:** shadow trace logs candidates up to **8** laps (`FORECAST_TYRE_CLIFF_SHADOW_MAX_LAPS`); on-air speech stays gated to **≤3** laps and E0.

## Real replay fixtures (no DB)

Repo holds **trimmed** `tests/replay/real/*.json` slices (not full 100% races in git).  
`python -m telemetry.phase5_build21_backtest` replays all of them via `REAL_PROCESSED` → `LapSnapshot` and writes aggregate metrics to `docs/PHASE5_FIXES_BUILD21.json`.

For full processed races use `telemetry/replay/processed.py` + local `export_db` folders (see `tests/replay/real_processed.py`).

## New APIs

- `plan_for_pit`, `build_new_plan_event`, orchestrator `set_damage_ack`
- `telemetry/phase5_damage.py` — ack store, in-lap action, driver phrase hook

## Validation

```bash
F1_RADIO_PLANNER=rules F1_PG_ENABLED=0 python -m unittest \
  tests.test_phase5_build21 tests.test_phase5_damage tests.test_race_distance_rules \
  tests.test_feature_builder tests.test_pit_window -v
python -m telemetry.phase5_build21_backtest
python models/phase8/opponent_foundation_v1/run_safe_regression.py
```