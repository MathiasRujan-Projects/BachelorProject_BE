# HANDOFF — diagrams for the Project Report — **BATCH FINAL**

D01(a) / D01b, D02, D03, D05, D08(a) / D08b and D18 are **final**. D10 is a **draft**.

Prepared 2026-11-14 ~18:55 Europe/Paris by the Dev Lead (Grok Bot executor). Content verified against Grok's accuracy review (Round 4); Round 5 changed layout and readability only; Round 6 split D08 into D08 + D08b (approved) and labelled the two D05 opponent_stint edges (Grok-confirmed).

## 1. Files to commit (exact list)

```
diagrams/README.md
diagrams/HANDOFF.md
diagrams/DIAGRAM_PLAN.md
diagrams/INVENTORY.md
diagrams/style/plantandgo.skin.puml
diagrams/src/D01_component_view.puml
diagrams/src/D01b_live_race_engineer.puml
diagrams/src/D02_authority_layers.puml
diagrams/src/D03_use_cases.puml
diagrams/src/D05_packet_table_map.puml
diagrams/src/D08_pit_decision_activity.puml
diagrams/src/D08b_pit_window_decide.puml
diagrams/src/D10_v2_component_draft.puml
diagrams/src/D18_domain_model.puml
diagrams/export/png/D01_component_view.png
diagrams/export/png/D01b_live_race_engineer.png
diagrams/export/png/D02_authority_layers.png
diagrams/export/png/D03_use_cases.png
diagrams/export/png/D05_packet_table_map.png
diagrams/export/png/D08_pit_decision_activity.png
diagrams/export/png/D08b_pit_window_decide.png
diagrams/export/png/D10_v2_component_draft.png
diagrams/export/png/D18_domain_model.png
diagrams/export/svg/D01_component_view.svg
diagrams/export/svg/D01b_live_race_engineer.svg
diagrams/export/svg/D02_authority_layers.svg
diagrams/export/svg/D03_use_cases.svg
diagrams/export/svg/D05_packet_table_map.svg
diagrams/export/svg/D08_pit_decision_activity.svg
diagrams/export/svg/D08b_pit_window_decide.svg
diagrams/export/svg/D10_v2_component_draft.svg
diagrams/export/svg/D18_domain_model.svg
diagrams/notes/D01_notes.md
diagrams/notes/D02_notes.md
diagrams/notes/D03_notes.md
diagrams/notes/D05_notes.md
diagrams/notes/D08_notes.md
diagrams/notes/D10_notes.md
diagrams/notes/D18_notes.md
```

Do **not** commit: `_src/` (scratch: code copies, round backups, trees, patches), `tools/` (PlantUML jar, JRE, micromamba + Graphviz env, local wrapper, `legibility.py` helper), or any clone of the code.

## 2. Status and figure numbers

All figure numbers are provisional; each figure is a separate file; the Report Writer renumbers.

| Diagram | Figure | Status |
|---|---|---|
| D01 | Fig 3.2(a) — system overview | Final |
| D01b | Fig 3.2(b) — live_race_engineer detail | Final |
| D02 | Fig 3.6 — decision authority and layers | Final |
| D03 | Fig 3.4 — use cases | Final |
| D05 | Fig 3.3 — UDP packet → table map | Final |
| D08 | Fig 3.7(a) — outer decision flow | Final |
| D08b | Fig 3.7(b) — pit_window.decide branches | Final |
| D18 | New figure in §3.2 (approved by the Project Director) | Final |
| D10 | Fig 3.11 — V2 component view | Draft — "Draft – to be frozen after M1 live test" |

D03 keeps UC11 (Phase 10) in a removable "Pending verification (Q13)" layer (`!$SHOW_PHASE10` switch in the source); whether Phase 10 counts as exposed in the UI is a PM call.

## 3. Evidence commits

| Repo / ref | Commit | Used for |
|---|---|---|
| BE `feature/race-engineer-baseline` | `287f2131c477` (Grok re-verified @`7e631d3`; compare shows only `tests/test_replay_tier.py` changed, so code line numbers are identical) | D01, D01b, D02, D03, D05, D08, D08b, D18 |
| FE `feature/race-engineer-ui-baseline` | `45c0e8f8a92e` | D01 (baseline race control, WebRTC path) |
| BE PR #40 `cursor/v2-live` | `b8e7449` — **evidence @b8e7449; PR head will move** (baseline merge `19e99c7` expected) | D10, V2 parts of D02/D18 (D18's DriverProposal was first read @`2e816d4`) |
| FE PR #8 `cursor/v2-live-audio-b96c` | `8522094` | D01 (talk route), D10 (RadioAudioBus, typed question) |
| Grok accuracy review | `/workspace/reports/diagram_check.md` (2026-11-14) | all notes ("Verified by Dev Lead 2026-11-14") |

## 4. Regenerate

Requirements: Java 17+ (tested with Adoptium JRE 21), PlantUML 1.2026.10 (`plantuml.jar`), Graphviz `dot` (tested 14.1.2), font Liberation Sans.

From the `diagrams/` folder:

```sh
DOT=$(command -v dot)          # or the path to your Graphviz dot binary
java -Djava.awt.headless=true -DPLANTUML_LIMIT_SIZE=16384 -DGRAPHVIZ_DOT="$DOT" \
     -jar plantuml.jar -tpng -o ../export/png src/*.puml
java -Djava.awt.headless=true -DPLANTUML_LIMIT_SIZE=16384 -DGRAPHVIZ_DOT="$DOT" \
     -jar plantuml.jar -tsvg -o ../export/svg src/*.puml
```

(`-o` is relative to each source file, hence `../export/...`.) The skin sets `skinparam dpi 150`. On the box the same is `tools/puml -tpng -o ../export/png src/*.puml` (wrapper pins the JRE, the jar and the conda-forge `dot`).

## 5. Readability at 16 cm print width (A4 column)

| Diagram | Print size | Smallest text |
|---|---|---|
| D01 | 16 × 20.1 cm | ≈ 7.8 pt |
| D01b | 16 × 14.3 cm | ≈ 7.4 pt (accepted) |
| D02 | 16 × 21.5 cm | ≈ 7.0 pt (accepted) |
| D03 | 15.8 × 24 cm | ≈ 7.4 pt |
| D05 | 13.2 × 24 cm | ≈ 7.1 pt (accepted) |
| D08 | 16 × 23.9 cm | ≈ 7.7 pt |
| D08b | 14.0 × 24 cm | ≈ 10.1 pt |
| D10 (draft) | 16 × 8.0 cm | ≈ 2.8 pt (too dense; redraw at freeze) |
| D18 | 16 × 22.6 cm | ≈ 6.6 pt (accepted) |

## 6. Resolved in Round 6

- D05 `opponent_stint` has two sources, labelled on the edges: packet 11 `history` (during the race) and packet 8 `classification` (end of race). Evidence: `telemetry/opponent_telemetry.py` `_observe_classification` (≈ L391–411, one `opponent_result` row per car plus one `opponent_stint` row per stint, `source='classification'`) and module docstring L12–13 (Grok-confirmed 2026-11-14).
- D08 split into D08 (outer flow) and D08b (pit_window.decide, L212–278).

## 7. Open points

- D10: re-verify on the new PR #40 head after the `19e99c7` merge, then freeze after the M1 live test and redraw with a numbered legend.
- Repo-doc wording fixes from Grok's review (`FULL ARCHITECTURE.md` L20/L30/L264–265, `live_race_engineer.py` L28 "optional") are outside this folder.
