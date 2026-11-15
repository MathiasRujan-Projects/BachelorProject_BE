# PROJECT_STATUS

**Header and milestone summary owner:** Project Director (Bachelor Project Manager bot)  
**Technical sections owner:** Development Lead (Grok bot) — implementation status, active PRs, test results, blockers, and the update log  
**Last synced:** 2026-11-15 09:00 Europe/Paris, against frozen Build 1 BE `3ccef674` (tag `build-1`) / FE ui-baseline `7d9bfc69` (tag `build-1`). Isolated orchestrator: `feature/v2-orchestrator` `@115cb27d` (feeds Build 2 / M-B2).

Integration branches: BE [`feature/race-engineer-baseline`](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/race-engineer-baseline) @ `3ccef674` (tag [`build-1`](https://github.com/Tiaszz-03/BachelorProject_BE/releases/tag/build-1); includes #32, #40, #42–#45, #47, #49, #50, #51). FE [`feature/race-engineer-ui-baseline`](https://github.com/Tiaszz-03/BachelorProject_FE/tree/feature/race-engineer-ui-baseline) @ `7d9bfc69` (tag [`build-1`](https://github.com/Tiaszz-03/BachelorProject_FE/releases/tag/build-1); includes FE #8). Isolated post-Build-1 work: BE [`feature/v2-orchestrator`](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/v2-orchestrator) @ `115cb27d` feeds **Build 2** (M-B2) on a separate tag and clone; D09: do not merge into the frozen Build 1 baseline, and do not move `build-1` tags or touch Mathias's local Backend. `main` on both repos last moved 12 Nov 2026, 01:44 Europe/Paris. Status buckets are defined in [README.md](README.md). V2 is **not** Live-validated.

Feature-table and test-result updates in this 15 Nov header sync were recorded by the Project Director from GitHub PR/CI state and [BUILD1_LAUNCH_PACK.md](BUILD1_LAUNCH_PACK.md). The Development Lead should verify the technical sections on the next status pass.

## Milestone summary (Project Director)

| Focus | State |
| --- | --- |
| Conversational Race Engineer (live voice, live-validated) | **M1a complete.** Build 1 is frozen and Automated-tested on both integration baselines (tags `build-1`). **M1b:** superseded for the first in-game test by **M-B2** (Mathias, 15 Nov 09:05). Not Live-validated until the Build 2 session. Build 1 stays frozen as the rollback/fallback build. |
| Build 2 (M-B2) | **Planned.** First real in-game test of V2 with the orchestrator and P6 enabled where validated, on a **separate tag and clone**. Isolated work at `115cb27d` (#70/#71/#73) feeds this build. Sequence: critical Build 1 fixes when feedback arrives, then the live eval at `115cb27d`, then Build 2. `build-1` tags, the baseline, and Mathias's local Backend stay untouched. Tag/clone not yet prepared; live-eval rerun at the tip is still pending. |
| VIA Project Report + Process Report | Outline drafts v0.5 exist on the box (`/workspace/reports/`) and are paused pending the AI-writing policy. Not present in the repositories. Full drafts still targeted ~7 Dec. See [VIA_COMPLIANCE.md](VIA_COMPLIANCE.md). |
| Next roadmap gates | **M-B2 critical path:** live test 22–25 Nov on Build 2 (replaces the Build 1 session; Build 1 frozen as rollback/fallback); critical Build 1 fixes when feedback arrives, then live eval at `115cb27d`, then Build 2; proposed freeze reassessment 26 Nov after the first complete live test; feature freeze 1 Dec (2 Dec hard limit); baseline → `main` with rollback tag after freeze. Do not merge the orchestrator into the frozen Build 1 baseline (D09). |

## Feature status (Development Lead)

Highest earned bucket only. Notes may mention tests or `main` without changing the bucket. Rows below refreshed 15 Nov by the Project Director from repo state; Development Lead to confirm.

| Feature | Bucket | Notes |
| --- | --- | --- |
| UDP telemetry | Fully integrated | `telemetry/udp_listener.py`, `parser.py`, `state.py` on baseline and on `main`. Covered by the safe regression (see test results). Not Live-validated for the current Build 1 code. |
| ML predictions | Fully integrated | `ml_models.py`, `feature_builder.py`, `residual_models.py`, `personalized_ml.py`, `models/phase4/` (metrics and `eval_*_2026-11-10/`). On baseline and `main`. |
| Tyre degradation | Fully integrated | `ml/tyre_deg_feasibility.ipynb` plus stint/residual modules; FE `Tyres_type/` assets. On baseline and `main`. |
| Phase 5 pit strategy | Fully integrated | Sole authority for optional BOX/STAY_OUT; mandatory-stop, damage-repair and critical-tyre (≥70%) safety BOX paths are separate (`decision_engine.py`, `pit_window.py`, `models/phase5/`). On baseline and `main`. Automated tests exist; not Live-validated on the evidence we have. |
| Opponent analysis (shadow) | Fully integrated | Phase 8 shadow only — not a radio command (`opponent_*`, `shadow_undercut.py`, `models/phase8/`). On baseline and `main`. |
| OpenAI conversation (V1 talkback STT) | Fully integrated | Phase 9 desktop talkback / `gpt-4o-mini-transcribe` path is on baseline and `main`. README still lists live-microphone limitations. |
| OpenAI conversation (V2 LLM provider) | Fully integrated | Landed on the Build 1 baseline via [#40](https://github.com/Tiaszz-03/BachelorProject_BE/pull/40) (absorbed [#39](https://github.com/Tiaszz-03/BachelorProject_BE/pull/39)). On tag `build-1`. Not Live-validated. |
| ElevenLabs TTS (V1 clips + dynamic answers) | Fully integrated | `radio_voice.py`, Phase 9 clips; library in [ElevenLabs-Radio](https://github.com/Tiaszz-03/ElevenLabs-Radio). On baseline and `main`. |
| ElevenLabs TTS measurement (V2) | Fully integrated | Landed on the Build 1 baseline via #40 (absorbed #39 `tts_log.py`). Not Live-validated. |
| Push-to-talk (desktop) | Fully integrated | Right Ctrl via `telemetry/voice_talkback/` on baseline and `main`. Wheel binding is wired in FE #8 (Build 1); confirm live. |
| Push-to-talk / talkback UI (FE) | Fully integrated | [FE #8](https://github.com/Tiaszz-03/BachelorProject_FE/pull/8) merged to ui-baseline `7d9bfc69` (tag `build-1`). **40/40** `node --test race-radio.test.js` at the tag (launch pack). Not Live-validated. |
| Radio logic (Wave 2+ baseline) | Fully integrated | Orchestrator, delivery, battle radio, claim/release. Wave 2 reliability and #32 (W3 state-based radio dedup, `7e631d3`) are on the Build 1 baseline; not yet on `main` (consolidation is M3). |
| Replay platform | Fully integrated | `telemetry/replay/`, `docs/REPLAY.md`, `tests/replay/`, CI `replay.yml`. On baseline via #23–#31. Not on `main`. |
| V2 Packages A–C, ModelFacts, P5 memory | Fully integrated | Absorbed into [#40](https://github.com/Tiaszz-03/BachelorProject_BE/pull/40) and merged to baseline 14 Nov 19:04 Europe/Paris (`f3ff1b3`). Stacked PRs #33/#34/#35/#36/#38/#39/#41 remain closed-unmerged (hygiene). |
| V2 P1 — live voice wiring + FE bus | Fully integrated | BE [#40](https://github.com/Tiaszz-03/BachelorProject_BE/pull/40) + launch kit [#50](https://github.com/Tiaszz-03/BachelorProject_BE/pull/50) + forecast/V1 bridge [#51](https://github.com/Tiaszz-03/BachelorProject_BE/pull/51) + FE [#8](https://github.com/Tiaszz-03/BachelorProject_FE/pull/8). Frozen as tags `build-1`. Automated-tested (see test results). **Not Live-validated.** |
| Weather forecast + V1 information bridge | Fully integrated | [#51](https://github.com/Tiaszz-03/BachelorProject_BE/pull/51) on Build 1. Unrecognised questions can use V1 answers (2 s cap) with Phase 5 guards. |
| OpenAI tool-calling orchestrator | Automated-tested | Isolated [`feature/v2-orchestrator`](https://github.com/Tiaszz-03/BachelorProject_BE/tree/feature/v2-orchestrator) `@115cb27d`. Tools behind `F1_ENGINEER_V2_TOOLS` (default **off**). Includes trace (#52), registry, tool loop (#56), latency prefetch/parallel tools (#70), multi-part grounded composer (#71, merged on the branch; GitHub PR closed without the merge button), chunked-TTS fail-safe (#73, first-sentence flag default **off**). Not on the Build 1 baseline. This work feeds **Build 2** (M-B2) on a separate tag and clone. [CI green](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43668359145). |
| V2 P6 — proactive radio | Automated-tested | Same isolated branch. Shadow tick, undercut/overcut speech gates, proactive phrasing, E0 forecast/cliff, IT variants, capped live-eval runner (P6-1…P6-9: #52–#69). Feature flags default off; not live-wired into Build 1. P6 is enabled on Build 2 where validated (cliff stays shadow). E0 gates only model-dependent proactive messages (D10). Not Fully integrated. Not Live-validated. |
| Profile-adapted communication / second voice / packaged `.exe` | Planned | After M1b, per D08. Not in Build 1. |

## Active PRs (Development Lead)

| PR | Title | Branch → base | Tests / CI | Notes |
| --- | --- | --- | --- | --- |
| — | No open pull requests on BE or FE | — | — | [BE #67](https://github.com/Tiaszz-03/BachelorProject_BE/pull/67) was closed 15 Nov 08:53 Europe/Paris without the GitHub merge button. The work was already on `feature/v2-orchestrator` as `345e21c9` (15 Nov 01:01 Europe/Paris); later nits in #69. PR body count on head `d7c1f03`: **1823 passed / 0 failed / 0 errors / 42 skipped**. |

FE: no open pull requests. Last FE activity: #8 merged 14 Nov 19:18 Europe/Paris; ui-baseline has not moved since `7d9bfc69`.

Recently merged into the **Build 1 baseline** (14 Nov 2026, Europe/Paris; rollback points in brackets): #32 `7e631d3`, #49 `f2fbcc2` (diagrams), #40 `f3ff1b3` (`7e631d3` area), #50 `26e56a3` (`f3ff1b3`), #51 `3ccef674` (`26e56a3`). Tags `build-1` point at BE `3ccef674` / FE `7d9bfc69` and **must not move**.

Recently merged into isolated **`feature/v2-orchestrator`** (14–15 Nov, Europe/Paris; not a Build 1 baseline merge; feeds Build 2 / M-B2): #53 CI triggers, #52 P6-1 trace, #56 tool loop, #57–#61 speech nits, #58/#60 undercut + shadow tick, #62/#63 P6-7 phrasing, #64–#66/#68 P6-8 E0/IT, #67/#69 P6-9 live eval (manual merge of #67 as `345e21c9`; GitHub PR later closed unmerged), #70 latency → `c814cb8` (rollback `be56b5f`), #71 multi-part answers → `f76ce4a` (closed, contained), #73 chunked-TTS fallback → `115cb27d` (rollback `f76ce4a`). Tip `115cb27d`.

## Latest test results (Development Lead)

Cited by the Project Director from the launch pack and GitHub; Development Lead to confirm any later local runs.

- **Build 1 tag `3ccef674`** (`F1_RADIO_PLANNER=rules`, `F1_PG_ENABLED=0`, no DB), from [BUILD1_LAUNCH_PACK.md](BUILD1_LAUNCH_PACK.md): safe regression **1667 ran / 1625 passed / 0 failed / 0 errors / 42 skipped**; `test_engineer_v2*.py` **178/178**; `test_radio*.py` **107 passed / 34 skipped** (ElevenLabs library not on CI VM).
- **FE at tag `7d9bfc69`:** **40/40** `node --test race-radio.test.js`. No FE Actions workflows. Analytics dashboard still has no test script.
- **BE CI** on frozen baseline: [replay.yml run 43629023404](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43629023404) success at `3ccef674` (after #51).
- **BE CI** on isolated orchestrator tip: [replay.yml run 43668359145](https://github.com/Tiaszz-03/BachelorProject_BE/actions/runs/43668359145) success at `115cb27d` (after #73). Intermediate `cursor/p6-*` PR-head failures on 14–15 Nov were superseded by later green merges.
- **Orchestrator full safe regression at tip `115cb27d` (after #73):** **1849 ran, 1799 passed, 0 failed, 8 pre-existing env errors, 42 skipped** (`F1_RADIO_PLANNER=rules`, `F1_PG_ENABLED=0`). Cited by the Development Lead; not from a PR body. Earlier [#67](https://github.com/Tiaszz-03/BachelorProject_BE/pull/67) body count was **1823/1823/0/0/42** on head `d7c1f03`.
- **Capped live API eval at `be56b5f` (before #70/#71/#73):** e2e p50 **3384 ms** / p95 **6599 ms**, cost about **$0.0066**. The gap+compound turn fell back to `no_speech`. Rerun at `115cb27d` is still pending (Mathias's PC is off).
- **Real-API smoke test (14 Nov 18:04, Mathias's PC, then-#40):** OpenAI `gpt-4.1-mini` 3.7 s, ElevenLabs TTS 4.6 s, same voice. Smoke evidence, not live validation.
- **Live EA F1 26 tests:** none recorded for V2. Gap. This is the M1b / M-B2 gate.

## Blockers (Development Lead)

1. **M-B2 (critical path):** V2 is not Live-validated until Mathias runs a real F1 26 session on Build 2. Build 2 replaces the Build 1 session (Mathias, 15 Nov 09:05); Build 1 stays frozen as the rollback/fallback build (`build-1` tags, [BUILD1_LAUNCH_PACK.md](BUILD1_LAUNCH_PACK.md)). Build 2 will use a separate tag and clone with the orchestrator and P6 enabled where validated. Do not move the `build-1` tags. Measure end-to-end voice latency (D10).
2. ~~Paid-call approval~~ resolved 14 Nov 17:39.
3. **D09 freeze:** do not merge `feature/v2-orchestrator` into the Build 1 baseline, and do not touch Mathias's local Backend. Sequence: critical Build 1 fixes when feedback arrives, then the live eval at `115cb27d`, then Build 2.
4. ~~Open #67~~ closed 15 Nov 08:53 Europe/Paris (already contained as `345e21c9`).
5. Report drafting is paused pending Mathias's AI-writing policy (M5). Not a software blocker.
6. Live-eval rerun at `115cb27d` is still pending (Mathias's PC is off). The `be56b5f` run's gap+compound turn fell back to `no_speech`.

## Development Lead update log

Append newest entry at the top. Do not rewrite earlier entries.

```md
### YYYY-MM-DD HH:MM Europe/Paris — <short title>
- PRs opened/merged:
- Tests / CI:
- Blockers / decisions needed:
- Next step:
```

### 2026-11-15 09:05 Europe/Paris — Build 2 replaces Build 1 session; launch pack in repo

- Mathias (15 Nov 09:05): **Build 2 replaces the Build 1 session**; Build 1 stays frozen as rollback/fallback. **M-B2** is the critical path in milestone order.
- Added [BUILD1_LAUNCH_PACK.md](BUILD1_LAUNCH_PACK.md) to the repo; [EVIDENCE_INDEX.md](EVIDENCE_INDEX.md) cites the repo path.

### 2026-11-15 09:00 Europe/Paris — Development Lead docs fact-check and M-B2

- Fact-checked the 08:48 PD drafts against GitHub and `/workspace/pm/BUILD1_LAUNCH_PACK.md` (box only; that pack is not in the repo at `3ccef674`). SHAs, tags, CI runs, and `main` timestamps checked out.
- [#67](https://github.com/Tiaszz-03/BachelorProject_BE/pull/67) was already closed 15 Nov 08:53 Europe/Paris (contained as `345e21c9`); removed from the open-PR table. No open PRs remain on BE or FE.
- Recorded #73 full safe regression at `115cb27d`: **1849 ran, 1799 passed, 0 failed, 8 pre-existing env errors, 42 skipped**. Recorded capped live eval at `be56b5f`: e2e p50 3384 ms / p95 6599 ms, cost about $0.0066, gap+compound fell back to `no_speech`; rerun at `115cb27d` still pending.
- Added milestone **M-B2** and updated “Build 2 is not a test build” wording: #70/#71/#73 feed Build 2, a real test build on its own tag and clone; `build-1` tags, the baseline, and Mathias's local Backend stay untouched. Sequence: critical Build 1 fixes when feedback arrives, then live eval at `115cb27d`, then Build 2. Whether Build 2 replaces or follows the Build 1 session is **open**.
- Next step: this docs PR stays unmerged (Build 1 is frozen). When Mathias's PC is back, rerun the live eval at `115cb27d`, then prepare Build 2.

### 2026-11-15 08:48 Europe/Paris — Project Director daily sync (first run of this routine)

- Frozen Build 1 confirmed unchanged: BE `feature/race-engineer-baseline` `3ccef674` (tag `build-1`), FE ui-baseline `7d9bfc69` (tag `build-1`). `main` still last moved 12 Nov.
- Isolated orchestrator/P6 advanced overnight on `feature/v2-orchestrator` to `115cb27d` (P6-1…P6-9 plus “Build 2” latency / multi-part / chunked-TTS PRs #70/#71/#73). This is not a new frozen test tag. Feature flags default off.
- Open PR leftover: #67 still open against a stale base after a manual merge (`345e21c9`).
- CI: baseline and orchestrator tip both have green `replay.yml`. FE still has no Actions.
- Live EA F1 26 validation: still none. Critical path is Mathias's Build 1 test (target 22–25 Nov; may start 16–18 Nov).
- Reports: v0.5 outlines on the box, paused; nothing in the repos.
- Next step for Development Lead: close #67; commit this docs sync on a docs branch cut from `3ccef674` (do not land it on the isolated orchestrator branch or move `build-1`); stay ready to support the live test and to take critical Build 1 fixes first after feedback (D09).
- Technical sections in this file were refreshed by the Project Director from GitHub and the launch pack; please verify counts and flag names.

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