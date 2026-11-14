# Diagrams — AI Personal Race Engineer for EA F1 26 (bachelor project)

PlantUML sources and exports for the Project Report figures. Style: Plant & Go look (`style/plantandgo.skin.puml`).

| Figure | Diagram | Source | Status |
|---|---|---|---|
| 3.1 | D03 — use cases | `src/D03_use_cases.puml` | Final |
| 3.2 | D18 — conceptual domain model (PD-approved) | `src/D18_domain_model.puml` | Final |
| 3.3(a) | D01 — system component view, overview | `src/D01_component_view.puml` | Final |
| 3.3(b) | D01b — live_race_engineer detail | `src/D01b_live_race_engineer.puml` | Final |
| 3.4 | Report Writer F2 — UDP flow | (Report Writer) | — |
| 3.5 | D05 — UDP packet → table map | `src/D05_packet_table_map.puml` | Final |
| 3.6 | Report Writer F8 — ML pipeline | (Report Writer) | — |
| 3.7 | D02 — decision authority and layers | `src/D02_authority_layers.puml` | Final |
| 3.8(a) | D08 — pit decision per lap, outer flow | `src/D08_pit_decision_activity.puml` | Final |
| 3.8(b) | D08b — pit_window.decide branches | `src/D08b_pit_window_decide.puml` | Final |
| 3.9 | Report Writer F5 — pit sequence | (Report Writer) | — |
| 3.10 | Report Writer F6 — PTT V1 | (Report Writer) | — |
| 3.11 | Report Writer F7 — V2 sequence | (Report Writer) | — |
| 3.12 | D10 — V2 component view | `src/D10_v2_component_draft.puml` | **Draft – to be frozen after M1 live test** |
| 3.13 | Report Writer F10 — testing | (Report Writer) | — |
| A.1 | Report Writer F3 — data model | (Report Writer) | — |
| A.2 | Report Writer F9 — module view | (Report Writer) | — |

Figure numbers are final, set by the Report Writer 2026-11-14. Each figure is a separate file. No figure number is drawn inside any PNG/SVG (numbers live in the report captions only).

Repo copy: `docs/diagrams/` in BE PR #49 — https://github.com/Tiaszz-03/BachelorProject_BE/pull/49 (head `41e27f9`).

- Exports: `export/png/*.png` (150 dpi) and `export/svg/*.svg`.
- Evidence per element: `notes/Dxx_notes.md` (D01b is covered in `notes/D01_notes.md`, D08b in `notes/D08_notes.md`).
- Status labels: only "status per PM", "Automated-tested (PR #40, not yet integrated)" and "Live data captured (recorded real sessions)" are used; no "Live-validated" label.
- Planning and history: `DIAGRAM_PLAN.md`; source inventory: `INVENTORY.md`; handoff and regeneration: `HANDOFF.md`.
