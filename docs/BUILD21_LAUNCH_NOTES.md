# Build 2.1 launch notes (Backend)

**Tag:** not created yet — branch head `feature/v2-orchestrator` after PRs **#76–#81**. Annotate `build-2.1` only after Mathias signs off this pack (do not move `build-1` / `build-2`).

## What is new vs Build 2

Build 2.1 is the same live stack as Build 2 (V2 tool orchestrator, P6 `sim_alternative_loss` on air, trace + voice latency JSONL) with four delivery blocks merged on `feature/v2-orchestrator`:

| Block | Theme |
|-------|--------|
| **1 — Stability** | Talkback service crash fixes, live launcher, speech/TTS (`eleven_v4` without invalid streaming-latency query params), mic cue playback, holding line |
| **2 — Phase 5** | Wear cliff cap (default 62%), `plan_for_pit` / damage authority, unannounced-stop replan; honest backtest — see [PHASE5_FIXES_BUILD21.md](PHASE5_FIXES_BUILD21.md) |
| **3 — Race tools** | Opponent field / standings, named-gap `get_gap`, `evaluate_rejoin`, driver lookup, fast rules path for catalogue questions |
| **4 — Conversation** | Driver pit intent + tyre what-if, English answers by default (`F1_ANSWER_ITALIAN=0`), latency trace/gate, natural gap phrasing, compound refusal grammar |

**English default:** Engineer answers and validated P6 lines are English unless `F1_ANSWER_ITALIAN=1`. Whisper/`TALKBACK_LANGUAGE` is STT-only.

**BOX radio contract unchanged:** Phase 5 remains sole authority for BOX/STAY OUT; LLM/tool path never issues pit calls; critical/safety pre-empts talkback.

## Phase 5 backtest (Build 2.1)

From `docs/PHASE5_FIXES_BUILD21.json` (Monza 27-lap synthetic, baseline `7317099`):

| Metric | Before | After |
|--------|--------|-------|
| `not_available_laps` | 2 | **1** |
| `plan_legality_rate_available` | 1.0 | 1.0 |
| `raw_best_plan_legality_rate_available` | 1.0 | 1.0 |
| `wear_cliff_margin_rate_available` | — | **1.0** |
| `illegal_when_available` | [] | [] |
| `call_flips` | 0 | 0 |
| `unannounced_stops` | 1 | 2 (fixture scenario) |

Lap 15→16 worst-corner wear: predicted 20.2%, actual 48.0% (error −27.8%) — documented; no in-sample 0% claim. Replay **s3** (Catalunya synthetic, laps 1–30): Phase 5 **BOX on laps 21–27**; **box** radio on laps **21, 23, 25, 26, 27** (`radio_code: box` in `tests/replay/baselines/s3_pit_stop.json`; laps 22/24 are BOX with other radio codes).

## Merged pull requests (#76–#81)

