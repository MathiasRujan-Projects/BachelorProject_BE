# Live Test Build 1 — start API, live race engineer, talkback, and optionally the frontend.
# Loads secrets from an existing .env file; never prints or logs values.
#
# Usage:
#   .\scripts\start_live_test.ps1 -EnvFile C:\path\to\main\Backend\.env
#   .\scripts\start_live_test.ps1 -EnvFile C:\path\to\main\Backend\.env -FrontendDir C:\path\to\BachelorProject_FE

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string] $EnvFile,

    [Parameter(Mandatory = $false)]
    [string] $FrontendDir
)

$ErrorActionPreference = "Stop"
$Backend = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location -LiteralPath $Backend

function Import-DotEnvNames {
    param([string] $Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        throw "Env file not found: $Path"
    }
    $names = New-Object 'System.Collections.Generic.HashSet[string]'
    Get-Content -LiteralPath $Path | ForEach-Object {
        $line = $_.Trim()
        if ($line.Length -eq 0 -or $line.StartsWith("#")) {
            return
        }
        $eq = $line.IndexOf("=")
        if ($eq -lt 1) {
            return
        }
        $name = $line.Substring(0, $eq).Trim()
        if ($name.Length -eq 0) {
            return
        }
        $null = $names.Add($name)
    }
    return $names
}

function Import-DotEnvFile {
    param([string] $Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        throw "Env file not found: $Path"
    }
    Get-Content -LiteralPath $Path | ForEach-Object {
        $line = $_.Trim()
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
$missing = Get-MissingRequiredEnv
if ($missing.Count -gt 0) {
    Write-Host "Missing required environment variables (names only):"
    foreach ($name in $missing) {
        Write-Host "  $name"
    }
    exit 1
}

$env:F1_RADIO_PLANNER = "rules"
$env:F1_PG_ENABLED = "0"
$env:F1_ENGINEER_V2_LIVE = "1"
$env:F1_ENGINEER_V2_LLM = "openai"
$env:F1_TALKBACK_ACK_S = "1.5"
$env:F1_LIVE_DIAG = "1"
if ($env:F1_RADIO_GROW) {
    Remove-Item Env:F1_RADIO_GROW -ErrorAction SilentlyContinue
}

$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$logRoot = Join-Path $Backend "logs\live_test_$stamp"
New-Item -ItemType Directory -Path $logRoot -Force | Out-Null

$global:LiveTestChildren = New-Object System.Collections.ArrayList

function Start-LoggedChild {
    param(
        [string] $Name,
        [string] $FilePath,
        [string] $ArgumentList,
        [string] $WorkingDirectory
    )
    $logPath = Join-Path $logRoot "$Name.log"
    Write-Host "Starting $Name (log: $logPath)" -ForegroundColor Cyan

    $inner = "`"$FilePath`" $ArgumentList"
    $cmd = "/c $inner >> `"$logPath`" 2>&1"
    $proc = Start-Process -FilePath "cmd.exe" -ArgumentList $cmd -WorkingDirectory $WorkingDirectory -PassThru -WindowStyle Normal

    [void]$global:LiveTestChildren.Add(@{
        Name    = $Name
        Process = $proc
    })
    return $proc
}

function Stop-LiveTestChildren {
    foreach ($entry in $global:LiveTestChildren) {
        $p = $entry.Process
        if ($null -ne $p -and -not $p.HasExited) {
            try {
                Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
            } catch {
                # Best effort.
            }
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

trap {
    Stop-LiveTestChildren
    break
}

try {
    Write-Host "=== Live Test Build 1 ===" -ForegroundColor Green
    Write-Host "Backend: $Backend"
    Write-Host "Logs: $logRoot"
    Write-Host "Env file (names loaded from): $EnvFile"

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

    $null = Start-LoggedChild -Name "talkback" -FilePath $Python `
        -ArgumentList "-m telemetry.voice_talkback" `
        -WorkingDirectory $Backend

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
    while ($true) {
        Start-Sleep -Seconds 2
        foreach ($entry in @($global:LiveTestChildren)) {
            $p = $entry.Process
            if ($null -ne $p -and $p.HasExited) {
                Write-Host "$($entry.Name) exited with code $($p.ExitCode)." -ForegroundColor Red
                Stop-LiveTestChildren
                exit $p.ExitCode
            }
        }
    }
}
finally {
    Stop-LiveTestChildren
}