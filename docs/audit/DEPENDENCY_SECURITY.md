# Dependency and security audit

## Root `requirements.txt` (unchanged)

| Package | Runtime use |
| --- | --- |
| fastapi, uvicorn | API |
| psycopg*, pymysql, cryptography | Optional DB sinks |
| numpy, scikit-learn | Models (load/inference; no retrain in CI) |
| pillow | `tools/generate_track_paths.py` only |
| imageio-ffmpeg | Optional voice/phase9 asset build |
| certifi | TLS for cloud APIs |
| python-dotenv | Local config load (`.env` gitignored) |

## Findings

| Severity | Finding | Action |
| --- | --- | --- |
| INFO | No `.env.example` in repo | Document required vars in `README.md` only; do not commit secrets |
| LOW | `joblib` used but not pinned | Transitive via sklearn today; **proposal:** explicit pin in future requirements pass |
| LOW | `requests`, `faster_whisper` optional, not in root reqs | OK for optional STT paths |
| MEDIUM | `validate_e2e.py` can mutate DB | Never run in CI; owner-only (see KNOWN_ISSUES) |

No secret values were read from disk. No dependency version bumps in this freeze pass.