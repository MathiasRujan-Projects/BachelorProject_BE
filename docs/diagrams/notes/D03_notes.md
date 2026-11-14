# D03 Use case diagram

- **Placement:** Project Report §3.2, **Fig 3.1** (replaces Report Writer fig04). Final, set by the Report Writer 2026-11-14.
- **Files:** `src/D03_use_cases.puml` → `export/png/D03_use_cases.png`, `export/svg/D03_use_cases.svg`
- **Starting point:** Report Writer `/workspace/reports/diagrams/fig04_use_case_diagram.puml` (read-only). Actors, UC1–UC9, include/extend and secondary-actor links are kept as in F4.
- **Markers:** copied verbatim from the summary table in `/workspace/reports/use_cases.md` (e.g. UC1 "I (+AT via replay)", UC7 "I + AT (CI)", UC8 "AT on open PR only", UC9 "P"). Note: RW's own F4 `.puml` shortens some to "[I]"; D03 follows `use_cases.md` as instructed.
- **Time:** ≈ 15 min agent time.

## Additions (not in use_cases.md)
| UC | Marker | Evidence | Decision |
|---|---|---|---|
| UC10 Calibrate and compare personalised driver model (Phase 7) | "status per PM" | BE @287f213 `main.py` `/api/profile/models/calibrate` (l.1369), `/select` (l.1473), `/activate` → `refuse_activation` (l.1487), `/compare` (l.1492); FE @45c0e8f `ProfilePage` → `PersonalizedDriverModelPanel` | Drawn as a normal UC; marker left to PM |
| UC11 Plan pre-race strategy (Phase 10) | "pending verification" | BE @287f213 `main.py` `/api/race-engineer/prerace`, `/calculate`, `/game`, `/catalog`, `/live`, `/evaluate`, `/library` (l.519–693, `operational_promoted: False`); FE @45c0e8f `PreRaceStrategyPage` | **Separate removable layer**: dotted rectangle "Pending verification (Q13)" plus a preprocessor switch `!$SHOW_PHASE10` (set to `%false()` to drop the UC and its association in one edit) |

## Flags
- Q13 can be partly answered from code: Phase 10 routes and an FE page **do exist** at the baselines; they report `operational_promoted = false`. Whether this counts as "exposed" is for the PM/Dev Lead.
- UC10/UC11 need fully dressed descriptions in `use_cases.md` if kept (Report Writer's file; not edited here).
- Strict UML: secondary actors on the right, coloured association lines per actor, as in Plant & Go `usecase-1.png`.

## Round 4 — Grok accuracy review

No diagram change required. Grok confirmed UC10/UC11 routes exist (`main.py` L1157–1185 ml-readiness) and Phase 10 returns `operational_promoted: false`. Whether Phase 10 counts as "exposed in UI" stays a PM call, so UC11 keeps its removable "Pending verification (Q13)" layer. Re-exported unchanged.


Verified by Dev Lead 2026-11-14

## Round 5 — readability pass

No change to the source; re-rendered with Graphviz dot. At 15.8 × 24 cm, smallest text ≈ 7.4 pt (use-case labels ≈ 8.1 pt).
