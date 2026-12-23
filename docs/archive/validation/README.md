# Phase validation reports (historical)

Phase 2.1–4 validation markdown from the 2026-11-10 audit. Canonical operational docs live under `docs/` and `AGENTS.md`.

**Regeneration paths (unchanged at freeze):** `python -m telemetry.feature_validator --all-races` still writes **`PHASE_2_1_VALIDATION.md` at the repo root** by default. `telemetry/race_state.py` and `telemetry/decision_replay.py` can still emit **`PHASE_3_VALIDATION.md` / `PHASE_4_VALIDATION.md` at the repo root** when their report CLIs run. Copies here are archival snapshots from the feature freeze; re-running those tools does not automatically update this folder.