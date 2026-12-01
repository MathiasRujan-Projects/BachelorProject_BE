# Future Work register (not implemented)

| ID | Description | Component | Why excluded from freeze |
| --- | --- | --- | --- |
| FW-01 | Consolidate `scripts/start_live_test*.ps1` / `launch_build21.ps1` | DevOps | Risk of wrong env flags for live kits |
| FW-02 | Move `validate_e2e.py` to `scripts/archive/` with guard | Testing | Owner workflow dependency |
| FW-03 | Neutral `telemetry/db_rows.py` for MySQL/PG row mapping | `pg_sink` | Import graph change on hot path |
| FW-04 | Pin `joblib` explicitly | deps | Version policy during freeze |
| FW-05 | Optional `requirements-dev.txt` for pillow/notebook stack | deps | Changes default install story |
| FW-06 | Refresh `FULL ARCHITECTURE.md` vs v2 orchestrator routes | Docs | Large doc merge; behaviour N/A |
| FW-07 | Weather/forecast in strategy costs (grey in diagrams) | Phase 5/8 | Planned feature, not built |
| FW-08 | Remove `cryptography` if MySQL SSL unused in practice | Security hygiene | Needs live MySQL verification |
| FW-09 | `.env.example` template without secrets | Onboarding | Requires owner-approved var list |
| FW-10 | Deep dead-code pass on CLI-only `telemetry/*_study.py` | Maintenance | High false-positive risk |
| FW-11 | Rename FastAPI `info.title` to **F1 26 Telemetry Bridge** | `main.py` OpenAPI metadata | Treated as API contract metadata during freeze; reverted in audit fix pass |
| FW-12 | Point `feature_validator` default `--write-report` to `docs/archive/validation/` | CLI only | Would change default write location vs baseline root path |
| FW-13 | Align PHASE 3/4 regeneration output with `docs/archive/validation/` | `race_state.py`, `decision_replay.py` | Would change CLI write paths; document only until post-submission |

See also `docs/project-management/PROJECT_STATUS.md` and `docs/project-management/MASTER_ROADMAP.md`.