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
5. **Docker Desktop** running with PostgreSQL container **`simracing-db`** (local lap recording when `F1_PG_ENABLED=1`). Skip with `-NoRecording` on the launcher or `F1_PG_ENABLED=0` in the shell.
6. Holding-line clips: run `scripts/check_live_test_env_build2.ps1` — if only `PHASE9_ACK_001/002` missing, `python -m telemetry.phase9_radio_build` (~$0.002 ElevenLabs).
7. Preflight: `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\check_live_test_env_build2.ps1 -EnvFile <path to main Backend .env>`
8. Launch: `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start_live_test_build2.ps1 -EnvFile <path to main Backend .env> -FrontendDir <path to BachelorProject_FE_build1>`
9. Browser: http://localhost:5173/simulated_final/ — click once (audio unlock). PTT: Right Ctrl / wheel on Profile page.
10. Health: http://127.0.0.1:8000/api/race-engineer/health → `engineer_v2_live` true, key/voice booleans true, `udp_listening` true.

**Untouched folders:** original `Backend` (uncommitted work), `Backend-build1`, `Frontend-build1`.

The `.env` is loaded by path (`-EnvFile`) from the main Backend checkout — never copied, printed, or committed.

## Env variable names (values stay in the existing .env)
**Required:** `OPENAI_API_KEY` (or `OPEN_AI_API_KEY`), `ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID`, `ELEVENLABS_MODEL_ID` (expects `eleven_v4`).

**Optional:** `F1_ENGINEER_V2_MODEL`, `F1_TALKBACK_TTS_MODEL`, `F1_ENGINEER_V2_V1_BRIDGE_TIMEOUT_S`, `F1_ENGINEER_V2_LLM_TIMEOUT_S`, `F1_TALKBACK_SYNTH_CAP_S`, `F1_ENGINEER_V2_TALK_TIMEOUT_S`, `F1_ENGINEER_V2_TTS_USD_PER_CHAR`.

**Language (exam default English):** Answers, P6 proactive lines, and engineer speech default to **English**. Set `F1_ANSWER_ITALIAN=1` only if you need Italian radio replies. **`TALKBACK_LANGUAGE`** sets **STT / Whisper locale only** (e.g. `it-IT` when the driver speaks Italian). It does **not** switch engineer answer language — that is `F1_ANSWER_ITALIAN` only.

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
| `logs/engineer_v2/trace.jsonl` | Orchestrator + tool trace (driver turns + proactive P6) |
| `logs/engineer_v2/p6_shadow.jsonl` | **P6 shadow / deduped** rows (what would have been said + `p6_air` gate) |
| `logs/live_validation/` | `F1_LIVE_DIAG=1` session JSONL |

**Latency summaries after session:**
```text
python scripts/voice_latency_summary.py
python scripts/trace_latency_summary.py
```
`speech_end_to_audio_ms` in `voice_latency.jsonl` is **PTT `record_until` return (before STT) → full answer WAV buffered** at `/api/radio/speak` (playback-start proxy). Only turns registered from `/api/race-engineer/talk` are logged (not P6 or intro speak). Logged stage splits: `stt_ms`, `orchestration_ms` (tool loop through compose/grounding/fallback), `tts_ms`, plus detail in `trace.jsonl`.

## Build 2 flag table (launcher values)
| Flag | Build 2 | Why |
|------|---------|-----|
| `F1_RADIO_PLANNER` | `rules` | Safe live test; no GPT radio planner / DB |
| `F1_PG_ENABLED` | `1` (launcher default) | Local lap recording via Docker `simracing-db`; set `0` or use `-NoRecording` to disable |
| `F1_ENGINEER_V2_LIVE` | `1` | V2 live path (required) |
| `F1_ENGINEER_V2_LLM` | `openai` | Tool orchestrator + phrasing (`tests/test_engineer_v2_llm_openai.py`, live smoke) |
| `F1_ENGINEER_V2_TOOLS` | `1` | **Tool-calling orchestrator** — `tests/test_engineer_v2_tool_orchestrator.py`, multipart, latency tests |
| `F1_ENGINEER_V2_TRACE` | `1` | Trace JSONL + `trace_latency_summary.py` (default on) |
| `F1_TALKBACK_ACK_S` | `1.5` | Holding line (Build 1 validated) |
| `F1_LIVE_DIAG` | `1` | Live validation logs |
| `F1_ENGINEER_V2_P6_LIVE` | `1` | **`P6TickThread` in API** (`main.py` startup); validated detectors on air |
| `F1_ENGINEER_V2_P6_ON_AIR` | `sim_alternative_loss` | Explicit allowlist (`p6_airgate.py`); override with comma-separated ids |
| `F1_ENGINEER_V2_P6_SHADOW` | `0` | Replay-only shadow mode; live uses `P6_LIVE` |
| `F1_ENGINEER_V2_P6_LLM` | `0` | Deterministic `p6_render.py` templates only (LLM phrasing unvalidated live) |
| `F1_ENGINEER_V2_P6_COOLDOWN_S` | default `45` | Per-detector on-air cooldown |
| `F1_ENGINEER_V2_P6_SIM_MATERIAL_DELTA_S` | default `0.5` | Re-air sim alt only if signed rounded loss moves ≥ this (speech tenths) |
| `F1_ENGINEER_V2_P6_SIM_STINT_CAP` | default `2` | Max sim-alternative airings per tyre stint |
| `F1_ENGINEER_V2_P6_SIM_MIN_MAG_S` | `1.5` (launcher) | Min \|alt loss\| before proactive sim air. Half-second above the locked BOX/STAY calibration flip (`ns1` `box_threshold_ms` **1253** ms vs Phase 5 v2 **1311** ms); below the **3.0** s range-judge material-regret band used in eval. Launcher sets `1.5`. |
| `F1_ENGINEER_V2_P6_V1_DEDUPE_S` | default `120` | Skip P6 if V1 lap radio covered same topic recently |
| `F1_P6_LIVE_EVAL` | `0` | Offline eval only (`run_p6_live_api_eval.py`) |
| `F1_TALKBACK_TTS_FIRST_SENTENCE` | `0` | Optional latency exp.; not live-validated (`tests/test_engineer_v2_orchestrator_latency.py` only) |
| `F1_HTTP_REUSE` | `0` | OpenAI keep-alive; enabled only in P6 live eval harness, not live-validated |
| `F1_BACKEND_DIR` | clone root (launcher) | Pins models, logs, `race_brief.json`, Phase 5 paths to this checkout (not sibling `Backend`) |
| `TALKBACK_LANGUAGE` | from `.env` if set | **STT locale only** (Whisper); not answer/P6 language |
| `F1_ANSWER_ITALIAN` | `0` (launcher default) | Engineer **answer** language on air (`1` = Italian replies) |
| `F1_ENGINEER_V2_TOOL_SCHEMA_COMPACT` | default `1` | On by default in code; no reason to disable for live |
| `F1_ENGINEER_V2_V1_BRIDGE_TIMEOUT_S` | default `2.0` | V1 fallback cap (Build 1) |

