# PROJECT_STATUS

**Header and milestone summary owner:** Project Director (Bachelor Project Manager bot)  
**Technical sections owner:** Development Lead (Grok bot) — implementation status, active PRs, test results, blockers, and the update log  
**Last synced:** 2026-11-14 17:40 Europe/Paris, against BE baseline `88546d9` / FE ui-baseline `45c0e8f8`

Integration branches: BE [`feature/race-engineer-baseline`](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/race-engineer-baseline) @ `88546d9` (merge of [#31](https://github.com/Tiaszz-03/BachelorProject_BE/pull/31); also contains [#30](https://github.com/Tiaszz-03/BachelorProject_BE/pull/30) @ `dc310f6`). FE [`feature/race-engineer-ui-baseline`](https://github.com/Tiaszz-03/BachelorProject_FE/tree/feature/race-engineer-ui-baseline) @ `45c0e8f8`. `main` on both repos last moved 12 Nov 2026, 01:44 Europe/Paris. Status buckets are defined in [README.md](README.md). V2 is **not** Live-validated.

## Milestone summary (Project Director)

| Focus | State |
| --- | --- |
| Conversational Race Engineer (live voice, live-validated) | Foundational V2 packages are Automated-tested on open PRs. P1-BE live wiring is in progress on `cursor/v2-live`. Blocked on Mathias’s live session and paid-key approval. |
| VIA Project Report + Process Report | Not started in the repositories. Drafting should start now. See [VIA_COMPLIANCE.md](VIA_COMPLIANCE.md). |
| Next roadmap gates | Live test 22–25 Nov; feature freeze ~30 Nov (to confirm); baseline → `main` with rollback tag after freeze. |

## Feature status (Development Lead)

Highest earned bucket only. Notes may mention tests or `main` without changing the bucket.

| Feature | Bucket | Notes |
| --- | --- | --- |
| UDP telemetry | Fully integrated | `telemetry/udp_listener.py`, `parser.py`, `state.py` on baseline and on `main`. Covered by the safe regression (see test results). Not Live-validated: no cited real-session evidence in this index. |
| ML predictions | Fully integrated | `ml_models.py`, `feature_builder.py`, `residual_models.py`, `personalized_ml.py`, `models/phase4/` (metrics and `eval_*_2026-11-10/`). On baseline and `main`. |
| Tyre degradation | Fully integrated | `ml/tyre_deg_feasibility.ipynb` plus stint/residual modules; FE `Tyres_type/` assets. On baseline and `main`. |
| Phase 5 pit strategy | Fully integrated | Sole BOX/STAY_OUT authority (`decision_engine.py`, `pit_window.py`, `models/phase5/`). On baseline and `main`. Automated tests exist; not Live-validated on the evidence we have. |
| Opponent analysis (shadow) | Fully integrated | Phase 8 shadow only — not a radio command (`opponent_*`, `shadow_undercut.py`, `models/phase8/`). On baseline and `main`. |
| OpenAI conversation (V1 talkback STT) | Fully integrated | Phase 9 desktop talkback / `gpt-4o-mini-transcribe` path is on baseline and `main`. README still lists live-microphone limitations. |
| OpenAI conversation (V2 LLM provider) | Automated-tested | [`#39`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/39) `telemetry/engineer_v2/llm_openai.py`. Not merged. |
| ElevenLabs TTS (V1 clips + dynamic answers) | Fully integrated | `radio_voice.py`, Phase 9 clips; library in [ElevenLabs-Radio](https://github.com/Tiaszz-03/ElevenLabs-Radio). On baseline and `main`. |
| ElevenLabs TTS measurement (V2) | Automated-tested | [`#39`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/39) `tts_log.py`. Not merged. |
| Push-to-talk (desktop) | Fully integrated | Right Ctrl via `telemetry/voice_talkback/` on baseline and `main`. Wheel binding still listed as a limitation in the README. |
| Push-to-talk / talkback UI (FE) | Automated-tested | [`FE #8`](https://github.com/Tiaszz-03/BachelorProject_FE/pull/8): 22/22 `node --test race-radio.test.js`. Targets ui-baseline; not merged. |
| Radio logic (Wave 2+ baseline) | Fully integrated | Orchestrator, delivery, battle radio, claim/release. Wave 2 reliability is on baseline (`88546d9`); not yet on `main` (consolidation is M3). |
| Replay platform | Fully integrated | `telemetry/replay/`, `docs/REPLAY.md`, `tests/replay/`, CI `replay.yml`. On baseline via #23–#31. Not on `main`. |
| V2 Package A — race facts / mock session | Automated-tested | [`#34`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/34) → baseline. CI green. Not merged. |
| V2 Package B — conversation layer + ask handler | Automated-tested | [`#36`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/36) → `#34` branch. CI green. Not merged. Draft [`#35`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/35) is a likely overlap; Development Lead will close it once #36 is confirmed to cover it. |
| V2 Package C — intro, policy, arbiter | Automated-tested | [`#33`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/33) → `#34` branch. Tests reported passing; **no CI** (workflow does not watch `cursor/v2-*` bases). |
| V2 ModelFacts (Phase 4/5 / profile facts) | Automated-tested | [`#38`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/38) → `#36` branch. Tests reported passing; **no CI**. |
| V2 P1-FE — RadioAudioBus + talkback UI | Automated-tested | [`FE #8`](https://github.com/Tiaszz-03/BachelorProject_FE/pull/8), 22/22. |
| V2 P1-BE — live voice wiring | Automated-tested | [`#40`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/40) `turn.py`, `voice_orchestrator.py`, `docs/V2_LIVE_TEST.md`, `main.py`/talkback wiring; 14/14 voice tests, safe regression 1504/1464/0/0/40 (fakes only). Integration of #38/#39/#41 onto this branch in progress. Not Live-validated. |
| V2 P2+P3 — OpenAI provider + TTS measurement | Automated-tested | [`#39`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/39) → `#36` branch. Local safe regression cited (see below); **no CI**. |
| V2 P4 — ModelFacts | Automated-tested | Same as [`#38`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/38) (`model_facts.py`, 9/9, synthetic fixtures). Being merged into #40. |
| V2 P5 — memory and driver proposals | Automated-tested | [`#41`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/41) `memory.py`, `proposals.py`, 30/30. Confirmed proposals are stored only (never change the Phase 5 plan). Being merged into #40. |
| V2 P6 — proactive radio | Planned | After P1+P4. Package C already has a policy/arbiter foundation; P6 is the later live proactive behaviour. Secondary. |

## Active PRs (Development Lead)

| PR | Title | Branch → base | Tests / CI | Notes |
| --- | --- | --- | --- | --- |
| [BE #32](https://github.com/Tiaszz-03/BachelorProject_BE/pull/32) | Radio: state-based dedup (W3) | `cursor/w3-radio-repetition` → `feature/race-engineer-baseline` | Tests pass; [CI green](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43615521739) | Not merged. Independent review in progress on Barcelona lap-41 `strategy_update` silencing and Suzuka `pit_window:target` 1→2. |
| [BE #34](https://github.com/Tiaszz-03/BachelorProject_BE/pull/34) | V2 race facts and mock session | `cursor/v2-a-race-context` → `feature/race-engineer-baseline` | [CI green](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43611250936) | Base of the V2 stack. |
| [BE #33](https://github.com/Tiaszz-03/BachelorProject_BE/pull/33) | V2 Package C: intro, policy, arbiter | `cursor/v2-c-intro-policy-arbiter` → `cursor/v2-a-race-context` | Tests reported passing; no CI | Stacked on #34. |
| [BE #36](https://github.com/Tiaszz-03/BachelorProject_BE/pull/36) | V2 conversation layer + ask handler | `cursor/v2-b-conversation` → `cursor/v2-a-race-context` | [CI green](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43613210220) | Stacked on #34. |
| [BE #35](https://github.com/Tiaszz-03/BachelorProject_BE/pull/35) | V2 conversation layer (draft) | `cursor/v2-conversation-layer-e7a3` → `feature/race-engineer-baseline` | [CI green](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43611342259) | Draft. Close once #36 is confirmed to cover it. |
| [BE #38](https://github.com/Tiaszz-03/BachelorProject_BE/pull/38) | ModelFacts for Phase 4/5 and profile | `cursor/v2-live-facts-58f3` → `cursor/v2-b-conversation` | Tests reported passing; no CI | Stacked on #36. |
| [BE #39](https://github.com/Tiaszz-03/BachelorProject_BE/pull/39) | OpenAI LLM provider and TTS measurement | `cursor/v2-live-openai` → `cursor/v2-b-conversation` | 1488 ran / 1448 passed / 0 failed / 0 errors / 40 skipped (safe regression, Development Lead 14 Nov); no CI | Stacked on #36. |
| [BE #40](https://github.com/Tiaszz-03/BachelorProject_BE/pull/40) | V2 live: voice turn + single playback authority | `cursor/v2-live` → `cursor/v2-b-conversation` (includes #33) | 14/14 voice; 1504/1464/0/0/40 safe regression; no CI | Integration branch for the live test. |
| [BE #41](https://github.com/Tiaszz-03/BachelorProject_BE/pull/41) | V2 memory and driver proposals | `cursor/v2-live-memory` → `cursor/v2-b-conversation` | 30/30 package; regression shows 1 flaky context test (fix in #40) ; no CI | Stacked on #36. |
| [FE #8](https://github.com/Tiaszz-03/BachelorProject_FE/pull/8) | RadioAudioBus + talkback UI | `cursor/v2-live-audio-b96c` → `feature/race-engineer-ui-baseline` | 22/22 `race-radio.test.js`; no FE workflows | Pairs with BE live-talk APIs. |

In progress: integration of #38, #39 and #41 into #40, plus a flaky-test fix in `tests/test_engineer_v2_context.py`.

Recently merged into baseline (not a status change request): [#30](https://github.com/Tiaszz-03/BachelorProject_BE/pull/30) `dc310f6`, [#31](https://github.com/Tiaszz-03/BachelorProject_BE/pull/31) `88546d9` (14 Nov 2026, 16:33–16:37 Europe/Paris).

## Latest test results (Development Lead)

- **Safe regression** (as reported on [#39](https://github.com/Tiaszz-03/BachelorProject_BE/pull/39), 14 Nov 2026): `python models/phase8/opponent_foundation_v1/run_safe_regression.py` with `F1_RADIO_PLANNER=rules`, `F1_PG_ENABLED=0` — **1488 ran, 1448 passed, 0 failed, 0 errors, 40 skipped**.
- **BE CI** (`replay.yml` on baseline and `cursor/w3-*` only): 32 runs in the log; latest [#32](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43615521739) and baseline pushes succeeded. Four failures on 13 Nov were later superseded. V2 PRs whose base is `cursor/v2-*` do not get this workflow.
- **FE:** 22/22 on `race-radio.test.js` for PR #8. Analytics dashboard has no test script. No Actions workflows.
- **Live EA F1 26 tests:** none recorded for V2. Gap.

## Blockers (Development Lead)

1. V2 is not complete until Mathias runs the **real live voice test** with his own API keys.
2. ~~Paid-call approval~~ resolved 14 Nov 17:39: Mathias approved limited OpenAI/ElevenLabs calls for V2 development with his existing keys.
3. Draft [#35](https://github.com/Tiaszz-03/BachelorProject_BE/pull/35) should be closed only after #36 is confirmed to cover it (coordination, not a hard blocker).
4. [#32](https://github.com/Tiaszz-03/BachelorProject_BE/pull/32) waits on independent review of the Barcelona and Suzuka points above.

## Development Lead update log

Append newest entry at the top. Do not rewrite earlier entries.

```md
### YYYY-MM-DD HH:MM Europe/Paris — <short title>
- PRs opened/merged:
- Tests / CI:
- Blockers / decisions needed:
- Next step:
```

### 2026-11-14 17:45 Europe/Paris — Development Lead corrections

- PRs opened: BE #40 (P1-BE live voice), BE #41 (P5 memory/proposals). P4 is #38.
- Tests: #40 14/14 voice, safe regression 1504/1464/0/0/40; #39 v2 suites 59/59, safe regression 1488/1448/0/0/40 at `c95d249`; #41 30/30.
- Decisions: merge policy updated by Mathias (standing authorization with rollback point and full validation); limited paid API calls approved.
- Next step: finish #40 integration, live API smoke test, then merge order #34 → #36/#33 → #38/#39/#41 → #40; extend CI to `cursor/v2-*` bases.

### 2026-11-14 17:36 Europe/Paris — Development Lead snapshot (recorded by Project Director)

- Merged into baseline: #30 (`dc310f6`), #31 (`88546d9`).
- #32 tests pass, CI green, not merged; review in progress (Barcelona lap-41 `strategy_update` silencing; Suzuka `pit_window:target` 1→2).
- V2 stack #34, #33, #36, #38, #39 open and automated-tested; none live-validated. FE #8 open 22/22.
- In progress: P1-BE live voice wiring on `cursor/v2-live` (will add `docs/V2_LIVE_TEST.md`); P5 memory and driver proposals.
- Planned: P6 proactive radio after P1+P4.
- #35 draft to be closed once #36 is confirmed to cover it.
- Blocker: live voice test + paid-key approval from Mathias.
- Latest safe regression (PR #39): 1488 ran / 1448 passed / 0 failed / 0 errors / 40 skipped.
