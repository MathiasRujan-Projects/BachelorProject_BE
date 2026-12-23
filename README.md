# F1 26 Personal AI Race Engineer (backend)

Personalised race engineer for EA SPORTS F1 26: UDP telemetry in, Phase 5 pit authority out, radio and push-to-talk on top. Shadow outputs and forecasts are **not** pit instructions.

**Related:** [Frontend](https://github.com/MathiasRujan-Projects/BachelorProject_FE) · [ElevenLabs-Radio clips](https://github.com/MathiasRujan-Projects/ElevenLabs-Radio)

## What this repository does

| Layer | Responsibility |
| --- | --- |
| **Operational** | Phase 5 chooses `BOX` or `STAY_OUT` (live race engineer + `race_brief.json`). |
| **Experimental** | Phase 8 opponent/shadow strategy, rejoin estimates, weather reads — labelled shadow. |
| **Informational** | Push-to-talk answers, formation/final-lap lines, analytics APIs. |

Phase 5 is the only path that **authorises** a box call. Talkback and V2 orchestration **read** it; they do not override it. See `AGENTS.md` for freeze rules.

## Architecture (`v1.0.0-thesis`)

```mermaid
flowchart LR
  Game[F1 26 UDP :20777] --> Api[FastAPI main.py]
  Api --> State[TelemetryState]
  State --> Pg[(PostgreSQL optional)]
  Api --> LRE[live_race_engineer]
  LRE --> P5[Phase 5 pit decision]
  P5 --> Brief[race_brief.json]
  Brief --> Radio[radio_orchestrator]
  Driver[Driver PTT] --> Talk[voice_talkback]
  Talk --> Api
```

Deep dive (historical 2026-11 audit, may predate some v2 routes): [`docs/architecture/FULL ARCHITECTURE.md`](docs/architecture/FULL%20ARCHITECTURE.md). Diagram exports: [`docs/diagrams/`](docs/diagrams/README.md).

## Repository map

Tracked layout at `v1.0.0-thesis` (feature freeze: 1 Dec 2026). Full listing: [`docs/audit/REPOSITORY_TREES.md`](docs/audit/REPOSITORY_TREES.md).

```text
main.py                    FastAPI app, UDP listener thread, REST/WS
replay.py                  CLI shim → telemetry.replay
telemetry/                 Runtime: parser, strategy, pit window, radio, engineer v2, replay
tests/                     Unit + replay contract tests (2400+ in safe regression)
models/                    Phase metrics, JSONL eval packs, manifests (not live .pkl in git)
docs/                      REPLAY, live-test kits, diagrams, audit bundle (build 2.3)
docs/audit/                Comprehensive audit + Future Work + known issues
docs/archive/validation/   Archived PHASE_2_1–4 validation markdown (regen may write repo root)
archive/                   Scratch scripts, track-map .bak editor backups
scripts/                   Live test launchers, replay tiers, offline eval writers
database/                  Legacy MySQL schema reference
track-map-configs/         Live JSON map configs (API serves *.json only)
requirements.txt           Runtime dependencies (Python 3.11 in CI)
.env.example               Variable names only — copy to .env (gitignored)
```

### Where core logic lives

| Concern | Location |
| --- | --- |
| Pit call authority (Phase 5) | `telemetry/decision_engine.py`, `telemetry/pit_window.py`, `telemetry/strategy_sim.py`, `telemetry/live_race_engineer.py` |
| UDP → state | `telemetry/parser.py`, `telemetry/state.py`, `main.py` |
| Radio clip plan | `telemetry/radio_orchestrator.py`, `telemetry/radio_importance.py` |
| Push-to-talk / V2 | `telemetry/voice_talkback/`, `telemetry/engineer_v2/` |
| Replay regression | `telemetry/replay/`, `tests/test_replay_*.py`, `tests/replay/` |

### ML models and evaluation evidence

| Material | Location |
| --- | --- |
| Committed metrics / manifests | `models/phase4/` … `models/phase9/` (tracked; no `models/phase10/` in Git) |
| Large eval packs (2026-11-10) | `models/phase4/eval_*_2026-11-10/` |
| Trained binaries | **Gitignored** (`models/**/*.pkl`, `*.joblib`); regenerate via phase scripts or owner copies |
| Phase validation write-ups (archive) | `docs/archive/validation/PHASE_*.md` |
| Tyre-deg feasibility notebook | `docs/experiments/tyre-deg/tyre_deg_feasibility.ipynb` |

## Prerequisites

- Python **3.11** (matches GitHub Actions `replay.yml`)
- F1 26 with UDP telemetry to this machine, port **20777**
- Optional: PostgreSQL/Timescale (`F1_PG_ENABLED=1`)
- Voice: OpenAI + ElevenLabs API keys (see `.env.example`)
- Recorded `PIT_002` and clip library: clone [ElevenLabs-Radio](https://github.com/MathiasRujan-Projects/ElevenLabs-Radio) beside this repo when testing full radio assembly

## Installation

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
# Edit .env locally — never commit it.
```

## Configuration

`.env` is loaded from this directory (gitignored). Names are listed in `.env.example`. Common flags:

| Variable | Purpose |
| --- | --- |
| `F1_PG_ENABLED` | `1` enables PostgreSQL sink in the API process |
| `F1_RADIO_PLANNER` | CI uses `rules` (no paid GPT clip planner) |
| `OPENAI_API_KEY`, `ELEVENLABS_*` | Speech / dynamic TTS |

Full replay and DB isolation rules: `AGENTS.md`, `docs/REPLAY.md`.

## Launch (entry points)

| Process | Command |
| --- | --- |
| API + UDP | From **this repo root**: `.\start-dev.ps1` (uvicorn :8000) or `python -m uvicorn main:app --host 0.0.0.0 --port 8000` |
| Live race engineer | `.\start-live-race-engineer.ps1` or `python -m telemetry.live_race_engineer` |
| Voice talkback | `powershell -File .\scripts\start_voice_talkback.ps1` |
| Monorepo kit | If Backend lives under a parent `BachelorProject` folder, that parent may ship a combined `start-dev.ps1`; a **backend-only clone** uses the scripts in this directory |

Useful HTTP routes: `GET /telemetry`, `GET /api/udp/status`, `GET /api/race-engineer/brief`, `POST /api/race-engineer/ask`.

## Testing and replay

```powershell
$env:F1_RADIO_PLANNER = "rules"
$env:F1_PG_ENABLED = "0"
python models/phase8/opponent_foundation_v1/run_safe_regression.py
```

Slow full-race replay (CI `slow-replay-s2`):

```powershell
$env:F1_REPLAY_SLOW = "1"
python -m unittest tests.test_replay_harness.SlowHarnessTests.test_s2_full_race_passes -v
```

Procedure and tiers: `docs/REPLAY.md`.

### Validation status (`v1.0.0-thesis`)

- **Automated CI:** `safe-regression` and `slow-replay-s2` passed on `v1.0.0-thesis` (`4478b69`).
- **Prior live sessions:** Live telemetry and radio runs were recorded prior to the 1 Dec 2026 feature freeze.
- **Post-cleanup integrated live smoke test:** **Deferred** — not run after the final cleanup and not claimed as passed.

## Further documentation

| Document | Content |
| --- | --- |
| [`docs/audit/AUDIT_REPORT.md`](docs/audit/AUDIT_REPORT.md) | Build 2.3 cleanup audit index |
| [`docs/audit/FUTURE_WORK.md`](docs/audit/FUTURE_WORK.md) | Ideas **not** in freeze |
| [`docs/audit/KNOWN_ISSUES.md`](docs/audit/KNOWN_ISSUES.md) | Limitations and CI notes |
| [`docs/LOCAL_WORKSPACE.md`](docs/LOCAL_WORKSPACE.md) | Empty `scratch/` folders, caches, editor excludes |
| [`AGENTS.md`](AGENTS.md) | Contributor constraints (Phase 5 authority, replay contract) |

## Implemented vs limitations vs Future Work

**Implemented (submission scope):** UDP ingest, optional DB, Phase 5 pit loop, radio delivery, replay regression suite, engineer v2 talkback (see `docs/project-management/PROJECT_STATUS.md`).

**Known limitations (sample):** Shadow strategy is not a pit call; MFD tyre confirm not in UDP; Ridge live metrics weaker than naive baselines; full Timescale DDL not in repo — see [`docs/audit/KNOWN_ISSUES.md`](docs/audit/KNOWN_ISSUES.md) and README limitations in prior builds.

**Future Work:** [`docs/audit/FUTURE_WORK.md`](docs/audit/FUTURE_WORK.md) — not implemented during feature freeze.

## Bachelor project context

Single-driver race engineer prototype for the VIA University College bachelor project submission (18 Dec 2026). Feature freeze took effect on **1 Dec 2026**; the frozen academic release is [**`v1.0.0-thesis`**](https://github.com/MathiasRujan-Projects/BachelorProject_BE/releases/tag/v1.0.0-thesis) (`4478b69`, incorporating [PR #111](https://github.com/MathiasRujan-Projects/BachelorProject_BE/pull/111)).