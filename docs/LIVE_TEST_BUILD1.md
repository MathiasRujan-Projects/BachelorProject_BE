# Live Test Build 1 — launch kit

Manual live test on Mathias's Windows PC. **No production database:** keep `F1_PG_ENABLED=0`. Do not run `validate_e2e.py` or database-mutation tests from this kit.

**Game:** EA SPORTS F1 25 with the 2026 Season Pack (in-game telemetry still uses the F1 UDP packet header the parser reads).

## Repos and folders

Use **separate checkouts** from the main trees you develop in.

| Piece | Remote | Ref | Folder (example) |
| --- | --- | --- | --- |
| Backend (this repo) | `Tiaszz-03/BachelorProject_BE` | branch `feature/race-engineer-baseline` at commit `f3ff1b3` or tag `build-1` when cut | `BachelorProject_BE_build1` |
| Frontend | `Tiaszz-03/BachelorProject_FE` | branch `feature/race-engineer-ui-baseline` at tag `build-1` | `BachelorProject_FE_build1` |
| Radio library (**required**) | `Tiaszz-03/ElevenLabs-Radio` | clone **beside** the Backend folder | `../ElevenLabs-Radio` |

`telemetry/radio_clips.py` loads lap/box audio from that sibling (`clips_root()`). `python -m telemetry.phase9_radio_build` only inspects the **ElevenLabs-Radio** tree (`radio_root()`); it does **not** read the Backend pack. It records each `CATALOG` row missing there (34 lines in `telemetry/phase9_radio.py`). **Fresh sibling clone:** empty manifest → the builder synthesizes the **full catalog** (many more ElevenLabs characters than the two holding lines alone). **Existing sibling** that already has the catalog MP3s → usually only **`PHASE9_ACK_001`** and **`PHASE9_ACK_002`** are still missing for live test. Before you run the builder, check whether `../ElevenLabs-Radio` is your long-standing library or a new clone. No ack-only flag; watch `new clips: N`.

```text
git clone https://github.com/Tiaszz-03/BachelorProject_BE.git BachelorProject_BE_build1
cd BachelorProject_BE_build1
git fetch origin feature/race-engineer-baseline
git checkout feature/race-engineer-baseline
# When the tag exists: git checkout build-1

git clone https://github.com/Tiaszz-03/ElevenLabs-Radio.git ../ElevenLabs-Radio

git clone https://github.com/Tiaszz-03/BachelorProject_FE.git BachelorProject_FE_build1
cd BachelorProject_FE_build1
git fetch origin feature/race-engineer-ui-baseline
git checkout feature/race-engineer-ui-baseline
# When the tag exists: git checkout build-1
```

Backend install (inside the build-1 Backend folder):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## In-game UDP telemetry

| Setting | Value | Source |
| --- | --- | --- |
| UDP Telemetry | On | Required for the backend listener |
| UDP mode | Broadcast | Game sends to your PC's IP; listener binds all interfaces |
| Target IP | This PC's LAN address (same machine: often `127.0.0.1` or your adapter IP) | `UdpTelemetryListener` default host `0.0.0.0` in `main.py` |
| Port | **20777** | `main.py` → `UdpTelemetryListener(..., port=20777)`; `telemetry/replay/contract.py` `LIVE_UDP_PORT = 20777` |
| Send rate | Not validated in code — the listener reads whatever the game sends | `telemetry/udp_listener.py` receive loop (no rate gate) |
| Packet format | **`m_packetFormat`** uint16 at bytes 0–1; **≥ 2026** → 2026 layout, otherwise 2025 | `telemetry/parser.py` `_layout_for_packet` L202–207; `telemetry/replay/contract.py` `read_packet_format` L155–159 |

**2025 vs 2026:** The parser **accepts both**. It picks the layout from the header (`packet_format >= PACKET_FORMAT_2026` → 2026, else 2025). Packets with an unparseable header are dropped (`parse_f1_packet` returns `None` when `_unpack_header` fails). A header/format mismatch (wrong layout for payload size) can yield partial or wrong fields; extra 2026-only packet types are skipped when `packet_format < PACKET_FORMAT_2026` (for example `telemetry/parser.py` L1174–1175).

Check listener health after the API is up: `GET http://127.0.0.1:8000/api/race-engineer/health` → `udp_listening`, `udp_packet_count`, `game_data_live`.

## Environment variables (names only)

Keep the real `.env` in your **main** Backend checkout only. The launch script loads **names and values** from that file into the process environment but never prints or logs values.

