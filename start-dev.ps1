# Start the FastAPI backend (uvicorn :8000).
# Usage: .\start-dev.ps1

$ErrorActionPreference = "Stop"
$Backend = $PSScriptRoot
$VenvPython = Join-Path $Backend ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Host "Virtualenv not found. Creating and installing dependencies..." -ForegroundColor Yellow
    Push-Location $Backend
    try {
        python -m venv .venv
        & .\.venv\Scripts\python.exe -m pip install -U pip
        & .\.venv\Scripts\pip.exe install -r requirements.txt
    }
    finally {
        Pop-Location
    }
    if (-not (Test-Path $VenvPython)) {
        Write-Error "Could not create .venv in Backend. Check that python is on PATH."
        exit 1
    }
}

Write-Host "=== BACKEND uvicorn :8000 ===" -ForegroundColor Cyan
Set-Location -LiteralPath $Backend
& $VenvPython -m uvicorn main:app --reload --host 0.0.0.0 --port 8000
