# Build 2.3 codebase audit and cleanup report

**Repository:** Tiaszz-03/BachelorProject_BE  
**Frozen baseline:** tag `build-2.3` / commit `1d0676f6602831a6773cffc777ca90edc8e164fe` (feature/v2-orchestrator, 2026-11 Shanghai live polish)  
**Cleanup branch:** `cleanup/build-2.3-audit`  
**Audit date:** 2026-12-01  
**Scope:** Engineering audit, low/medium-risk housekeeping only. No change to strategy, ML artefacts, thresholds, radio rules, API contracts, or conversational behaviour.

## Executive summary

The backend is a mature FastAPI + telemetry monolith with ~441 Python modules, a 2 411-test safe regression suite, and heavy replay-based characterisation. AI-assisted development left duplicate utilities, root-level academic artefacts, and tracked editor backup files. This pass archives historical material, removes seven unused `.json.bak` map configs, deduplicates `_env_bool`, tightens `.gitignore`, and corrects a few misleading labels—without touching decision engines, orchestrator prompts, or model binaries.

## Deliverables index (brief §16)

| # | Deliverable | File |
| --- | --- | --- |
| 1 | Comprehensive audit | This file + linked sections |
| 2 | Cleaned branch | `cleanup/build-2.3-audit` |
| 3 | Directory trees | [REPOSITORY_TREES.md](REPOSITORY_TREES.md) |
| 4 | Removed/archived inventory | [REMOVED_AND_ARCHIVED.md](REMOVED_AND_ARCHIVED.md) |
| 5 | Simplified implementations | [SIMPLIFICATIONS.md](SIMPLIFICATIONS.md) |
| 6 | Comments and documentation | [COMMENTS_AND_DOCS.md](COMMENTS_AND_DOCS.md) |
| 7 | Dependencies and security | [DEPENDENCY_SECURITY.md](DEPENDENCY_SECURITY.md) |
| 8 | Validation baseline vs final | [VALIDATION_RESULTS.md](VALIDATION_RESULTS.md) |
| 9 | Independent review | [INDEPENDENT_REVIEW.md](INDEPENDENT_REVIEW.md) |
| 10 | Future Work register | [FUTURE_WORK.md](FUTURE_WORK.md) |
| 11 | Known issues and limitations | [KNOWN_ISSUES.md](KNOWN_ISSUES.md) |
| 12 | Academic submission readiness | [SUBMISSION_READINESS.md](SUBMISSION_READINESS.md) |

## Architecture snapshot (unchanged behaviour)

| Process / layer | Role |
| --- | --- |
| `main.py` + UDP listener | Ingest F1 26 packets, live state, HTTP/WS API |
| `telemetry.live_race_engineer` | Per-lap Phase 5 BOX/STAY_OUT authority → `race_brief.json` |
| `telemetry.radio_*` + ElevenLabs-Radio | Clip selection and delivery (rules or LLM planner) |
| `telemetry.engineer_v2.*` | Push-to-talk orchestration (shadow reads Phase 5; does not override) |
| `tests/` + replay harness | Contract and regression coverage |

See `docs/architecture/FULL ARCHITECTURE.md` for the 2026-11-10 deep dive (some route names may predate v2 additions; `README.md` and `AGENTS.md` are authoritative for freeze scope).

## Quantitative comparison

| Metric | Baseline `1d0676f` | After cleanup |
| --- | --- | --- |
| Git-tracked files | 888 | **908** (after removing audit helper scripts; see `REPOSITORY_TREES.md`) |
| Python `.py` files (tracked) | 441 | **442** (`git ls-files '*.py'`) |
| Python LOC (`wc -l` on `*.py`) | 153 795 | ~153 800 (net neutral; shared helper) |
| Root `requirements.txt` packages | 12 | 12 (unchanged) |
| Removed dependencies | — | 0 |
| Safe regression tests | 2411 run, 0 fail, 45 skip | Re-run on branch (see VALIDATION_RESULTS) |

## AI / overengineering findings (not implemented)

High-complexity areas (orchestrator, `strategy_sim`, replay contract, P6 live tick) were inspected and **left unchanged** because they encode regression fixes. Duplicated `_env_bool` was the only consolidation implemented. See [FUTURE_WORK.md](FUTURE_WORK.md) for refactor proposals.

## Critical component stance

Per brief §10: no edits to `decision_engine`, `pit_window`, `radio_orchestrator`, `engineer_v2` tool routing, ML training scripts, or replay assertion semantics in this PR.