**Must be present** in `-EnvFile` (non-empty):

- `OPENAI_API_KEY` *(or `OPEN_AI_API_KEY`)*
- `ELEVENLABS_API_KEY`
- `ELEVENLABS_VOICE_ID`
- `ELEVENLABS_MODEL_ID` *(talkback uses this or `eleven_v4` when unset; V2 live test expects `eleven_v4`)*

**Optional provider overrides** (not required for build 1):

- `F1_ENGINEER_V2_MODEL` — OpenAI model for classify/phrase (default `gpt-4.1-mini` in `telemetry/engineer_v2/llm_openai.py`)
- `F1_TALKBACK_TTS_MODEL` — ElevenLabs model for talkback only
- `OPEN_AI_API_KEY` — alternate name for OpenAI key

**Set by `scripts/start_live_test.ps1`** (do not rely on them in the main `.env`):

- `F1_RADIO_PLANNER=rules`
- `F1_PG_ENABLED=0`
- `F1_ENGINEER_V2_LIVE=1`
- `F1_ENGINEER_V2_LLM=openai`
- `F1_TALKBACK_ACK_S=1.5`
- `F1_LIVE_DIAG=1` (live validation JSONL; same as default in `telemetry/live_diagnostics.py`)

Do **not** set `F1_RADIO_GROW` for this test.

Processes also load `Backend/.env` and `../ElevenLabs-Radio/.env` via python-dotenv when started from Backend; the script's `-EnvFile` must cover keys for the build-1 tree.

### Phase 9 clips in ElevenLabs-Radio (once per machine)

From the build-1 Backend folder, with the same keys in the environment as your main `.env` (load `-EnvFile` into the session first, or run from a shell that already has them):

```text
python -m telemetry.phase9_radio_build
```

The builder walks all **34** `CATALOG` entries and writes only into the sibling clone. It does not look at `models/phase9/.../pack` on disk. **If `../ElevenLabs-Radio` is new** (no `metadata/phase9_radio.json` with the catalog clips yet), expect **34** new MP3s and a larger ElevenLabs bill. **If you reuse your main library** and the catalog is already there, the live-test gap is usually the two **holding acks** only (`PHASE9_ACK_001` / `PHASE9_ACK_002`); skipped checksum matches cost nothing. Check whether the sibling folder already exists **before** you run this command. Preflight verifies those two acks under the library. Missing ack MP3s → holding line skipped at runtime (`telemetry/phase9_radio.py` `holding_ack_clip`).

## Preflight

```powershell
cd BachelorProject_BE_build1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\check_live_test_env.ps1 -EnvFile <path>
```

(Checks Python, imports, env **names**, the `ElevenLabs-Radio` sibling, holding-ack clips under that library, and UDP 20777.) If the sibling check passes but the ack check fails, confirm whether `../ElevenLabs-Radio` is a **fresh** clone (you may need the full `phase9_radio_build` run) or an **existing** library (you likely only need the two ack lines).

## Launch (backend + optional frontend)

```powershell
cd BachelorProject_BE_build1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start_live_test.ps1 -EnvFile <path> [-FrontendDir <path>]
```

**Process order:** API (`uvicorn` `127.0.0.1:8000`) → wait for `GET /api/race-engineer/health` → `python -m telemetry.live_race_engineer -v` → `python -m telemetry.voice_talkback` → optional frontend `start-dev.ps1`.

Logging flags (already in the project): API `--log-level debug`; live engineer `-v` / `F1_LIVE_DIAG=1`; talkback default INFO.

**Ctrl+C** in the launcher stops all child processes.

**Logs:** `Backend/logs/live_test_<timestamp>/` → `api.log`, `live_race_engineer.log`, `talkback.log`, and `frontend.log` when `-FrontendDir` is set. Also useful after the run: `logs/voice_talkback/radio_delivery.jsonl`, `logs/live_validation/` (when diag is on).

Send back the whole `logs/live_test_<timestamp>/` folder after the session.

## Frontend

