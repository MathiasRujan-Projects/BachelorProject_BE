# Preflight for Live Test Build 1. Prints missing env variable NAMES only (never values).
#
# Usage:
#   .\scripts\check_live_test_env.ps1 -EnvFile C:\path\to\main\Backend\.env

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string] $EnvFile
)

$ErrorActionPreference = "Stop"
$Backend = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$env:F1_BACKEND_DIR = $Backend

function Get-EnvNamesAndPresence {
    param([string] $Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        throw "Env file not found: $Path"
    }
    $present = @{}
    Get-Content -LiteralPath $Path | ForEach-Object {
        $line = $_.Trim().TrimStart([char]0xFEFF)
        if ($line.Length -eq 0 -or $line.StartsWith("#")) {
            return
        }
        $eq = $line.IndexOf("=")
        if ($eq -lt 1) {
            return
        }
        $name = $line.Substring(0, $eq).Trim()
        $value = $line.Substring($eq + 1).Trim()
        if ($value.Length -ge 2 -and $value.StartsWith('"') -and $value.EndsWith('"')) {
            $value = $value.Substring(1, $value.Length - 2)
        }
        if ($value.Length -ge 2 -and $value.StartsWith("'") -and $value.EndsWith("'")) {
            $value = $value.Substring(1, $value.Length - 2)
        }
        if ($name.Length -gt 0 -and $value.Trim().Length -gt 0) {
            $present[$name] = $true
        }
    }
    return $present
}

$VenvPython = Join-Path $Backend ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $VenvPython) {
    $Python = $VenvPython
} else {
    $Python = "python"
}

$exitCode = 0
Write-Host "=== Live Test Build 1 preflight ===" -ForegroundColor Green
Write-Host "Backend: $Backend"

Write-Host "`n[Python]"
try {
    $verText = & $Python -c "import sys; print('{}.{}.{}'.format(sys.version_info.major, sys.version_info.minor, sys.version_info.micro))" 2>&1
    Write-Host "  version: $verText"
    & $Python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "  FAIL: Python 3.11+ required (see README.md)." -ForegroundColor Red
        $exitCode = 1
    } else {
        Write-Host "  PASS: Python 3.11+" -ForegroundColor Green
    }
} catch {
    Write-Host "  FAIL: could not run Python ($Python)." -ForegroundColor Red
    $exitCode = 1
}

Write-Host "`n[requirements]"
try {
    & $Python -c @"
import importlib
mods = ['fastapi', 'uvicorn', 'dotenv', 'numpy', 'sklearn']
missing = []
for name in mods:
    try:
        importlib.import_module(name)
    except Exception:
        missing.append(name)
if missing:
    print('missing: ' + ', '.join(missing))
    raise SystemExit(1)
print('ok')
"@ 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Host "  FAIL: requirements import check." -ForegroundColor Red
        $exitCode = 1
    } else {
        Write-Host "  PASS: core imports" -ForegroundColor Green
    }
} catch {
    Write-Host "  FAIL: pip/requirements check." -ForegroundColor Red
    $exitCode = 1
}

Write-Host "`n[.env names]"
$present = Get-EnvNamesAndPresence -Path $EnvFile
$required = @("ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID", "ELEVENLABS_MODEL_ID")
$openaiOk = ($present.ContainsKey("OPENAI_API_KEY")) -or ($present.ContainsKey("OPEN_AI_API_KEY"))
if (-not $openaiOk) {
    Write-Host "  MISSING: OPENAI_API_KEY (or OPEN_AI_API_KEY)" -ForegroundColor Red
    $exitCode = 1
} else {
    Write-Host "  PRESENT: OPENAI_API_KEY or OPEN_AI_API_KEY" -ForegroundColor Green
}
foreach ($name in $required) {
    if ($present.ContainsKey($name)) {
        Write-Host "  PRESENT: $name" -ForegroundColor Green
    } else {
        Write-Host "  MISSING: $name" -ForegroundColor Red
        $exitCode = 1
    }
}

$RadioLibrary = Join-Path (Split-Path $Backend -Parent) "ElevenLabs-Radio"
Write-Host "`n[ElevenLabs-Radio]"
if ((Test-Path -LiteralPath $RadioLibrary) -and (Test-Path -LiteralPath (Join-Path $RadioLibrary "radio_assembly"))) {
    Write-Host "  PRESENT: $RadioLibrary" -ForegroundColor Green
} else {
    Write-Host "  MISSING: clone https://github.com/Tiaszz-03/ElevenLabs-Radio next to Backend ($RadioLibrary)" -ForegroundColor Red
    $exitCode = 1
}

Write-Host "`n[holding-ack clips]"
$ackCheck = & $Python -c @"
from telemetry.phase9_radio import HOLDING_ACK_IDS, load_available, radio_root
have = load_available(radio_root())
for clip_id in HOLDING_ACK_IDS:
    print(clip_id + ':' + ('present' if clip_id in have else 'missing'))
"@ 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Host "  FAIL: could not inspect Phase 9 library." -ForegroundColor Red
    $exitCode = 1
} else {
    foreach ($line in ($ackCheck -split '\r?\n')) {
        if (-not $line) { continue }
      if ($line -match "^([^:]+):present$") {
          Write-Host "  PRESENT: $($Matches[1])" -ForegroundColor Green
      } elseif ($line -match "^([^:]+):missing$") {
          Write-Host "  MISSING: $($Matches[1]) (run python -m telemetry.phase9_radio_build)" -ForegroundColor Red
          $exitCode = 1
        }
    }
}

Write-Host "`n[UDP port 20777]"
$udpBusy = $false
try {
    $listeners = Get-NetUDPEndpoint -LocalPort 20777 -ErrorAction SilentlyContinue
    if ($listeners) {
        $udpBusy = $true
    }
} catch {
    # Get-NetUDPEndpoint may be unavailable; fall back to netstat.
}
if (-not $udpBusy) {
    $netstat = netstat -an 2>$null | Out-String
    if ($netstat -match "20777") {
        $udpBusy = $true
    }
}
if ($udpBusy) {
    Write-Host "  WARN: something may already be bound to UDP 20777 (stop other backend instances or the game duplicate)." -ForegroundColor Yellow
} else {
    Write-Host "  PASS: no listener seen on UDP 20777" -ForegroundColor Green
}

Write-Host "`n[backend model artefacts]"
& $Python (Join-Path $Backend "scripts\check_backend_layout.py")
if ($LASTEXITCODE -ne 0) {
    $exitCode = 1
}

if ($exitCode -eq 0) {
    Write-Host "`nPreflight passed." -ForegroundColor Green
} else {
    Write-Host "`nPreflight failed. Fix the items above before the live test." -ForegroundColor Red
}
exit $exitCode