# Comments and documentation improvements

## Code / script labels (this PR)

- `main.py`: FastAPI title `F1 2025 Telemetry Bridge` → `F1 26 Telemetry Bridge` (OpenAPI metadata only)
- `start-live-race-engineer.ps1`: header comment clarifies HTTP poll, not Postgres

## Archive READMEs added

- `archive/scratch/README.md`
- `docs/archive/validation/README.md`
- `docs/experiments/tyre-deg/README.md`

## Stale prose (report only)

- `telemetry/ml_models.py` header still mentions “F1 2025 rounds 1–7” — update in a docs-only follow-up if report needs alignment
- `docs/architecture/FULL ARCHITECTURE.md` §1 may predate v2 routes and MySQL-only schema notes — cross-check `README.md` for submission

## Intentionally not mass-edited

Hundreds of phase- and build-specific test modules contain historical names (`build21`, `bahrain_abc`); renaming would harm traceability to PRs and is out of freeze scope.