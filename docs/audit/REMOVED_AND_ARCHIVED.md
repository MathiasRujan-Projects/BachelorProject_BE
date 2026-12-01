# Removed and archived files

## Removed from live `track-map-configs/` (content preserved under `archive/`)

| Path | Reason | Archive |
| --- | --- | --- |
| `track-map-configs/*.json.bak` (7 files) | Editor backups; API lists `track-map-configs/*.json` only (`main.py`) | `archive/track-map-configs/*.json.bak` (byte-identical to build-2.3) |

**`.bak` inventory (baseline `1d0676f`):**

| File | Relationship to live config |
| --- | --- |
| `las_vegas.json.bak`, `madrid.json.bak`, `monaco.json.bak`, `silverstone.json.bak` | Identical to matching `track-map-configs/<name>.json` |
| `melbourne.json.bak` | **Differs** from `melbourne.json` |
| `melbourne.main.json.bak`, `shanghai.main.json.bak` | **Unique** — no non-`.bak` twin in `track-map-configs/` |

## Archived (git mv, content preserved)

| From | To |
| --- | --- |
| `scratch/*.py` | `archive/scratch/` |
| `PHASE_*_VALIDATION.md` (read-only snapshots) | `docs/archive/validation/` |
| `FULL ARCHITECTURE.md` | `docs/architecture/` |
| `Data Output from F1 25 2026 Season Pack (1).pdf` | `docs/references/` |
| `ml/tyre_deg_feasibility.ipynb`, `ml/requirements.txt` | `docs/experiments/tyre-deg/` |

CLI tools may still write fresh `PHASE_*_VALIDATION.md` at the **repo root** when run; see `docs/archive/validation/README.md`.

## Not removed (explicitly retained)

- All `models/phase*` metrics, JSONL eval packs, and manifests
- `validate_e2e.py` (documented as owner-only; see FUTURE_WORK)
- Duplicate PowerShell live-test launchers (document-only proposal)