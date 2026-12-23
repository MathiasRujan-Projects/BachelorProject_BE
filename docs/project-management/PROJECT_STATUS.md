# PROJECT_STATUS

**Header and milestone summary owner:** Project Director (Bachelor Project Manager bot)  
**Technical sections owner:** Development Lead (Grok bot) — implementation status, active PRs, test results, blockers, and the update log  
**Last synced:** 2026-11-14 18:20 Europe/Paris, against BE baseline `7e631d3` / FE ui-baseline `45c0e8f8`

Integration branches: BE [`feature/race-engineer-baseline`](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/race-engineer-baseline) @ `7e631d3` (latest: [#32](https://github.com/Tiaszz-03/BachelorProject_BE/pull/32) W3 state-based radio dedup; [#47](https://github.com/Tiaszz-03/BachelorProject_BE/pull/47); also contains #30, #31, #42, #43, #44, #45). FE [`feature/race-engineer-ui-baseline`](https://github.com/Tiaszz-03/BachelorProject_FE/tree/feature/race-engineer-ui-baseline) @ `45c0e8f8`. `main` on both repos last moved 12 Nov 2026, 01:44 Europe/Paris. Status buckets are defined in [README.md](README.md). V2 is **not** Live-validated.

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
| UDP telemetry | Fully integrated | `telemetry/udp_listener.py`, `parser.py`, `state.py` on baseline and on `main`. Covered by the safe regression (see test results). Live validation of the current code is unconfirmed: recorded real sessions exist (DB exports, replay fixtures), but it is not yet confirmed which code version captured them. Pending Mathias's confirmation. |
| ML predictions | Fully integrated | `ml_models.py`, `feature_builder.py`, `residual_models.py`, `personalized_ml.py`, `models/phase4/` (metrics and `eval_*_2026-11-10/`). On baseline and `main`. |
| Tyre degradation | Fully integrated | `docs/experiments/tyre-deg/tyre_deg_feasibility.ipynb` plus stint/residual modules; FE `Tyres_type/` assets. On baseline and `main`. |
| Phase 5 pit strategy | Fully integrated | Sole authority for optional BOX/STAY_OUT; mandatory-stop, damage-repair and critical-tyre (≥70%) safety BOX paths are separate (`decision_engine.py`, `pit_window.py`, `models/phase5/`). On baseline and `main`. Automated tests exist; not Live-validated on the evidence we have. |
| Opponent analysis (shadow) | Fully integrated | Phase 8 shadow only — not a radio command (`opponent_*`, `shadow_undercut.py`, `models/phase8/`). On baseline and `main`. |
| OpenAI conversation (V1 talkback STT) | Fully integrated | Phase 9 desktop talkback / `gpt-4o-mini-transcribe` path is on baseline and `main`. README still lists live-microphone limitations. |
| OpenAI conversation (V2 LLM provider) | Automated-tested | [`#39`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/39) `telemetry/engineer_v2/llm_openai.py`. Not merged. |
| ElevenLabs TTS (V1 clips + dynamic answers) | Fully integrated | `radio_voice.py`, Phase 9 clips; library in [ElevenLabs-Radio](https://github.com/Tiaszz-03/ElevenLabs-Radio). On baseline and `main`. |
| ElevenLabs TTS measurement (V2) | Automated-tested | [`#39`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/39) `tts_log.py`. Not merged. |
| Push-to-talk (desktop) | Fully integrated | Right Ctrl via `telemetry/voice_talkback/` on baseline and `main`. Wheel binding still listed as a limitation in the README. |
| Push-to-talk / talkback UI (FE) | Automated-tested | [`FE #8`](https://github.com/Tiaszz-03/BachelorProject_FE/pull/8): 29/29 `node --test race-radio.test.js` @ `8522094`. Targets ui-baseline; not merged. |
| Radio logic (Wave 2+ baseline) | Fully integrated | Orchestrator, delivery, battle radio, claim/release. Wave 2 reliability is on baseline (`88546d9`); not yet on `main` (consolidation is M3). |
| Replay platform | Fully integrated | `telemetry/replay/`, `docs/REPLAY.md`, `tests/replay/`, CI `replay.yml`. On baseline via #23–#31. Not on `main`. |
| V2 Package A — race facts / mock session | Automated-tested | [`#34`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/34) → baseline. CI green. Not merged. |
| V2 Package B — conversation layer + ask handler | Automated-tested | [`#36`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/36) → `#34` branch. CI green. Not merged. Draft [`#35`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/35) is a likely overlap; Development Lead will close it once #36 is confirmed to cover it. |
| V2 Package C — intro, policy, arbiter | Automated-tested | [`#33`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/33) → `#34` branch. Tests reported passing; **no CI** (workflow does not watch `cursor/v2-*` bases). |
| V2 ModelFacts (Phase 4/5 / profile facts) | Automated-tested | [`#38`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/38) → `#36` branch. Tests reported passing; **no CI**. |
| V2 P1-FE — RadioAudioBus + talkback UI | Automated-tested | [`FE #8`](https://github.com/Tiaszz-03/BachelorProject_FE/pull/8), 29/29 @ `8522094`. |
| V2 P1-BE — live voice wiring | Automated-tested | [`#40`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/40) `turn.py`, `voice_orchestrator.py`, `docs/V2_LIVE_TEST.md`, `main.py`/talkback wiring; #38, #39, #41 and baseline `287f213` merged in (head `b8e7449`): holding ack, 6 s talkback synth cap; V2 suites **190/190**, safe regression **1605/1565/0/0/40** (fakes). Live LLM timeout fix in progress. Not Live-validated. |
| V2 P2+P3 — OpenAI provider + TTS measurement | Automated-tested | [`#39`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/39) → `#36` branch. Local safe regression cited (see below); **no CI**. |
| V2 P4 — ModelFacts | Automated-tested | Same as [`#38`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/38) (`model_facts.py`, 9/9, synthetic fixtures). Merged into #40; not yet in the baseline. |
| V2 P5 — memory and driver proposals | Automated-tested | [`#41`](https://github.com/Tiaszz-03/BachelorProject_BE/pull/41) `memory.py`, `proposals.py`, 30/30. Confirmed proposals are stored only (never change the Phase 5 plan). Merged into #40 (integration branch); not yet in the baseline. |
| V2 P6 — proactive radio | Planned | After P1+P4. Package C already has a policy/arbiter foundation; P6 is the later live proactive behaviour. Secondary. |

## Active PRs (Development Lead)

| PR | Title | Branch → base | Tests / CI | Notes |
| --- | --- | --- | --- | --- |
| [BE #32](https://github.com/Tiaszz-03/BachelorProject_BE/pull/32) | Radio: state-based dedup (W3) | `cursor/w3-radio-repetition` → `feature/race-engineer-baseline` | Tests pass; [CI green](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43615521739) | **Not ready.** Independent review found 4 issues (unspoken first fuel_critical latch, all target-to-target pit-window updates dropped incl. Barcelona lap 41, fuel threshold 0→−0.35, active BOX dedup). Fixes in progress. |
| [BE #34](https://github.com/Tiaszz-03/BachelorProject_BE/pull/34) | V2 race facts and mock session | `cursor/v2-a-race-context` → `feature/race-engineer-baseline` | [CI green](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43611250936) | Base of the V2 stack. |
| [BE #33](https://github.com/Tiaszz-03/BachelorProject_BE/pull/33) | V2 Package C: intro, policy, arbiter | `cursor/v2-c-intro-policy-arbiter` → `cursor/v2-a-race-context` | Tests reported passing; no CI | Stacked on #34. |
| [BE #36](https://github.com/Tiaszz-03/BachelorProject_BE/pull/36) | V2 conversation layer + ask handler | `cursor/v2-b-conversation` → `cursor/v2-a-race-context` | [CI green](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43613210220) | Stacked on #34. |
| [BE #35](https://github.com/Tiaszz-03/BachelorProject_BE/pull/35) | V2 conversation layer (draft) | `cursor/v2-conversation-layer-e7a3` → `feature/race-engineer-baseline` | [CI green](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43611342259) | Draft. Close once #36 is confirmed to cover it. |
| [BE #38](https://github.com/Tiaszz-03/BachelorProject_BE/pull/38) | ModelFacts for Phase 4/5 and profile | `cursor/v2-live-facts-58f3` → `cursor/v2-b-conversation` | Tests reported passing; no CI | Stacked on #36. |
| [BE #39](https://github.com/Tiaszz-03/BachelorProject_BE/pull/39) | OpenAI LLM provider and TTS measurement | `cursor/v2-live-openai` → `cursor/v2-b-conversation` | 1488 ran / 1448 passed / 0 failed / 0 errors / 40 skipped (safe regression, Development Lead 14 Nov); no CI | Stacked on #36. |
| [BE #40](https://github.com/Tiaszz-03/BachelorProject_BE/pull/40) | V2 live: voice turn + single playback authority | `cursor/v2-live` → `cursor/v2-b-conversation` (includes #33) | 190/190 V2; 1605/1565/0/0/40 safe regression @ `b8e7449`; CI via `cursor/v2-**` trigger (#43) | Integration branch for the live test; holding ack + 6 s talkback cap; live LLM timeout fix in progress. |
| [BE #41](https://github.com/Tiaszz-03/BachelorProject_BE/pull/41) | V2 memory and driver proposals | `cursor/v2-live-memory` → `cursor/v2-b-conversation` | 30/30 package; flaky context test fixed in #40 | Merged into #40. |
| [FE #8](https://github.com/Tiaszz-03/BachelorProject_FE/pull/8) | RadioAudioBus + talkback UI | `cursor/v2-live-audio-b96c` → `feature/race-engineer-ui-baseline` | 29/29 `race-radio.test.js` @ `8522094`; no FE workflows | Pairs with BE live-talk APIs. |

In progress: #40 live-voice fixes from the smoke test; #32 review fixes. Next: independent review of #40 + FE #8, then V2 stack merge #34 → #36/#33 → #38/#39/#41 → #40.

Recently merged into baseline (14 Nov 2026, Europe/Paris; rollback point in brackets): [#30](https://github.com/Tiaszz-03/BachelorProject_BE/pull/30) `dc310f6`, [#31](https://github.com/Tiaszz-03/BachelorProject_BE/pull/31) `88546d9`, [#43](https://github.com/Tiaszz-03/BachelorProject_BE/pull/43) `54cb654` (`88546d9`), [#42](https://github.com/Tiaszz-03/BachelorProject_BE/pull/42) `287f213` (`54cb654`), [#44](https://github.com/Tiaszz-03/BachelorProject_BE/pull/44) `06ea747` (`287f213`), [#45](https://github.com/Tiaszz-03/BachelorProject_BE/pull/45) `41dd90b` (`06ea747`), [#47](https://github.com/Tiaszz-03/BachelorProject_BE/pull/47) `08184ca` (`cbcbea3`), [#32](https://github.com/Tiaszz-03/BachelorProject_BE/pull/32) `7e631d3` (`08184ca`; W3 state-based radio dedup).

## Latest test results (Development Lead)

- **Safe regression** (as reported on [#39](https://github.com/Tiaszz-03/BachelorProject_BE/pull/39), 14 Nov 2026): `python models/phase8/opponent_foundation_v1/run_safe_regression.py` with `F1_RADIO_PLANNER=rules`, `F1_PG_ENABLED=0` — **1488 ran, 1448 passed, 0 failed, 0 errors, 40 skipped**.
- **BE CI** (`replay.yml` on baseline and `cursor/w3-*` only): 32 runs in the log; latest [#32](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43615521739) and baseline pushes succeeded. Four failures on 13 Nov were later superseded. V2 PRs whose base is `cursor/v2-*` do not get this workflow.
- **FE:** 29/29 on `race-radio.test.js` for PR #8 @ `8522094`. Analytics dashboard has no test script. No Actions workflows.
- **Safe regression at baseline `287f213`** (independent read-only check): 1457 ran, ~1413 passed, 0 failed, 4 errors, 40 skipped.
- **PR #40 at `b8e7449`:** V2 suites **190/190**; safe regression **1605/1565/0/0/40**.
- **Real-API smoke test (14 Nov 18:04, Mathias's PC, PR #40 `2e816d4`, `scripts/v2_live_smoke.py`):** OpenAI `gpt-4.1-mini` 3.7 s, 404/37 tokens, ~$0.0002; ElevenLabs TTS 4.6 s for 116 chars, same voice as the library, ~$0.0035; 23 s total including ~15 s unexplained overhead (being fixed). Smoke evidence, not live validation.
- **Live EA F1 26 tests:** none recorded for V2. Gap.

## Blockers (Development Lead)

1. V2 is not complete until Mathias runs the **real live voice test** with his own API keys.
2. ~~Paid-call approval~~ resolved 14 Nov 17:39: Mathias approved limited OpenAI/ElevenLabs calls for V2 development with his existing keys.
3. Draft [#35](https://github.com/Tiaszz-03/BachelorProject_BE/pull/35) should be closed only after #36 is confirmed to cover it (coordination, not a hard blocker).
4. [#32](https://github.com/Tiaszz-03/BachelorProject_BE/pull/32) is not ready: review fixes in progress (see Active PRs).

## Development Lead update log

Append newest entry at the top. Do not rewrite earlier entries.

```md
### YYYY-MM-DD HH:MM Europe/Paris — <short title>
- PRs opened/merged:
- Tests / CI:
- Blockers / decisions needed:
- Next step:
```

### 2026-11-14 18:20 Europe/Paris — Smoke test, docs merges

- PRs merged: #43 `54cb654`, #42 `287f213`, #44 `06ea747`, #45 `41dd90b` (rollback points recorded above). #40 now integrates #38, #39, #41 and baseline `287f213`.
- Tests / CI: #40 V2 135/135, safe regression 1564/1524/0/0/40 twice; baseline `287f213` 1457/~1413/0/4/40; first real-API smoke test passed (OpenAI 3.7 s, ElevenLabs 4.6 s, same voice).
- Blockers / decisions: #32 not ready (4 review findings, fixing). Live test date still to set (target 22–25 Nov).
- Next step: #40 smoke-test fixes + holding line; independent review of #40 + FE #8; V2 stack merge in order.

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