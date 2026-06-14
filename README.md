# F1 2025 Telemetry Backend

FastAPI service that receives F1 2025 UDP telemetry, streams it live over WebSocket, and exposes session analytics APIs backed by MySQL.

## Structure

```text
Backend/
├── main.py
├── requirements.txt
├── database/
├── track-models/
├── track-images/
└── telemetry/
```

## Run (PowerShell / Windows)

```powershell
cd Backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

Or double-click / run `.\start-dev.ps1` from this folder.

If activation is blocked by execution policy:

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
```

## Run (Git Bash / Linux / macOS)

```bash
cd Backend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

## Endpoints

- [http://localhost:8000/telemetry](http://localhost:8000/telemetry)
- `ws://localhost:8000/ws`
- Session analytics under `/sessions`, `/session/{id}/...`

Copy your MySQL settings into `.env` (gitignored).
