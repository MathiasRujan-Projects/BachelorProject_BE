> Fallback build. Superseded for the first in-game test by Build 2 (see BUILD2_LAUNCH_PACK.md on feature/v2-orchestrator once tagged).
# Build 1 launch pack (frozen) — 14 Nov 2026

## Tags (annotated, frozen)
- Backend Tiaszz-03/BachelorProject_BE: `build-1` (tag obj a7a3e262) -> commit 3ccef674 (baseline incl. #40 talkback+holding ack, #50 launch kit, #51 forecast + V1 bridge). Rollback points: f3ff1b3 (before #50), 26e56a3 (before #51).
- Frontend Tiaszz-03/BachelorProject_FE: `build-1` (tag obj 9b6c3512) -> commit 7d9bfc69 (#8 single playback bus, V2 talkback, holding ack playback).

## Tests at the tagged commits (F1_RADIO_PLANNER=rules, F1_PG_ENABLED=0, no DB)
| Suite | Ran | Passed | Failed | Errors | Skipped |
|---|---|---|---|---|---|
| BE safe regression | 1667 | 1625 | 0 | 0 | 42 |
| BE test_engineer_v2*.py | 178 | 178 | 0 | 0 | 0 |
| BE test_radio*.py | 141 | 107 | 0 | 0 | 34 (ElevenLabs library not on CI VM) |
| FE node race-radio.test.js | 40 | 40 | 0 | - | - |
CI safe-regression green on both merged PRs.

## Setup on Mathias's PC (separate folders; main Backend checkout with 7 uncommitted changes untouched)
1. `git clone https://github.com/Tiaszz-03/BachelorProject_BE.git BachelorProject_BE_build1` then `git checkout build-1`
2. `git clone https://github.com/Tiaszz-03/BachelorProject_FE.git BachelorProject_FE_build1` then `git checkout build-1`
3. ElevenLabs-Radio: reuse the existing library already next to the Backend (it must be the sibling `..\ElevenLabs-Radio` of the build-1 Backend folder, i.e. same parent folder). Do NOT clone fresh.
4. Backend venv: `python -m venv .venv; .\.venv\Scripts\Activate.ps1; pip install -r requirements.txt`
5. Holding-line clips: first check which catalog clips are missing in the library; only if ONLY PHASE9_ACK_001/002 are missing, run `python -m telemetry.phase9_radio_build` (records just those two, ~$0.002). If more are missing: stop and ask Mathias.
6. Preflight: `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\check_live_test_env.ps1 -EnvFile <path to main Backend .env>`
7. Launch: `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start_live_test.ps1 -EnvFile <path to main Backend .env> -FrontendDir <path to BachelorProject_FE_build1>`
   Order: API uvicorn 127.0.0.1:8000 -> health OK -> live_race_engineer -v -> voice_talkback -> frontend :5173. Ctrl+C stops all.
8. Browser: Chrome/Edge http://localhost:5173/simulated_final/ , click once (audio unlock), keep tab in foreground. Push-to-talk = Right Ctrl / wheel button set on Profile page http://localhost:5173/analytics/.
9. Health: http://127.0.0.1:8000/api/race-engineer/health -> engineer_v2_live true, key/voice booleans true, udp_listening true.

The .env is loaded by path (-EnvFile) from the main Backend checkout: never copied, printed or committed.

## Env variable names (values stay in the existing .env)
Required: OPENAI_API_KEY (or OPEN_AI_API_KEY), ELEVENLABS_API_KEY, ELEVENLABS_VOICE_ID, ELEVENLABS_MODEL_ID (expects eleven_v4).
Optional: F1_ENGINEER_V2_MODEL (default gpt-4.1-mini), F1_TALKBACK_TTS_MODEL, F1_ENGINEER_V2_V1_BRIDGE_TIMEOUT_S (default 2.0).
Set by the launcher: F1_RADIO_PLANNER=rules, F1_PG_ENABLED=0, F1_ENGINEER_V2_LIVE=1, F1_ENGINEER_V2_LLM=openai, F1_TALKBACK_ACK_S=1.5, F1_LIVE_DIAG=1. Do not set F1_RADIO_GROW.

## In-game telemetry (EA SPORTS F1 25 with the 2026 Season Pack)
UDP Telemetry On; Broadcast; IP = this PC (127.0.0.1 if same machine); Port 20777; UDP format 2025 or 2026 both accepted (header m_packetFormat >= 2026 -> 2026 layout); send rate not checked in code (any rate the game offers is read; leave the game default).

## Logs / diagnostics
logs/live_test_<timestamp>/ (api.log debug, live_race_engineer.log -v, talkback.log, frontend.log), logs/voice_talkback/radio_delivery.jsonl, logs/live_validation/ (F1_LIVE_DIAG=1). Send back the whole live_test folder after the session.

## Active in build 1
- V2 voice talkback (PTT -> local STT -> OpenAI picks one of 19 intents and rewords a grounded template -> ElevenLabs same voice).
- Holding line after ~1.5 s (PHASE9_ACK_001/002), then the real answer.
- Unrecognised questions -> V1 rule answers (2 s cap); still "Say again?" if V1 has nothing. A V1 line that would make a pit call Phase 5 didn't make is replaced by "The call isn't current. I have not changed the plan."
- Weather forecast answers from UDP forecast samples (or "not available").
- Phase 5 = sole authority for BOX/STAY OUT; LLM never issues pit calls.
- V1 proactive lap radio, safety/SC/VSC/flag calls, critical preemption of talkback.

## Not in build 1 / incomplete
- OpenAI tool-calling orchestrator (OpenAI does not call ML/strategy tools yet) — next phase, isolated branch.
- V2 proactive radio (P6) — policy detectors exist but not wired live.
- Profile style in phrasing; Realtime second voice (410 while V2 live); portable launcher; game control (accepted limitation).
NOTE: docs/LIVE_TEST_BUILD1.md at the tag still lists the forecast and V1 bridge as "not in build 1" and checklist #6 as "Say again?" — outdated by #51; this pack is correct. Doc fix goes in a later docs PR (tag not moved).

## Live test checklist
1. Health endpoint: engineer_v2_live true, key/voice true, no secrets in JSON.
2. Drive a lap: at least one proactive lap radio.
3. PTT "How's the car behind?": one talkback answer, same voice as the radio.
4. Slow answer: holding line ~1.5 s after release, then the answer.
5. Follow-up "Is he faster?": uses the car behind as referent.
6. A question outside the 19 topics (e.g. damage, tyre temps): V1 answer; nonsense: "Say again?".
7. "What's the forecast?" / "Air temperature?": grounded value or "not available" (never a guess).
8. "Should we box?" with fresh Phase 5: quotes STAY OUT/BOX; /api/race-engineer/brief action unchanged.
9. BOX call from pit window: recorded box line, not LLM.
10. Critical/safety line during talkback: critical plays, talkback interrupted.
11. SC/VSC/flag call on the feed.
12. Reload race page after talkback: no replay.
13. Quick answer: no holding line if audio ready before 1.5 s.
14. "Box next lap?" chat: no new pit call from the LLM.
Note: strategy answers need live_race_engineer running and one completed green lap, otherwise "not current".

## Six levels
- Implemented: all of "Active in build 1".
- Merged + integrated: BE 3ccef67 + FE 7d9bfc6 (tags build-1).
- Passing automated tests: yes (table above).
- Ready for live: yes, after PC setup steps 1-6 pass.
- Live-validated: nothing yet (Mathias's test).
- Missing: orchestrator tool-calling, P6 proactive V2, profile style, Realtime second voice, portable launcher.
