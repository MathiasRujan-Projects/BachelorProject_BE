# Build 2 launch pack — V2 tool orchestrator (feature/v2-orchestrator)

## Tags (annotated; Mathias tags after merge)
- Backend `Tiaszz-03/BachelorProject_BE`: future tag `build-2` → commit **`PLACEHOLDER_SHA`** (branch head before tag; replace after merge).
- Rollback / fallback: tag `build-1` on commit `3ccef674` (unchanged). Do not move `build-1` tags.
- Frontend: reuse tag `build-1` → `7d9bfc69` in `BachelorProject_FE_build1` (see FE compatibility below).

## Tests at orchestrator head (safe settings: `F1_RADIO_PLANNER=rules`, `F1_PG_ENABLED=0`, no DB)
Recorded on CI/agent VM at PR head (see PR body for exact counts). Baseline at `115cb27`: **1849** ran, **1799** passed, **0** failed, **8** errors (pre-existing env), **42** skipped.

## Setup on Mathias's PC (separate clone; do not touch working trees)
1. `git clone https://github.com/Tiaszz-03/BachelorProject_BE.git Backend-build2` then `git checkout feature/v2-orchestrator` (or `build-2` after tag).
2. Reuse **Frontend build-1**: `BachelorProject_FE_build1` at tag `build-1` (no FE clone change).
3. **ElevenLabs-Radio**: sibling `..\ElevenLabs-Radio` of `Backend-build2` (same parent folder as Build 1 / main Backend). Do **not** clone fresh.
4. Backend venv: `python -m venv .venv; .\.venv\Scripts\Activate.ps1; pip install -r requirements.txt`
5. Holding-line clips: run `scripts/check_live_test_env_build2.ps1` — if only `PHASE9_ACK_001/002` missing, `python -m telemetry.phase9_radio_build` (~$0.002 ElevenLabs).
6. Preflight: `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\check_live_test_env_build2.ps1 -EnvFile <path to main Backend .env>`
7. Launch: `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start_live_test_build2.ps1 -EnvFile <path to main Backend .env> -FrontendDir <path to BachelorProject_FE_build1>`
8. Browser: http://localhost:5173/simulated_final/ — click once (audio unlock). PTT: Right Ctrl / wheel on Profile page.
9. Health: http://127.0.0.1:8000/api/race-engineer/health → `engineer_v2_live` true, key/voice booleans true, `udp_listening` true.

**Untouched folders:** original `Backend` (uncommitted work), `Backend-build1`, `Frontend-build1`.

The `.env` is loaded by path (`-EnvFile`) from the main Backend checkout — never copied, printed, or committed.

## Env variable names (values stay in the existing .env)
**Required:** `OPENAI_API_KEY` (or `OPEN_AI_API_KEY`), `ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID`, `ELEVENLABS_MODEL_ID` (expects `eleven_v4`).

**Optional:** `F1_ENGINEER_V2_MODEL`, `F1_TALKBACK_TTS_MODEL`, `F1_ENGINEER_V2_V1_BRIDGE_TIMEOUT_S`, `F1_ENGINEER_V2_LLM_TIMEOUT_S`, `F1_TALKBACK_SYNTH_CAP_S`, `F1_ENGINEER_V2_TALK_TIMEOUT_S`, `F1_ENGINEER_V2_P6_LANGUAGE`, `F1_ENGINEER_V2_TTS_USD_PER_CHAR`.

**Set by Build 2 launcher (names only):** see flag table in PR / below.

## In-game telemetry (EA SPORTS F1 25 + 2026 Season Pack)
UDP Telemetry On; Broadcast; IP = this PC (`127.0.0.1` if same machine); Port **20777**; UDP format 2025 or 2026 (`m_packetFormat >= 2026` → 2026 layout).

## Logs / diagnostics
| Path | Content |
|------|---------|
| `logs/live_test_<timestamp>/` | `api.log`, `live_race_engineer.log`, `talkback.log`, `frontend.log` |
| `logs/voice_talkback/voice_latency.jsonl` | **E2E voice latency per driver question** (Build 2) |
| `logs/voice_talkback/events.jsonl` | Talkback turn log |
| `logs/voice_talkback/radio_delivery.jsonl` | Delivery / cost |
| `logs/engineer_v2/trace.jsonl` | Orchestrator + tool trace (per driver turn when `F1_ENGINEER_V2_TRACE=1`) |
| `logs/live_validation/` | `F1_LIVE_DIAG=1` session JSONL |

**Latency summaries after session:**
```text
python scripts/voice_latency_summary.py
python scripts/trace_latency_summary.py
```
`speech_end_to_audio_ms` in `voice_latency.jsonl` is **PTT release or transcript-final → first answer audio byte ready** at `/api/radio/speak` (browser playback start proxy). Stage splits: `stt_ms`, `orchestration_ms`, `tts_ms`, plus orchestration detail in `trace.jsonl`.

