# Start the Live Race Engineer (python -m telemetry.live_race_engineer; polls HTTP /telemetry).
# Uses the same Backend virtualenv as .\start-dev.ps1.
# Usage: .\start-live-race-engineer.ps1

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

# Keep the existing Backend venv in sync with requirements.txt (e.g. numpy/sklearn for PHASE 4).
# Do not use 2>$null + LASTEXITCODE: PowerShell often leaves LASTEXITCODE at 0 when stderr is discarded,
# so a missing numpy is skipped and python -m telemetry.live_race_engineer crashes instead.
$probeOk = $false
try {
    $oldEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $probeOut = & $VenvPython -c "import numpy, sklearn; print('ok')" 2>&1 | Out-String
    $probeOk = ($LASTEXITCODE -eq 0) -and ($probeOut -match 'ok')
} finally {
    $ErrorActionPreference = $oldEap
}
if (-not $probeOk) {
    Write-Host "Installing Backend requirements into .venv (needed by Live Race Engineer)..." -ForegroundColor Yellow
    & $VenvPython -m pip install -r (Join-Path $Backend "requirements.txt")
    if ($LASTEXITCODE -ne 0) {
        Write-Error "pip install -r requirements.txt failed in Backend .venv"
        exit 1
    }
}

try {
    $Host.UI.RawUI.WindowTitle = "Live Race Engineer"
} catch {
    # Window title is best-effort (not available in every host).
}

Write-Host "=== LIVE RACE ENGINEER ===" -ForegroundColor Yellow
Write-Host "Working directory: $Backend"
Write-Host "Python: $VenvPython"
Write-Host "Command: python -m telemetry.live_race_engineer"
Set-Location -LiteralPath $Backend
& $VenvPython -m telemetry.live_race_engineer
