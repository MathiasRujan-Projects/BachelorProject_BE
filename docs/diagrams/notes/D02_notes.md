# D02 Decision authority and layers

- **Placement:** Project Report §3.9, **Fig 3.7**. Final, set by the Report Writer 2026-11-14.
- **Files:** `src/D02_authority_layers.puml` → `export/png/D02_authority_layers.png`, `export/svg/D02_authority_layers.svg`
- **Type:** layered component diagram.
- **Status labels:** V2 memory/proposals = "Automated-tested (PR #40, not yet integrated)" (prescribed). Data layer = "Live data captured (recorded real sessions)" (prescribed). Others: status per PM.
- **Time:** ≈ 20 min agent time.

## Evidence
| Element | Evidence |
|---|---|
| Phase 5 is the sole authority for optional BOX/STAY_OUT | `decision_engine.py` module docstring ("Live BOX / STAY_OUT uses Phase 5 when the simulator is usable…"); `live_race_engineer.py` docstring ("Phase 5 remains the only BOX/STAY_OUT authority") @287f213 |
| BOX scored from Phase 5, `box_source = phase5_strategy_sim` | `decision_engine.decide` l.1087–1154 |
| Safety paths: mandatory/repair BOX; critical tyre ≥ 70 % only when Phase 5 is unusable; in-lap damage repair BOX | `decision_engine.strategy_safety_box` l.243, `critical_tyre_condition` l.236, `WEAR_CLIFF_PCT = 70.0`; `live_race_engineer.InLapPulser.maybe_emit` l.983–990 (`repair_box_reasons` → `"BOX"`, source `in_lap_observed`) |
| Track events: sc_strategy reuses simulator; red_flag_strategy picks restart tyre | `live_race_engineer.track_decision` / `red_flag_decision`; `strategy_sim.simulate` docstring |
| Phase 4 predictions are inputs; live modes use naive baselines, Ridge is diagnostic | `decision_engine.py` docstring + `LIVE_EVAL_MODELS` |
| Estimators: forecast, pit_loss v1, pit_window v1 calibration, damage cost | `live_race_engineer.strategy_for`; `load_strategy_excluding`; `pit_window.load_for_model` |
| V2 confirmed proposal `adopted_by_strategy = false`, no write path | PR #40 @2e816d4 `engineer_v2/memory.py` l.227–265, `proposals.py` docstring + `FUTURE_STRATEGY_HOOK` |
| Phase 7 activation refused | `main.py` l.1487 `api_profile_models_activate → refuse_activation`; `models/phase7/personalization_lifecycle_v1/ARCHITECTURE.md` |
| Phase 10 `operational_promoted = false` | `main.py` l.519–546 (`/api/race-engineer/prerace`) |
| Phase 8 shadow output (`shadow_strategy.jsonl`), context only | `shadow_strategy_worker.py`; INVENTORY §2.8 |
| setup_advisor ranked below BOX | `decision_engine._decision_items` ("Setup never outranks BOX / NOT_AVAILABLE") |

## Notes / flags
- **Nuance vs RW README / F5 wording ("Phase 5 is the only arrow that authorises a pit call"):** the code also has BOX paths that are not Phase 5 optional calls (in-lap damage repair, critical-tyre degraded mode). D02 shows them explicitly as safety paths so the report does not over-claim. Report text should say "sole authority for optional BOX/STAY_OUT".
- **`FULL ARCHITECTURE.md` §1 is stale here:** it says "predict (Ridge)"; `decision_engine.py` @287f213 (`phase4_de_v4`) uses naive baselines for live mode scores.
- Phase 7/8/10 status buckets: status per PM.

## Round 4 — Grok accuracy review applied

| Change | Evidence |
|---|---|
| Safety box renamed "Safety BOX in decision_engine (not optional calls)": `strategy_safety_box` mandatory / only_option / repair (from the Phase 5 strategy dict); `critical_tyre_condition` wear >= 70 % on a green lap, scored when there is no Phase 5 BOX score (degraded-mode substitute). Removed "only when Phase 5 is unavailable" | `decision_engine.py` L243–254; `WEAR_CLIFF_PCT = 70.0` L47; L236–240; L1087–1088, L1110–1131; `box_source="phase4_critical_tyre"` L1149–1150; `regulatory_only` L1092–1098 |
| New component `InLapPulser.repair_box_reasons` (in-lap damage repair BOX, bypasses decision_engine, feed kind damage); edges TelemetryState → InLapPulser → race_brief/live_messages | `live_race_engineer.py` L11–13, L983–1007, publish `kind="damage"` L1015; `race_engineer_message.py` L392–418; does not use `pit_window.decide` |
| `P5 → SAFE` edge labelled "mandatory / only_option / repair flags" | L243–254 |
| Kept "SOLE authority for OPTIONAL BOX / STAY_OUT" (legend updated to match) | docstring L11–14; `optional_box_suppressed` L1155–1158 |
| `radio_orchestrator` label: GPT by default for lap_radio + damage, else rules | `radio_orchestrator.py` L27, L31–33, L200–203, L270–272 |
| Ridge diagnostics-only note unchanged (confirmed) | `live_race_engineer.py` L1258–1259; naive baselines `decision_engine.py` L7–9, L49–54 |


Verified by Dev Lead 2026-11-14

## Round 5 — readability pass (no fact changes)

Long component labels moved verbatim into a numbered legend [1]–[12]; layers stacked top-down (Data → Estimators → Decision → Communication, Advisory beside Communication), advisory arrows point up into the decision layer. Graphviz dot. At 16 cm wide: 21.5 cm tall, smallest text ≈ 7.0 pt.
