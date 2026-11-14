# EVIDENCE_INDEX

**Owner:** Project Director (Bachelor Project Manager bot)  
**Last synced:** 2026-11-14 17:40 Europe/Paris, against BE baseline `88546d9` / FE ui-baseline `45c0e8f8`

Links use BE branch `feature/race-engineer-baseline` (`88546d9`) or FE `feature/race-engineer-ui-baseline` (`45c0e8f8`) unless a PR or Actions URL is given. This is an index, not the evaluation write-up itself.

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
| Safe regression (includes `tests/test_*.py` and fast replay tests) | [run_safe_regression.py](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/models/phase8/opponent_foundation_v1/run_safe_regression.py) | **1488 ran, 1448 passed, 0 failed, 0 errors, 40 skipped** — cited from PR [#39](https://github.com/Tiaszz-03/BachelorProject_BE/pull/39) / Development Lead, 14 Nov 2026, with `F1_RADIO_PLANNER=rules`, `F1_PG_ENABLED=0`. |
| BE unit/integration tests | [tests/](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/race-engineer-baseline/tests) | 88 entries on baseline, including replay and fixtures. |
| Replay fixtures (small) | [tests/fixtures/](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/race-engineer-baseline/tests/fixtures) | `austria_red_flag_recovery.json`, `barcelona_gap_recovery.json`. |
| Slow replay tier | `python scripts/run_replay_tier.py` (see [AGENTS.md](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/AGENTS.md)) | Latest slow-tier transcript: Unknown — needs Development Lead confirmation. |
| FE radio tests | [race-radio.test.js](https://github.com/Tiaszz-03/BachelorProject_FE/blob/feature/race-engineer-ui-baseline/race-radio.test.js) on ui-baseline; expanded in [#8](https://github.com/Tiaszz-03/BachelorProject_FE/pull/8) | **22/22** on PR #8 (`node --test`). |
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
| Workflow | [replay.yml](https://github.com/Tiaszz-03/BachelorProject_BE/blob/feature/race-engineer-baseline/.github/workflows/replay.yml) | Push/PR on `feature/race-engineer-baseline` and `cursor/w3-*` only. Python 3.11, no secrets, no database service. |
| Latest green run for open #32 | [Actions run 43615521739](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43615521739) | 14 Nov 2026, 17:25 Europe/Paris. |
| Latest green run for #36 | [Actions run 43613210220](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43613210220) | |
| Latest green run for #34 | [Actions run 43611250936](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43611250936) | |
| Latest green run for draft #35 | [Actions run 43611342259](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43611342259) | |
| Historical failures (later superseded) | [run 4](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43507725264), [run 6](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43508505978), [run 9](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43509154724), [run 13](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43510707049) | 13 Nov 2026. |
| FE Actions | — | **Gap:** no workflows, 0 runs. |
| CI on V2 stacked PRs #33, #38, #39 | — | **Gap:** no check runs on current heads. |

## Live testing evidence

| Item | Where | Notes |
| --- | --- | --- |
| V2 live EA F1 26 session | — | **None.** V2 is not Live-validated. This is the main product-evidence gap. Planned: `docs/V2_LIVE_TEST.md` from the P1-BE work on `cursor/v2-live`. |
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

- No live-validation record for V2 (or a cited V1 full-race session report).
- No Project Report or Process Report drafts in the repositories.
- No `PHASE_5_VALIDATION.md` beside the Phase 2.1/3/4 write-ups, despite Phase 5 metrics existing — needs a prose evaluation.
- Phase 4/5 `metrics.json` and eval folders are not yet summarised for an examiner.
- Slow replay-tier results not cited in the 17:36 Development Lead note.
- FE analytics dashboard has no automated tests or CI.
- No `.env.example`; OpenAI/ElevenLabs are not in root `requirements.txt`.
- V2 SPEC/VISION and this evidence pack are not yet in Git (intended: `docs/project-management` and, for the live test, `docs/V2_LIVE_TEST.md`).
- ElevenLabs-Radio is a separate private repo that the submission package must account for.
- Official VIA requirement mapping belongs in [VIA_COMPLIANCE.md](VIA_COMPLIANCE.md), not here.
