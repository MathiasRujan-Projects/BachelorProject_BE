# Removed and archived files

## Removed from Git (not recoverable behaviour)

| Path | Reason | Evidence |
| --- | --- | --- |
| `track-map-configs/*.json.bak` (7 files) | Editor backups; runtime loads `*.json` only | No code references `.bak`; `tools/generate_track_paths.py` creates local backups on `--force` only |

## Archived (git mv, content preserved)

| From | To |
| --- | --- |
| `scratch/*.py` | `archive/scratch/` |
| `PHASE_*_VALIDATION.md` | `docs/archive/validation/` |
| `FULL ARCHITECTURE.md` | `docs/architecture/` |
| `Data Output from F1 25 2026 Season Pack (1).pdf` | `docs/references/` |
| `ml/tyre_deg_feasibility.ipynb`, `ml/requirements.txt` | `docs/experiments/tyre-deg/` |

## Not removed (explicitly retained)

- All `models/phase*` metrics, JSONL eval packs, and manifests
- `validate_e2e.py` (documented as owner-only; see FUTURE_WORK)
- Duplicate PowerShell live-test launchers (document-only proposal)