## Build 2 flag table (launcher values)
| Flag | Build 2 | Why |
|------|---------|-----|
| `F1_RADIO_PLANNER` | `rules` | Safe live test; no GPT radio planner / DB |
| `F1_PG_ENABLED` | `0` | No production DB |
| `F1_ENGINEER_V2_LIVE` | `1` | V2 live path (required) |
| `F1_ENGINEER_V2_LLM` | `openai` | Tool orchestrator + phrasing (`tests/test_engineer_v2_llm_openai.py`, live smoke) |
| `F1_ENGINEER_V2_TOOLS` | `1` | **Tool-calling orchestrator** — `tests/test_engineer_v2_tool_orchestrator.py`, multipart, latency tests |
| `F1_ENGINEER_V2_TRACE` | `1` | Trace JSONL + `trace_latency_summary.py` (default on) |
| `F1_TALKBACK_ACK_S` | `1.5` | Holding line (Build 1 validated) |
| `F1_LIVE_DIAG` | `1` | Live validation logs |
| `F1_ENGINEER_V2_P6_SHADOW` | `0` | P6 tick thread **not wired** to `live_race_engineer`/`main` yet — shadow mode has no live effect |
| `F1_ENGINEER_V2_P6_LLM` | `0` | Proactive LLM variant picker off until P6 live |
| `F1_P6_LIVE_EVAL` | `0` | Offline eval only (`run_p6_live_api_eval.py`) |
| `F1_TALKBACK_TTS_FIRST_SENTENCE` | `0` | Optional latency exp.; not live-validated (`tests/test_engineer_v2_orchestrator_latency.py` only) |
| `F1_HTTP_REUSE` | `0` | OpenAI keep-alive; enabled only in P6 live eval harness, not live-validated |
| `F1_ENGINEER_V2_TOOL_SCHEMA_COMPACT` | default `1` | On by default in code; no reason to disable for live |
| `F1_ENGINEER_V2_V1_BRIDGE_TIMEOUT_S` | default `2.0` | V1 fallback cap (Build 1) |

## Active in Build 2 (vs Build 1)
Everything in **Build 1 active**, plus:
- **V2 tool-orchestrated talkback** (`F1_ENGINEER_V2_TOOLS=1`): OpenAI parallel tool calls, multipart composer (`gap + compound` questions), grounding + Phase 5 text guards unchanged.
- **Trace + voice latency JSONL** for live latency measurement.
- **V1 proactive lap radio**, safety/SC/VSC/flag, critical preemption — unchanged (`live_race_engineer`).

## Shadow / incomplete (not spoken live in Build 2)
| Item | Reason |
|------|--------|
| `forecast_tyre_cliff` (P6) | E0: `beats_persistence=false` on real replay corpus (`docs/v2/ORCHESTRATOR_P6_DESIGN.md` §9.1); detector stays **shadow** disposition |
| P6 proactive **speech** on track | `P6TickThread` not started in API/live engineer; `F1_ENGINEER_V2_P6_SHADOW=0` |
| `F1_ENGINEER_V2_P6_LLM` proactive phrasing | Off in launcher |
| Realtime second voice | `410` when `F1_ENGINEER_V2_LIVE=1` |
| Profile style in phrasing | Not in scope |

**Guards unchanged:** Phase 5 sole BOX/STAY OUT authority; LLM never issues pit calls; critical bypasses LLM; P6 shadow restrictions for forecast cliff.

## Frontend compatibility (FE `build-1` / `7d9bfc69`)
**Verdict: reuse Frontend build-1.** `race-radio.js` already handles `talkback`, `talkback_ack`, dynamic `/api/radio/speak`, priority preemption, and recorded clips. Build 2 does not add new feed kinds for driver talkback. P6 proactive lines are **not** published live in Build 2; if enabled later, lines would use existing `lap_radio`-class priorities — FE plays unknown urgent kinds at priority ≥ 30. No FE changes required for Mathias's first orchestrator test.

## Live test checklist
1. Health: `engineer_v2_live` true; no secrets in JSON.
2. Drive a lap: V1 proactive lap radio still fires.
3. Free-form questions (not limited to 19 intents): grounded tool answers or controlled fallback (not blind "Say again?" on compounds).
4. Multipart: e.g. gap ahead **and** opponent tyre compound in one question.
5. Holding line ~1.5 s when answer audio slow; quick answer skips ack.
6. Phase 5 pit quote: "Should we box?" reflects STAY OUT/BOX; **no** new pit call from LLM.
7. BOX from pit window: recorded Phase 5 line, not LLM.
8. Critical/safety during talkback: critical plays; talkback interrupted.
9. After session: `voice_latency_summary.py` → note **p50/p95** `speech_end_to_audio_ms`.
10. `trace_latency_summary.py` → orchestration / tool / LLM round percentiles.
11. Reload race page: no talkback replay (`sessionStorage` spoken ids).
12. Rollback drill: known-good **Build 1** launcher if orchestrator misbehaves.

## Six levels
- **Implemented:** tool orchestrator + trace + voice latency logging + launch scripts.
- **Merged + integrated:** PR into `feature/v2-orchestrator` (not `main`).
- **Passing automated tests:** safe regression at head (see PR).
- **Ready for live:** after preflight + holding ack clips on PC.
- **Live-validated:** Mathias first in-game test (Build 2 goal).
- **Missing:** P6 live tick + validated proactive air; E0 pass for forecast cliff; optional HTTP reuse / first-sentence TTS live tuning.