# Comments and documentation improvements

## Code / script labels (this PR)

- `start-live-race-engineer.ps1`: header comment clarifies HTTP poll, not Postgres
- FastAPI `info.title` left at **`F1 2025 Telemetry Bridge`** (freeze contract); F1 26 rename → FW-11

## Archive READMEs added

- `archive/scratch/README.md`
- `docs/archive/validation/README.md`
- `docs/experiments/tyre-deg/README.md`

## Stale prose (report only)

- `telemetry/ml_models.py` header still mentions “F1 2025 rounds 1–7” — update in a docs-only follow-up if report needs alignment
- `docs/architecture/FULL ARCHITECTURE.md` §1 may predate v2 routes and MySQL-only schema notes — cross-check `README.md` for submission

## Final pass (presentation)

- `telemetry/live_race_engineer.py` module docstring: corrected “polls Postgres” → HTTP `/telemetry` (executable AST unchanged vs prior head).
- Examiner README, `docs/LOCAL_WORKSPACE.md`, `.env.example` (names only). Markdown link / AST checks recorded in `VALIDATION_RESULTS.md` (no helper scripts in repo).

## Intentionally not mass-edited

Hundreds of phase- and build-specific test modules contain historical names (`build21`, `bahrain_abc`); renaming would harm traceability to PRs and is out of freeze scope.