| PR | Title | Merge SHA |
|----|--------|-----------|
| [#76](https://github.com/Tiaszz-03/BachelorProject_BE/pull/76) | Phase 5 Build 2.1 — strategy fixes, plan_for_pit, unannounced-stop replan | `3b6be98` |
| [#77](https://github.com/Tiaszz-03/BachelorProject_BE/pull/77) | Build 2.1 Block 1: talkback crash fixes, live launcher, speech/TTS | `57f66ec` |
| [#78](https://github.com/Tiaszz-03/BachelorProject_BE/pull/78) | Block 3: race-field tools and Monza talkback fixes | `1210459` |
| [#79](https://github.com/Tiaszz-03/BachelorProject_BE/pull/79) | s2 full-race replay: Phase 5 BOX baseline and box-radio dedup | `16656b0` |
| [#80](https://github.com/Tiaszz-03/BachelorProject_BE/pull/80) | Build 2.1 Block 4: conversation fast path, driver intent, latency | `c3fd5e8` |
| [#81](https://github.com/Tiaszz-03/BachelorProject_BE/pull/81) | Post-merge nits: P6 English, gap phrasing, refusal punctuation | `36d25b7` |

Frontend: still **FE build-1** tag `7d9bfc69` — no FE repo change for Build 2.1.

## Carry-over verification (Mathias local Build 2 test)

| # | Item | Status | Location |
|---|------|--------|----------|
| 1 | TTS: skip `optimize_streaming_latency` for `eleven_v3` / `eleven_v4` (HTTP 400 otherwise) | **present** | `telemetry/voice_talkback/synth.py` (~125–130); `tests/test_build21_block1.py` `test_eleven_v4_omits_streaming_latency` |
| 2 | Cue fix (play cue without v2 disable) | **present** | `telemetry/voice_talkback/service.py` `_play_cue`; `tests/test_build21_block1.py` `TestV2MicCues` |
| 3 | Launcher `F1_PG_ENABLED=1` default for local DB live runs | **present** | `scripts/launch_build21.ps1` / `start_live_test_build2.ps1` — sets `F1_BACKEND_DIR` again after both `Import-DotEnvFile` calls; see `launch_build21.ps1` `F1_PG_ENABLED` block (~109–113) |
| 4 | Accented “Pérez” matches unaccented stored name | **present** | `telemetry/engineer_v2/tools_race.py` `_fold`; `tests/test_block4_conversation.py` `test_accent_fold_perez` |

## Automated test results (release prep PR head)

Record exact counts in the PR body after CI. Commands (safe settings: `F1_RADIO_PLANNER=rules`, `F1_PG_ENABLED=0`):

```bash
python models/phase8/opponent_foundation_v1/run_safe_regression.py
python scripts/eval_driver_questions.py
F1_RADIO_PLANNER=rules F1_PG_ENABLED=0 F1_REPLAY_SLOW=1 \
  python -m unittest tests.test_replay_harness.SlowHarnessTests.test_s2_full_race_passes -v
```

**Safe regression:** expect **~2000+ ran**, **0 failed**, **0 errors**, **42 skipped** (see below).

**Driver catalogue eval:** **49/49** on synthetic Monza session (`scripts/eval_driver_questions.py`).

**Slow s2:** full-race replay harness with Phase 5 BOX baseline (PR #79).

### Safe regression skips vs excluded tests

- **6 tests excluded by name** in `run_safe_regression.py` (`EXCLUDE_NAMES`) — DB-mutating or corpus prepare tests never collected (not counted in the 42).
- **42 skipped** in the full suite — optional replay tiers (`F1_REPLAY_SLOW`), radio-grow experiments, missing `ElevenLabs-Radio` assembly in CI, etc. **0 failed / 0 errors** is the release gate.

### Isolated clone paths (`F1_BACKEND_DIR`)

Launchers set **`F1_BACKEND_DIR`** to the checkout root so `find_backend_dir()` never walks up to a sibling `Backend` that has `.env`. Live JSON (`race_brief.json`, `live_progress.json`, `live_messages.json`), logs, traces, and Phase 5/6 model reads all stay under the clone. Keys still load by path from `Backend\.env` and `..\ElevenLabs-Radio\.env` (`-ElevenLabsEnvFile`); values are never printed.

| Path | Git |
|------|-----|
| `models/phase4/race_brief.json`, `live_progress.json`, `live_messages.json` | **gitignored** (runtime) |
| `logs/voice_talkback/`, `logs/engineer_v2/`, `logs/live_validation/` | **gitignored** |
| `models/phase5/config.json`, `damage_cost.json`, `models/phase6/pit_window/active.json`, Phase 9 pack metadata | **tracked** (must exist in clone) |
| `models/phase5/strategy_prior.joblib` | **gitignored** (optional offline copy / training) |
| `models/phase5/live/strategy_prior_live.joblib`, `live_prior_manifest.json` | **gitignored** (live DB refit only; never overwrites `train_manifest.json`) |

## Known limitations

| Item | Notes |
|------|--------|
| LLM-path latency | Cloud agents measure rules/fast path; full OpenAI round-trip p50/p95 on Mathias PC only (`voice_latency.jsonl`) |
| `F1_TALKBACK_TTS_FIRST_SENTENCE` | Experimental; not live-validated |
| Safety-car pit entry UX | Deferred (SC pit entry radio timing) |
| `forecast_tyre_cliff` P6 on air | Still shadow until E0 pass |
| P6 LLM phrasing | Off in launcher (`F1_ENGINEER_V2_P6_LLM=0`) |

## Setup on isolated PC (do not touch build-1 / build-2 trees)

1. `git clone https://github.com/Tiaszz-03/BachelorProject_BE.git Backend-build21`
2. `cd Backend-build21` → `git checkout feature/v2-orchestrator` (or `build-2.1` after tag).
3. `python -m venv .venv` → `.\.venv\Scripts\Activate.ps1` → `pip install -r requirements.txt`
4. **Frontend:** reuse existing `BachelorProject_FE_build1` at tag `build-1` (`7d9bfc69`) — sibling folder, unchanged.
5. **ElevenLabs-Radio:** sibling `..\ElevenLabs-Radio` next to `Backend-build21` (same parent as other clones). Do not print API keys.
6. **Secrets:** load by path only — never copy `.env` into the repo, never log values:
   - `-EnvFile` → existing `Backend\.env` (OpenAI + core keys)
   - **`-ElevenLabsEnvFile`** on `scripts/launch_build21.ps1` (default `..\ElevenLabs-Radio\.env` next to the clone parent) — radio keys by path; names only in logs. Re-assigns **`F1_BACKEND_DIR`** to the clone after both env imports (same in `start_live_test_build2.ps1` on this branch).
7. **Optional (before first live lap):** read-only copy `models\phase5\strategy_prior.joblib` from the original **Backend** into the clone if you want driver what-if aligned before live DB refit; never copy from clone back to Backend. **Live publish** runs only when `load_strategy_excluding` returns a historical prior (non-empty DB fit); it writes **`models/phase5/live/strategy_prior_live.joblib`** and **`live_prior_manifest.json`** (session + track); offline `train_manifest.json` / `strategy_prior.joblib` are never modified.
8. Docker Desktop + container **`simracing-db`** when recording laps (`F1_PG_ENABLED=1`; launcher default).
9. Preflight: `.\scripts\check_live_test_env_build2.ps1 -EnvFile <Backend\.env>` — fails on missing tracked artefacts; **WARNING only** if `strategy_prior.joblib` is absent.
10. Holding acks if missing: `python -m telemetry.phase9_radio_build`
11. Launch Build 2.1:
    ```powershell
    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\launch_build21.ps1 `
      -EnvFile C:\path\to\main\Backend\.env `
      -FrontendDir C:\path\to\BachelorProject_FE_build1
    ```
    (`-NoRecording` sets `F1_PG_ENABLED=0`.)

**Untouched:** original `Backend`, `Backend-build1`, `Backend-build2`, `Frontend-build1`.

In-game: F1 25 UDP broadcast `127.0.0.1:20777`. Browser: `http://localhost:5173/simulated_final/` — unlock audio once; PTT Right Ctrl / wheel on Profile.

## First-drive checklist (Build 2.1)

1. Health: `http://127.0.0.1:8000/api/race-engineer/health` — `engineer_v2_live` true; no secrets in JSON.
2. V1 lap radio still fires on lap completion.
3. **Catalogue sweep:** gap ahead/behind, gap to leader, gap with **Stroll** / **Pérez**, position, strategy, pit window, rejoin what-if, driver lookup, wear/life, radio check.
4. **Driver intent:** “I want softs lap 24” → refusal grammar (**Softs don't work here** when illegal) + legal alternative.
5. Multipart: gap ahead **and** car-ahead compound in one question.
6. BOX question → Phase 5 line only; no LLM pit call.
7. P6: one grounded `sim_alternative_loss` line when margin warrants; cliff remains in `p6_shadow.jsonl`.
8. Critical during talkback → critical wins.
9. After session:
   ```text
   python scripts/voice_latency_summary.py
   python scripts/trace_latency_summary.py
   ```
   Record **p50/p95** `speech_end_to_audio_ms` for exam evidence.
10. Rollback drill: stop Build 2.1 processes; relaunch **Build 1** or **Build 2** launcher from their clones if needed.

## Rollback

| Target | Action |
|--------|--------|
| **Build 2** | `cd Backend-build2` → `git checkout build-2` (or known merge SHA) → `start_live_test_build2.ps1` |
| **Build 1** | `Backend-build1` + Build 1 launcher (unchanged tag `build-1`) |
| **Frontend** | Stay on FE `build-1` — compatible with all backend tags above |

Stop children with Ctrl+C in the launcher window; `taskkill` only if hung.

## Launcher flags (Build 2.1)

Same as [BUILD2_LAUNCH_PACK.md](BUILD2_LAUNCH_PACK.md) flag table, including **`F1_ANSWER_ITALIAN=0`** default and **`F1_PG_ENABLED=1`** when Docker DB is up. Build 2.1 entry script: `scripts/launch_build21.ps1`.