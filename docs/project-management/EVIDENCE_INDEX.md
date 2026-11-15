# EVIDENCE_INDEX

**Owner:** Project Director (Bachelor Project Manager bot)  
**Last synced:** 2026-11-15 09:00 Europe/Paris, against frozen Build 1 BE baseline `3ccef674` (tag `build-1`) / FE ui-baseline `7d9bfc69` (tag `build-1`). Isolated orchestrator: `feature/v2-orchestrator` `@115cb27d` (feeds Build 2 / M-B2).

Links use BE branch `feature/race-engineer-baseline` (`3ccef674`) or FE `feature/race-engineer-ui-baseline` (`7d9bfc69`) unless a PR, tag, or Actions URL is given. This is an index, not the evaluation write-up itself.

## ML evaluation

| Item | Where | Notes |
| --- | --- | --- |
| Phase 4 metrics | [feature/race-engineer-baseline/models/phase4/metrics.json](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/models/phase4/metrics.json) | Committed metrics; write-up for the report still needed. |
| Phase 4 eval packs (10 Nov 2026) | [eval_de_correctness_2026-11-10](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/race-engineer-baseline/models/phase4/eval_de_correctness_2026-11-10), [eval_driving_modes_2026-11-10](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/race-engineer-baseline/models/phase4/eval_driving_modes_2026-11-10), [eval_full_corpus_2026-11-10](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/race-engineer-baseline/models/phase4/eval_full_corpus_2026-11-10), [eval_residual_2026-11-10](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/race-engineer-baseline/models/phase4/eval_residual_2026-11-10) | Folders on baseline. |
| Phase 4 feature list / config | [feature_list.json](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/models/phase4/feature_list.json), [config.json](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/models/phase4/config.json) | |
| Phase 5 metrics and training manifest | [metrics.json](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/models/phase5/metrics.json), [train_manifest.json](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/models/phase5/train_manifest.json), [config.json](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/models/phase5/config.json), [v1/](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/race-engineer-baseline/models/phase5/v1) | Large metrics file (~236 KB). Write-up still needed. |
| Tyre-degradation feasibility notebook | [ml/tyre_deg_feasibility.ipynb](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/ml/tyre_deg_feasibility.ipynb) | Notebook-only deps in [ml/requirements.txt](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/ml/requirements.txt). |
| Trained binaries | gitignored (`*.pkl`, `*.joblib`) | Not in Git; say so in the report if examiners need them. |

## Phase validation docs

| Item | Where | Notes |
| --- | --- | --- |
| Phase 2.1 | [PHASE_2_1_VALIDATION.md](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/PHASE_2_1_VALIDATION.md) | On baseline and `main`. |
| Phase 3 | [PHASE_3_VALIDATION.md](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/PHASE_3_VALIDATION.md) | |
| Phase 4 | [PHASE_4_VALIDATION.md](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/PHASE_4_VALIDATION.md) | Supplement with the metrics/eval folders above. |
| Phase 5 validation markdown | — | **Gap:** no `PHASE_5_VALIDATION.md` at the repo root. |
| Full architecture | [FULL ARCHITECTURE.md](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/FULL%20ARCHITECTURE.md) | |

## Test suites and latest counts

