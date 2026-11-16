# Live Test Build 2 — V2 tool orchestrator on feature/v2-orchestrator.
# Loads secrets from an existing .env file; never prints or logs values.
#
# Usage:
#   .\scripts\start_live_test_build2.ps1 -EnvFile C:\path\to\main\Backend\.env
#   .\scripts\start_live_test_build2.ps1 -EnvFile C:\path\to\main\Backend\.env -FrontendDir C:\path\to\BachelorProject_FE_build1
#   .\scripts\start_live_test_build2.ps1 -EnvFile ... -NoRecording

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string] $EnvFile,

    [Parameter(Mandatory = $false)]
    [string] $FrontendDir,

    [Parameter(Mandatory = $false)]
    [string] $ElevenLabsEnvFile,

    [switch] $NoRecording
)

$ErrorActionPreference = "Stop"
$Backend = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location -LiteralPath $Backend
$env:F1_BACKEND_DIR = $Backend
if (-not $ElevenLabsEnvFile -or $ElevenLabsEnvFile.Trim().Length -eq 0) {
    $ElevenLabsEnvFile = Join-Path (Split-Path $Backend -Parent) "ElevenLabs-Radio\.env"
}

function Import-DotEnvFile {
    param([string] $Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        throw "Env file not found: $Path"
    }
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
        if ($name.Length -gt 0) {
            [Environment]::SetEnvironmentVariable($name, $value, "Process")
        }
    }
}

function Test-EnvValuePresent {
    param([string] $Name)
    $raw = [Environment]::GetEnvironmentVariable($Name, "Process")
    return ($null -ne $raw) -and ($raw.Trim().Length -gt 0)
}

function Get-MissingRequiredEnv {
    $missing = New-Object System.Collections.Generic.List[string]
    if (-not ((Test-EnvValuePresent "OPENAI_API_KEY") -or (Test-EnvValuePresent "OPEN_AI_API_KEY"))) {
        $missing.Add("OPENAI_API_KEY")
    }
    foreach ($name in @("ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID")) {
        if (-not (Test-EnvValuePresent $name)) {
            $missing.Add($name)
        }
    }
    return $missing
}

$VenvPython = Join-Path $Backend ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $VenvPython) {
    $Python = $VenvPython
} else {
    $Python = "python"
}

Import-DotEnvFile -Path $EnvFile
if (Test-Path -LiteralPath $ElevenLabsEnvFile) {
    Write-Host "Loading env names from (path only): $ElevenLabsEnvFile"
    Import-DotEnvFile -Path $ElevenLabsEnvFile
} else {
    Write-Host "ElevenLabs env file not found (path only): $ElevenLabsEnvFile (keys may come from -EnvFile)" -ForegroundColor Yellow
}
$env:F1_BACKEND_DIR = $Backend
$missing = Get-MissingRequiredEnv
if ($missing.Count -gt 0) {
    Write-Host "Missing required environment variables (names only):"
    foreach ($name in $missing) {
        Write-Host "  $name"
    }
    exit 1
}

Write-Host "`n[Backend layout] F1_BACKEND_DIR=$Backend"
& $Python (Join-Path $Backend "scripts\check_backend_layout.py")
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

