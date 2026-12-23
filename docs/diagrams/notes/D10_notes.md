# D10 Race Engineer V2 component view — DRAFT

- **Header on figure:** "Draft – to be frozen after M1 live test".
- **Placement:** Project Report §3.13, **Fig 3.12** (number final, set by the Report Writer 2026-11-14; the diagram stays a draft).
- **Basis:** BE PR #40 @2e816d4 (`cursor/v2-live` → `cursor/v2-b-conversation`), open, not merged.
- **Files:** `src/D10_v2_component_draft.puml` → `export/png/D10_v2_component_draft.png`, `export/svg/D10_v2_component_draft.svg`
- **Status labels:** all V2 parts incl. memory/proposals = "Automated-tested (PR #40, not yet integrated)" (prescribed). policy.py live use = Planned (UC9).
- **Time:** ≈ 20 min agent time.

## Evidence (PR #40 @2e816d4 unless noted)
| Element | Evidence |
|---|---|
| `/api/race-engineer/talk`, `/ptt` → `LiveTurn` singleton | `main.py` patch (`_V2_TURN = LiveTurn(...)`, `@app.post(...)`) |
| `/realtime/connect` 410 when `F1_ENGINEER_V2_LIVE=1` | `voice_orchestrator.realtime_disabled`, `REALTIME_DISABLED_STATUS = 410` |
| `/api/radio/speak` InstrumentedRadioSynthesizer, 2.0 s cap, 409 interrupted/stale (> 120 s) | `voice_orchestrator.py` (`TTS_CAP_S`, `SPEAK_MAX_AGE_S`, `speak_block_reason`, import of `tts_log.InstrumentedRadioSynthesizer`); 409 code from PR body |
| service.py forwards to `/talk` / `/ptt` | `voice_talkback/service.py` patch |
| LiveTurn stage caps 2.5/1.5/2.0 s | `turn.py` constants |
| RaceContextBuilder + model_facts (brief, driver profile, shadow) | `turn._load_facts`, `_compose`; `context.py`, `model_facts.py` (`driver_dna.load_profile`) |
| ConversationMemory routes: question → ConversationLayer; suggestion/instruction → proposals | `memory.py` docstring, `respond` l.578–620 |
| proposals → counterfactual, `adopted_by_strategy=false`, no write to Phase 5 | `proposals.py` docstring, `confirm_pending`, `FUTURE_STRATEGY_HOOK` |
| ValidatingLlm(OpenAiLlmProvider \| FakeLlm), `F1_ENGINEER_V2_LLM=openai`, default model `gpt-4.1-mini` (`F1_ENGINEER_V2_MODEL`) | `turn._resolve_llm`; `llm.py`; `llm_openai.py` l.87 |
| VoiceOrchestrator + RadioArbiter + PreRaceIntro; feed row kind talkback, priority 20; 40 preempts | `voice_orchestrator.py` imports + docstring; `arbiter.py`; priorities from contract/PR body |
| RadioAudioBus single player | FE PR #8 as cited in PR #40 body (not on FE baseline 45c0e8f) |
| policy.py only used in tests | grep of PR #40 patches: only `tests/test_engineer_v2_intro.py` imports it; PROJECT_STATUS "V2 P6 — proactive radio: Planned" |

## To freeze after M1
Final names after merge (Q7), FE #8 merge state, live latency results.

## Round 4 — rebased to PR #40 @b8e7449 (Grok review + Dev Lead re-read of `voice_orchestrator.py`, `intro.py`, `turn.py` @b8e7449)