| Item | Where | Result |
| --- | --- | --- |
| Safe regression at frozen Build 1 (BE `3ccef674`) | [run_safe_regression.py](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/models/phase8/opponent_foundation_v1/run_safe_regression.py) | **1667 ran, 1625 passed, 0 failed, 0 errors, 42 skipped** — cited from [BUILD1_LAUNCH_PACK.md](BUILD1_LAUNCH_PACK.md) at the tagged commit, with `F1_RADIO_PLANNER=rules`, `F1_PG_ENABLED=0`, no DB. Also: `test_engineer_v2*.py` **178/178**; `test_radio*.py` **107 passed, 34 skipped** (ElevenLabs library not on CI VM). |
| BE unit/integration tests | [tests/](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/race-engineer-baseline/tests) | 88 entries on baseline, including replay and fixtures. |
| Replay fixtures (small) | [tests/fixtures/](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/race-engineer-baseline/tests/fixtures) | `austria_red_flag_recovery.json`, `barcelona_gap_recovery.json`. |
| Slow replay tier | `python scripts/run_replay_tier.py` (see [AGENTS.md](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/AGENTS.md)) | Latest slow-tier transcript: Unknown — needs Development Lead confirmation. |
| FE radio tests | [race-radio.test.js](https://github.com/Tiaszz-03/BachelorProject_FE/blob/feature/race-engineer-ui-baseline/race-radio.test.js) on ui-baseline (tag `build-1`, FE #8 merged) | **40/40** at FE `7d9bfc69`, cited from the Build 1 launch pack (`node --test race-radio.test.js`). |
| FE analytics tests | `analytics-dashboard/package.json` | **Gap:** no test script. |

## Replay validation

| Item | Where |
| --- | --- |
| Replay procedure and fidelity notes | [docs/REPLAY.md](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/docs/REPLAY.md) (baseline only; not on `main`) |
| Replay implementation | [telemetry/replay/](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/race-engineer-baseline/telemetry/replay) |
| Scenarios, baselines, expectations, real/processed assets | [tests/replay/](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/race-engineer-baseline/tests/replay) — `scenarios/`, `baselines/`, `expectations/`, `captures/`, `real/`, `real_scenarios/`, `real_processed.py` |
| Agent rules for replay | [AGENTS.md](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/AGENTS.md) |
| Merged Wave 3 PRs | [#23](https://github.com/Tiaszz-03/BachelorProject_BE/pull/23)–[#31](https://github.com/Tiaszz-03/BachelorProject_BE/pull/31) (see [PROJECT_STATUS.md](PROJECT_STATUS.md)) |
| Raw recordings / DB exports | gitignored (`recordings/`, `replay_exports/`) — not in Git |

## CI runs

| Item | Where | Notes |
| --- | --- | --- |
| Workflow | [replay.yml](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/.github/workflows/replay.yml) | Push/PR on `feature/race-engineer-baseline`, and (since [#53](https://github.com/Tiaszz-03/BachelorProject_BE/pull/53)) also on `feature/v2-orchestrator` and P6 branches. Python 3.11, no secrets, no database service. |
| Latest green run on frozen Build 1 baseline `3ccef674` | [Actions run 43629023404](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43629023404) | 14 Nov 2026, 19:52 Europe/Paris, after #51. Conclusion: success. |
| Latest green run on isolated orchestrator `115cb27d` | [Actions run 43668359145](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43668359145) | 15 Nov 2026, 03:33–03:35 Europe/Paris, after #73. Conclusion: success. |
| Intermediate PR-head failures (later superseded) | e.g. runs 145–146, 171–172, 178–181, 195–198 | 14–15 Nov failures on `cursor/p6-*` heads; later merge commits on `feature/v2-orchestrator` are green. |
| FE Actions | — | **Gap:** no workflows, 0 runs. |
| Orchestrator safe-regression count at tip `115cb27d` (after #73) | Development Lead recorded run | **1849 ran, 1799 passed, 0 failed, 8 pre-existing env errors, 42 skipped** (`F1_RADIO_PLANNER=rules`, `F1_PG_ENABLED=0`). Tip CI is also green ([run 43668359145](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43668359145)). Earlier [#67](https://github.com/Tiaszz-03/BachelorProject_BE/pull/67) body count: **1823 passed / 0 failed / 0 errors / 42 skipped** on head `d7c1f03`. |

## Live testing evidence

| Item | Where | Notes |
| --- | --- | --- |
| V2 live EA F1 26 session | — | **None.** V2 is not Live-validated. This is the main product-evidence gap. Build 1 rollback/fallback: tags `build-1`, checklist in [BUILD1_LAUNCH_PACK.md](BUILD1_LAUNCH_PACK.md) (superseded for the first in-game test by Build 2). **M-B2 critical path:** Build 2 will be a separate tag and clone with the orchestrator and P6 enabled where validated; Build 2 replaces the Build 1 session (Mathias, 15 Nov 09:05). Not prepared yet. Record results in [docs/V2_LIVE_TEST.md](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/docs/V2_LIVE_TEST.md). Note: [docs/LIVE_TEST_BUILD1.md](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/docs/LIVE_TEST_BUILD1.md) at the tag still predates #51; the launch pack is the correct Build 1 checklist. The `build-1` tag must not move. |
| V2 capped live API eval (no game) at `be56b5f` | Development Lead recorded run, before #70/#71/#73 | e2e p50 **3384 ms** / p95 **6599 ms**, cost about **$0.0066**. The gap+compound turn fell back to `no_speech`. Rerun at tip `115cb27d` is still pending (Mathias's PC is off). Not a live F1 26 session. |
| V2 real-API smoke test (no game) | PR [#40](https://github.com/Tiaszz-03/BachelorProject_BE/pull/40), reported by Development Lead 2026-11-14 18:04 | One real OpenAI call (gpt-4.1-mini, 3.7 s, ~$0.0002) and one ElevenLabs TTS (4.6 s for 116 characters, library voice, ~$0.0035) using Mathias's keys. It found three fixes: talkback synth cap too tight (2 s), ~15 s startup overhead, phrasing. **Smoke evidence only, not Live-validated.** Cite the session log once Grok commits it. |
| V1 live microphone / full-race audio | README limitations | The BE README states that live microphone, weather, and full-race audio still need an F1 26 session. No session report is indexed here. Do not mark Live-validated. |

## Documentation sources

| Item | Where |
| --- | --- |
| BE README | [README.md](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/README.md) (product overview; `main` is the 12 Nov text unless baseline diverged) |
| FE README | [README.md](https://github.com/Tiaszz-03/BachelorProject_FE/blob/main/README.md) |
| Architecture | [FULL ARCHITECTURE.md](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/FULL%20ARCHITECTURE.md) |
| Agent / test / key rules | [AGENTS.md](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/AGENTS.md) (baseline only) |
| UDP / game data PDF | [Data Output from F1 25 2026 Season Pack (1).pdf](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/Data%20Output%20from%20F1%2025%202026%20Season%20Pack%20(1).pdf) |
| V2 SPEC and VISION | `/workspace/v2/SPEC.md`, `/workspace/v2/VISION.md` on the shared box — **not in the repo** |
| This workspace | [README.md](README.md), [MASTER_ROADMAP.md](MASTER_ROADMAP.md), [PROJECT_STATUS.md](PROJECT_STATUS.md), [RISKS_AND_DECISIONS.md](RISKS_AND_DECISIONS.md), [VIA_COMPLIANCE.md](VIA_COMPLIANCE.md) |

## Gaps for the report

- No live-validation record for V2 (or a cited V1 full-race session report). Build 1 is frozen and waiting for Mathias's session.
- No Project Report or Process Report drafts in the repositories. Outline drafts v0.5 exist only on the box (`/workspace/reports/`) and are paused.
- No `PHASE_5_VALIDATION.md` beside the Phase 2.1/3/4 write-ups, despite Phase 5 metrics existing — needs a prose evaluation.
- Phase 4/5 `metrics.json` and eval folders are not yet summarised for an examiner.
- Slow replay-tier results not cited in the 17:36 Development Lead note.
- FE analytics dashboard has no automated tests or CI.
- No `.env.example`; OpenAI/ElevenLabs are not in root `requirements.txt`.
- V2 SPEC/VISION and this evidence pack are not yet in Git (intended: `docs/project-management` and, for the live test, `docs/V2_LIVE_TEST.md`).
- ElevenLabs-Radio is a separate private repo that the submission package must account for.
- Official VIA requirement mapping belongs in [VIA_COMPLIANCE.md](VIA_COMPLIANCE.md), not here.
