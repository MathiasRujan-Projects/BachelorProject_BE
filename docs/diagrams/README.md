# Diagrams — AI Personal Race Engineer for EA F1 26 (bachelor project)

PlantUML sources and exports for the Project Report figures. Style: Plant & Go look (`style/plantandgo.skin.puml`).

| ID | Figure (provisional, Report Writer renumbers) | Source | Status |
|---|---|---|---|
| D01 | Fig 3.2(a) System component view (overview) | `src/D01_component_view.puml` | Final |
| D01b | Fig 3.2(b) live_race_engineer detail | `src/D01b_live_race_engineer.puml` | Final |
| D02 | Fig 3.6 Decision authority and layers | `src/D02_authority_layers.puml` | Final |
| D03 | Fig 3.4 Use cases | `src/D03_use_cases.puml` | Final (UC11 in removable pending layer) |
| D05 | Fig 3.3 UDP packet → table map | `src/D05_packet_table_map.puml` | Final |
| D08 | Fig 3.7(a) Pit decision per lap, outer flow | `src/D08_pit_decision_activity.puml` | Final |
| D08b | Fig 3.7(b) pit_window.decide branches | `src/D08b_pit_window_decide.puml` | Final |
| D10 | Fig 3.11 V2 component view | `src/D10_v2_component_draft.puml` | **Draft – to be frozen after M1 live test** |
| D18 | New figure in §3.2 (PD-approved), conceptual domain model | `src/D18_domain_model.puml` | Final |

Each figure is a separate file.

- Exports: `export/png/*.png` (150 dpi) and `export/svg/*.svg`.
- Evidence per element: `notes/Dxx_notes.md` (D01b is covered in `notes/D01_notes.md`, D08b in `notes/D08_notes.md`).
- Status labels: only "status per PM", "Automated-tested (PR #40, not yet integrated)" and "Live data captured (recorded real sessions)" are used; no "Live-validated" label.
- Planning and history: `DIAGRAM_PLAN.md`; source inventory: `INVENTORY.md`; handoff and regeneration: `HANDOFF.md`.