| Change | Evidence |
|---|---|
| Title basis → "BE PR #40 @b8e7449 (open); FE PR #8"; header "Draft – to be frozen after M1 live test" kept | b8e7449 commit |
| `/api/radio/speak`: talkback synth cap 6 s (`talkback_synth_cap_s`, env `F1_TALKBACK_SYNTH_CAP_S`), other kinds 6 s (`TTS_DEFAULT_S`); 409 reasons interrupted · stale (> 120 s) · voice unconfigured · preempted | `voice_orchestrator.py` L35–38, L146–156, L252; `SPEAK_MAX_AGE_S = 120` L38; `speak_block_reason` L75–105, L172–183; `main.py` v2-live L520–553 |
| LiveTurn caps: STT 2.5 s, LLM 1.5 s (TTS 2.0 s removed) | `turn.py` @b8e7449 L78–79 (Grok cited L76–77 at an earlier read) |
| Added artifact "Holding line talkback_ack — "Copy, give me a second." — priority 20, prerecorded clip, after 1.5 s, skipped if answer ready; page does not play this kind yet"; edges VO → ACK (`publish_holding_ack`) → live_messages | `ACK_KIND` L40–43 (comment: page ignores it until the kind is added); `publish_holding_ack` L426–477 (`PRIORITY_CONVERSATION`, `AUDIO_RECORDED`); `ack_delay_s` 1.5 s L128–143. The exact text "Copy, give me a second." is from the owner's brief / b8e7449 commit; the clip text itself is passed in (`clip["text"]`) and was not re-read by Dev Lead |
| `policy.py` relabelled "not imported on the live stack; live use Planned (UC9)"; the dashed "not wired live" edge to VoiceOrchestrator removed | `voice_orchestrator.py` imports only `IntroState, PreRaceIntro` from `intro.py` (L30); `intro.py` does not import `policy` |
| VoiceOrchestrator label "+ RadioArbiter + PreRaceIntro (intro.py)" | L30, `announce` → `intro.maybe_intro` |
| Race control page: `race-radio.js` named; new edge "typed question" → `/api/race-engineer/talk` | FE #8 @8522094 `race-radio.js` L286–297 |
| RadioAudioBus single player confirmed | FE #8 @8522094 `race-radio.js` L143–207, L236–238 (`activePlayer`, `enqueueBus`, `stopActivePlayback`) |
| Realtime 410 confirmed (unchanged) | `voice_orchestrator.py` L44–56 |

FE PR #8: cited `8522094` only (current head, confirmed by Grok 2026-11-14).

policy.py (Grok-confirmed): not imported on the live stack. `voice_orchestrator.py` imports `PreRaceIntro` from `engineer_v2/intro.py` (L30); `intro.py` imports only `contract` and `session_lifecycle` (re-read by Dev Lead @b8e7449). D10 text unchanged.


### Round 4b — holding lines (Grok-confirmed, 2026-11-14)

| Change | Evidence |
|---|---|
| ACK artifact now shows both holding lines: "Copy, give me a second." / "Copy, I'll come back to you.", priority 20, prerecorded clips | `telemetry/phase9_radio.py` CATALOG `PHASE9_ACK_001` ('Copy, give me a second.'), `PHASE9_ACK_002` ('Copy, I'll come back to you.'), `HOLDING_ACK_IDS`; clips prerecorded by `telemetry/phase9_radio_build.py`; `voice_orchestrator.py` L43 `ACK_KIND = "talkback_ack"`. Dev Lead's connector read of `phase9_radio.py` was truncated, so the catalog lines rest on Grok's confirmation |
| Title basis now "BE PR #40 @b8e7449 (open; PR head will move); FE PR #8 @8522094" | — |

**Evidence @b8e7449; PR head will move** (a baseline merge, 19e99c7, is expected on PR #40). D10 stays labelled "Draft – to be frozen after M1 live test"; re-verify line numbers on the new head before freezing.

Verified by Dev Lead 2026-11-14

## Round 5 — readability pass (no fact changes)

Re-rendered with Graphviz dot, rectangle component style, fonts 15–16 px. Still too wide for a 16 cm portrait column (≈ 2.8 pt). Left as is because D10 is a draft that will be redrawn when frozen after the M1 live test (on the post-merge PR head); use the D01/D02 numbered-legend approach then.