# Safe live-test defaults (Build 2)
$env:F1_RADIO_PLANNER = "rules"
if ($NoRecording) {
    $env:F1_PG_ENABLED = "0"
} elseif (-not (Test-EnvValuePresent "F1_PG_ENABLED")) {
    $env:F1_PG_ENABLED = "1"
}
$env:F1_ENGINEER_V2_LIVE = "1"
$env:F1_ENGINEER_V2_LLM = "openai"
$env:F1_ENGINEER_V2_TOOLS = "1"
$env:F1_ENGINEER_V2_TRACE = "1"
$env:F1_TALKBACK_ACK_S = "1.5"
# English answers by default (exam). TALKBACK_LANGUAGE in .env is STT-only; do not use it for engineer language.
if (-not (Test-EnvValuePresent "F1_ANSWER_ITALIAN")) {
    $env:F1_ANSWER_ITALIAN = "0"
}
$env:F1_LIVE_DIAG = "1"
$env:F1_ENGINEER_V2_P6_LIVE = "1"
$env:F1_ENGINEER_V2_P6_ON_AIR = "sim_alternative_loss"
$env:F1_ENGINEER_V2_P6_SHADOW = "0"
$env:F1_ENGINEER_V2_P6_LLM = "0"
$env:F1_ENGINEER_V2_P6_SIM_MIN_MAG_S = "1.5"
$env:F1_P6_LIVE_EVAL = "0"
$env:F1_TALKBACK_TTS_FIRST_SENTENCE = "0"
$env:F1_HTTP_REUSE = "0"
if ($env:F1_RADIO_GROW) {
    Remove-Item Env:F1_RADIO_GROW -ErrorAction SilentlyContinue
}

$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$logRoot = Join-Path $Backend "logs\live_test_$stamp"
New-Item -ItemType Directory -Path $logRoot -Force | Out-Null

$global:LiveTestChildren = New-Object System.Collections.ArrayList
$global:TalkbackRestartCount = 0
$MaxTalkbackRestarts = 5

function Start-LoggedChild {
    param(
        [string] $Name,
        [string] $FilePath,
        [string] $ArgumentList,
        [string] $WorkingDirectory
    )
    $logPath = Join-Path $logRoot "$Name.log"
    Write-Host "Starting $Name (log: $logPath)" -ForegroundColor Cyan

    $proc = Start-Process -FilePath "cmd.exe" -ArgumentList "/d /s /c `"`"$FilePath`" $ArgumentList >> `"$logPath`" 2>&1`"" -WorkingDirectory $WorkingDirectory -PassThru -WindowStyle Normal

    [void]$global:LiveTestChildren.Add(@{
        Name    = $Name
        Process = $proc
    })
    return $proc
}

function Start-TalkbackChild {
    return Start-LoggedChild -Name "talkback" -FilePath $Python `
        -ArgumentList "-m telemetry.voice_talkback" `
        -WorkingDirectory $Backend
}

function Stop-LiveTestChildren {
    foreach ($entry in $global:LiveTestChildren) {
        $p = $entry.Process
        if ($null -ne $p -and -not $p.HasExited) {
            & taskkill.exe /PID $p.Id /T /F 2>$null | Out-Null
        }
    }
    $global:LiveTestChildren = New-Object System.Collections.ArrayList
}

function Wait-ApiHealth {
    param([int] $TimeoutSec = 120)
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    $uri = "http://127.0.0.1:8000/api/race-engineer/health"
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -UseBasicParsing -Uri $uri -TimeoutSec 3
            if ($response.StatusCode -eq 200) {
                return $true
            }
        } catch {
            # API not ready yet.
        }
        Start-Sleep -Seconds 1
    }
    return $false
}

function Restart-TalkbackIfNeeded {
    param([int] $ExitCode)
    if ($global:TalkbackRestartCount -ge $MaxTalkbackRestarts) {
        Write-Host "Talkback exited (code $ExitCode). Max restarts ($MaxTalkbackRestarts) reached; leaving API/engineer up." -ForegroundColor Red
        return
    }
    $global:TalkbackRestartCount++
    $backoff = [Math]::Min(30, 2 * $global:TalkbackRestartCount)
    Write-Host "Talkback exited (code $ExitCode). Restart $global:TalkbackRestartCount/$MaxTalkbackRestarts in ${backoff}s (API/engineer stay up)." -ForegroundColor Yellow
    $waited = 0
    while ($waited -lt $backoff) {
        foreach ($entry in @($global:LiveTestChildren)) {
            if ($entry.Name -eq "api" -and $null -ne $entry.Process -and $entry.Process.HasExited) {
                Write-Host "API exited during talkback restart wait." -ForegroundColor Red
                Stop-LiveTestChildren
                exit $entry.Process.ExitCode
            }
        }
        Start-Sleep -Seconds 1
        $waited += 1
    }
    $null = Start-TalkbackChild
}