**Repo:** [Tiaszz-03/BachelorProject_FE](https://github.com/Tiaszz-03/BachelorProject_FE), branch `feature/race-engineer-ui-baseline`, at the `build-1` tag — clone into a **separate folder** (see table above).

**Requires:** Python on PATH (static server). Node.js only if `analytics/index.html` is missing; then `start-dev.ps1` runs `npm install` and `npm run build` inside `analytics-dashboard`.

After backend processes are listening on port **8000**, from the FE folder:

```powershell
.\start-dev.ps1
```

That serves **port 5173** with `python -m http.server 5173`.

1. Open **http://localhost:5173/simulated_final/** (site root redirects there) in **Chrome or Edge**.
2. **Click once** on the page so the browser allows audio playback; keep the tab in the **foreground** during the test.
3. **Push-to-talk is not in the page.** It runs in the **backend talkback** process (Right Ctrl and/or the wheel button configured under the dashboard **Profile** page at **http://localhost:5173/analytics/**).

You can pass `-FrontendDir` to `start_live_test.ps1` to start the frontend as a fourth logged process instead of a separate terminal.

## Build 1 scope

| Active in build 1 | Evidence |
| --- | --- |
| V2 voice talkback (`POST /api/race-engineer/talk`) | `F1_ENGINEER_V2_LIVE=1`; `telemetry/voice_talkback/service.py` |
| Holding ack (`talkback_ack`, `PHASE9_ACK_*`) | `telemetry/engineer_v2/voice_orchestrator.py`; `F1_TALKBACK_ACK_S` |
| Phase 5 pit call (STAY_OUT / BOX) | `telemetry/live_race_engineer.py`; brief unchanged by LLM (`docs/V2_LIVE_TEST.md` §5) |
| Safety / SC / VSC / flags on feed | Live race engineer + critical preemption |
| Critical preemption of talkback | `telemetry/engineer_v2/voice_orchestrator.py`; `docs/V2_LIVE_TEST.md` §4 |
| V1 proactive lap radio | `telemetry/live_race_engineer.py` publishes `lap_radio` |

| Not in build 1 (or incomplete) | Notes |
| --- | --- |
| Weather **forecast** in V2 intelligence | Session weather exists on UDP; V2 P6 / forecast strategy not productised (`docs/project-management/PROJECT_STATUS.md`) |
| V1 answer bridge | With V2 live, talkback posts to V2, not legacy `voice_talkback.query` playback (`telemetry/voice_talkback/__main__.py`) — build 2 |
| P6 proactive intelligence | `engineer_v2/policy.py` foundation only; planned proactive radio |
| Profile **style** in phrasing | Profile load exists; no dedicated style layer in live turn |
| Second voice (Realtime) | `POST /api/race-engineer/realtime/connect` → **410** when `F1_ENGINEER_V2_LIVE=1` |
| Portable launcher | Not in this kit (use these scripts) |
| Game control | No inputs sent to the game (`models/phase9/voice_talkback_v1/MFD_CONFIRMATION_LIMITATIONS.md`) |

## Live test checklist

| # | Step | Expected result | Pass / fail |
| --- | --- | --- | --- |
| 1 | Health: `GET /api/race-engineer/health` | `engineer_v2_live` true; key/voice booleans true; no secrets in JSON | ☐ |
| 2 | Drive one lap; listen for proactive **lap radio** | At least one `lap_radio` (or planned silence if rules say so) | ☐ |
| 3 | PTT: “How's the car behind?” | One `talkback` row; **same ElevenLabs library voice** as radio | ☐ |
| 4 | Ask something that needs a **slow** LLM/TTS (or throttle network) | **Holding** line ~1.5 s after release (`PHASE9_ACK_001` or `_002`) | ☐ |
| 5 | Follow-up: “Is he faster?” | Answer uses prior referent (car behind) | ☐ |
| 6 | **Unknown** / nonsense question | Text **“Say again?”** (build 1; `telemetry/engineer_v2/conversation.py`) | ☐ |
| 7 | “Should we box?” with Phase 5 fresh | Quotes STAY_OUT or BOX; `GET /api/race-engineer/brief` **unchanged** `action` | ☐ |
| 8 | Trigger **BOX** call (pit window radio) | Recorded box line plays; not from LLM | ☐ |
| 9 | Safety **BOX** / critical recorded line while talkback plays | Critical plays; talkback `playback` → `interrupted`; `speak` false | ☐ |
| 10 | **SC / VSC / flag** call | Track/lap radio priority-40 style call on feed | ☐ |
| 11 | Reload race page after a finished talkback | **No replay** of interrupted or completed talkback | ☐ |
| 12 | Quick answer (keys healthy) | **No** holding ack if audio ready before `F1_TALKBACK_ACK_S` | ☐ |
| 13 | “Box next lap?” / pit strategy chat | **No new pit call** from LLM; Phase 5 still authoritative | ☐ |

## Reference

Detailed voice behaviour: `docs/V2_LIVE_TEST.md` (same commands and caps as this build).