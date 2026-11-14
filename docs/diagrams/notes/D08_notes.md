# D08 Phase 5 pit decision per completed lap (activity)

- **Placement:** Project Report §3.9, **Fig 3.8(a)** (outer flow, D08) and **Fig 3.8(b)** (pit_window.decide, D08b). Final, set by the Report Writer 2026-11-14. Behaviour diagram for the VIA "behaviour analysis" objective.
- **Files:** `src/D08_pit_decision_activity.puml` → `export/png/D08_pit_decision_activity.png`, `export/svg/D08_pit_decision_activity.svg`
- **Type:** UML activity diagram with partitions per module.
- **Status:** status per PM (Phase 5 pipeline; replay-tested per RW F5).
- **Time:** ≈ 25 min agent time (two layout iterations).

## Evidence (all BE @287f2131c477)
| Step | Evidence |
|---|---|
| Poll every 1 s; read failure = telemetry gap, not flashback | `live_race_engineer.py` `DEFAULT_POLL_S`, `LiveOrchestrator.tick` l.1643–1662 |
| Wait for official lap time, skip without decision | `tick` l.1696–1729 (`lap_record_disposition`, `_skip_without_decision`) |
| Race state, features, Phase 4 predictions | `process_completed_lap` l.1242–1263 |
| `strategy_for`: prior loaded, total laps, forecast | `strategy_for` l.1373–1384 |
| No clean lap → unavailable | `strategy_sim.simulate` l.687–690 |
| Compound rule | `resolve_compound_rule` l.362–412 |
| Enumerate 0–2 stops, min stint, sets, two-compound rule | `enumerate_plans` l.415+, `_rule_ok` l.320, `MAX_STOPS = 2`, `MIN_STINT_LAPS = 3` |
| Plan cost terms | `strategy_sim.py` docstring "Plan cost"; constants l.120–124 |
| Window U(k), cannot stop, mandatory/only_option, window_closing, hysteresis | `pit_window.decide` (pit_window.py ~l.200–265), `delay_cost` |
| Uncalibrated threshold 0 ("box when cheapest") | `pit_window.decide` `box_threshold_source` |
| Early-stint guard (< 4 laps, not mandatory, race > 5 laps) | `simulate` l.766–773, `EARLY_STINT_LAPS = 4`, `STANDARD_SHORT_RACE_LAPS = 5` |
| decision_engine: Phase 5 BOX, critical tyre ≥ 70 %, optional BOX suppressed | `decision_engine.decide` l.1087–1159 |
| Publish lap radio | `tick` l.1741–1754 (`radio_from_completed`, `publish_radio(kind="lap_radio")`) |

## Flags
- The calibrated threshold value (summary note "1311 ms") is not drawn: I did not re-read the calibration artefact this round.
- `decision_engine` also has a regulatory-only BOX (mandatory with no stay-out plan); it is folded into "Phase 5 strategy usable" for readability.

## Round 4 — Grok accuracy review applied

`pit_window.decide` is at `pit_window.py` L212–278 (partition title now cites it). Branch order now matches the code exactly:

1. Cost curve empty → STAY_OUT `no_feasible_plan` (L236–238) — **added**
2. Build window metadata (L239–261) — moved after the empty check
3. Stopping this lap not in curve → STAY_OUT `cannot_stop_this_lap` (L263–265)
4. `delay_cost is None` → BOX `mandatory` / `only_option` (L266–269)
5. Set `delay_cost_ms` (L270–271) — **added**
6. cost > `box_threshold_ms` → BOX `window_closing` (L272–273)
7. previous call BOX and cost > 0 → "BOX held (window_closing)" (L274–275) — reason renamed from "hysteresis"
8. else STAY_OUT `no_stop` / `in_or_before_window` (L276–277)

Uncalibrated threshold note confirmed (L234–235). decision_engine: critical branch relabelled `critical_tyre_condition: wear >= 70 % on a green lap` (L236–240, L1114–1115, `box_source` L1149–1150); suppression box shows `optional_box_suppressed` (L1155–1158). `regulatory_only` (L1092–1121) stays folded into "Phase 5 strategy usable", as Grok allowed.


Verified by Dev Lead 2026-11-14

## Round 5 — readability pass (no fact changes)

Consecutive steps merged into multi-line boxes (build state → Phase 4 → strategy_for; resolve rule → enumerate → cost), the two early-exit guards placed side by side (`if … elseif`), branch order in `pit_window.decide` unchanged (L212–278), long guard labels wrapped, note made floating. Graphviz dot. Height 3248 → 3145 px at a larger font (16–17 px); prints at 16 × 22.4 cm (fits one A4 portrait page), but the smallest text is only ≈ 5.0 pt because the six pit_window outcomes need the full width. Landscape does not help (the diagram is taller than wide). (Superseded by the Round 6 split below.)

## Round 6 — split approved: D08 (now Fig 3.8(a)) + D08b (now Fig 3.8(b))

Same facts, same evidence as Round 4/5; nothing added or removed across the pair.

- **D08** `src/D08_pit_decision_activity.puml` — outer flow: LiveOrchestrator tick → strategy_sim.simulate → decision_engine.decide → publish. `pit_window.decide` is one collapsed activity "pit_window.decide (see D08b)". Note keeps the SC / VSC / red-flag pointer to D02; the box-threshold sentence moved to D08b ("Box threshold: see D08b"). Print 16 × 23.9 cm, smallest text ≈ 7.7 pt.
- **D08b** `src/D08b_pit_window_decide.puml` — `pit_window.decide` with all branches, order exactly as `pit_window.py` L212–278 (Round 4 table above): empty curve → STAY_OUT `no_feasible_plan` (L236–238); window metadata (L239–261); L+1 not in curve → STAY_OUT `cannot_stop_this_lap` (L263–265); `delay_cost` None → BOX `mandatory`/`only_option` (L266–269); set `delay_cost_ms` (L270–271); cost > `box_threshold_ms` → BOX `window_closing` (L272–273); previous BOX and cost > 0 → BOX held `window_closing` (L274–275); else STAY_OUT `no_stop`/`in_or_before_window` (L276–277). Threshold note: calibrated value, otherwise 0 ms (L234–235). Uses `!pragma useVerticalIf on` (guards cascade down) so it fits the column. Print 14.0 × 24 cm, smallest text ≈ 10.1 pt.

Verified by Dev Lead 2026-11-14