trap {
    Stop-LiveTestChildren
    break
}

try {
    Write-Host "=== Live Test Build 2 (V2 orchestrator) ===" -ForegroundColor Green
    Write-Host "Backend: $Backend"
    Write-Host "Logs: $logRoot"
    Write-Host "Env file (names loaded from): $EnvFile"
    if ((Test-EnvValuePresent "F1_PG_ENABLED") -and $env:F1_PG_ENABLED -eq "1") {
        Write-Host "F1_PG_ENABLED=1 (local recording). Ensure Docker Desktop is up with container simracing-db." -ForegroundColor Yellow
    }

    $null = Start-LoggedChild -Name "api" -FilePath $Python `
        -ArgumentList "-m uvicorn main:app --host 127.0.0.1 --port 8000 --log-level debug" `
        -WorkingDirectory $Backend

    if (-not (Wait-ApiHealth)) {
        Write-Host "API health endpoint did not respond in time." -ForegroundColor Red
        Stop-LiveTestChildren
        exit 1
    }
    Write-Host "API health OK." -ForegroundColor Green

    $null = Start-LoggedChild -Name "live_race_engineer" -FilePath $Python `
        -ArgumentList "-m telemetry.live_race_engineer -v" `
        -WorkingDirectory $Backend

    Start-Sleep -Seconds 2

    $null = Start-TalkbackChild

    if ($FrontendDir -and $FrontendDir.Trim().Length -gt 0) {
        $feRoot = (Resolve-Path -LiteralPath $FrontendDir.Trim()).Path
        $feScript = Join-Path $feRoot "start-dev.ps1"
        if (-not (Test-Path -LiteralPath $feScript)) {
            Write-Host "Frontend start-dev.ps1 not found under -FrontendDir." -ForegroundColor Red
            Stop-LiveTestChildren
            exit 1
        }
        $fePs = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
        $feArgs = "-NoProfile -ExecutionPolicy Bypass -File `"$feScript`""
        $null = Start-LoggedChild -Name "frontend" -FilePath $fePs -ArgumentList $feArgs -WorkingDirectory $feRoot
        Write-Host "Frontend starting on http://127.0.0.1:5173 (see frontend.log)." -ForegroundColor Green
    }

    Write-Host "Processes running. Press Ctrl+C to stop all children." -ForegroundColor Yellow
    Write-Host "After the session: python scripts/voice_latency_summary.py" -ForegroundColor Yellow
    Write-Host "                  python scripts/trace_latency_summary.py" -ForegroundColor Yellow
    while ($true) {
        Start-Sleep -Seconds 2
        foreach ($entry in @($global:LiveTestChildren)) {
            $p = $entry.Process
            if ($null -ne $p -and $p.HasExited) {
                $name = $entry.Name
                $code = $p.ExitCode
                if ($name -eq "api") {
                    Write-Host "$name exited with code $code." -ForegroundColor Red
                    Stop-LiveTestChildren
                    exit $code
                }
                if ($name -eq "talkback") {
                    $global:LiveTestChildren = [System.Collections.ArrayList]@(
                        $global:LiveTestChildren | Where-Object { $_.Name -ne "talkback" }
                    )
                    Restart-TalkbackIfNeeded -ExitCode $code
                    continue
                }
                Write-Host "$name exited with code $code (not stopping stack)." -ForegroundColor Yellow
                $global:LiveTestChildren = [System.Collections.ArrayList]@(
                    $global:LiveTestChildren | Where-Object { $_.Process -ne $p }
                )
            }
        }
    }
}
finally {
    Stop-LiveTestChildren
}