## Active in Build 2 (vs Build 1)
Everything in **Build 1 active**, plus:
- **V2 tool-orchestrated talkback** (`F1_ENGINEER_V2_TOOLS=1`): OpenAI parallel tool calls, multipart composer (`gap + compound` questions), grounding + Phase 5 text guards unchanged.
- **Trace + voice latency JSONL** for live latency measurement.
- **V1 proactive lap radio**, safety/SC/VSC/flag, critical preemption — unchanged (`live_race_engineer`).
- **P6 proactive (validated):** `sim_alternative_loss` → dynamic `lap_radio` on feed (`planner=p6`); FE `build-1` plays via existing `race-radio.js`.
- P6 **does not** duplicate recent V1 lap radio on the same topic (dedupe window) and **does not** talk over driver talkback.

### P6 on-air vs shadow (Build 2)
| Detector | Air | Evidence |
|----------|-----|----------|
| `sim_alternative_loss` | **ON** | `tests/test_p6_grounding.py`, `tests/test_p6_live_integration.py`, `strategy_alternatives` tool + Phase 5 sim |
| `forecast_tyre_cliff` | **SHADOW** | E0 `beats_persistence=false`; logged to `p6_shadow.jsonl` + trace `candidates[]` |
| Policy gaps/fuel/ERS (`decide()`) | **SHADOW** in live (not in `P6_ON_AIR` allowlist) | Avoid overlap with V1 lap radio |

## Shadow / incomplete (not spoken live in Build 2)
| Item | Reason |
|------|--------|
| `forecast_tyre_cliff` on air | E0 not passed — remains shadow until `reports/phase5_forecast_vs_persistence.json` passes |
| `F1_ENGINEER_V2_P6_LLM` proactive phrasing | Off in launcher |
| P6 policy lines (gap/fuel) on air | Not allowlisted; V1 covers lap/safety radio |
| Realtime second voice | `410` when `F1_ENGINEER_V2_LIVE=1` |
| Profile style in phrasing | Not in scope |

**Guards unchanged:** Phase 5 sole BOX/STAY OUT authority; LLM never issues pit calls; critical bypasses LLM; P6 shadow restrictions for forecast cliff.

## Frontend compatibility (FE `build-1` / `7d9bfc69`)
**Verdict: reuse Frontend build-1.** P6 on-air speech uses existing `kind=lap_radio` with `dynamic=true` (same path as other engineer commentary). `talkback` / `talkback_ack` unchanged. No FE repo changes.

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
12. **P6 sim line:** after a fresh Phase 5 brief + sim margin, hear one grounded alternative-loss comment (`planner=p6` in feed context); check `logs/engineer_v2/p6_shadow.jsonl` for cliff **shadow** rows with `p6_air=shadow`.
13. P6 does **not** repeat a V1 strategy line said in the last ~2 minutes; does **not** talk during talkback.
14. Rollback drill: known-good **Build 1** launcher if orchestrator misbehaves.

## Six levels
- **Implemented:** tool orchestrator + P6 live tick (validated on-air) + trace + voice latency + launch scripts.
- **Merged + integrated:** PR into `feature/v2-orchestrator` (not `main`).
- **Passing automated tests:** safe regression at head (see PR).
- **Ready for live:** after preflight + holding ack clips on PC.
- **Live-validated:** Mathias first in-game test (Build 2 goal).
- **Missing:** E0 pass for `forecast_tyre_cliff` on air; P6 LLM phrasing live; optional HTTP reuse / first-sentence TTS tuning.