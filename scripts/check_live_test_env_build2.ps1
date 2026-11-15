# Preflight for Live Test Build 2 (V2 tool orchestrator). Names only — never values.
#
# Usage:
#   .\scripts\check_live_test_env_build2.ps1 -EnvFile C:\path\to\main\Backend\.env

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string] $EnvFile
)

$ErrorActionPreference = "Stop"
$preflight = Join-Path $PSScriptRoot "check_live_test_env.ps1"
if (-not (Test-Path -LiteralPath $preflight)) {
    throw "Missing check_live_test_env.ps1"
}
& $preflight -EnvFile $EnvFile
$exitCode = $LASTEXITCODE
if ($exitCode -ne 0) {
    exit $exitCode
}

Write-Host "`n=== Build 2 orchestrator flags (launcher will set) ===" -ForegroundColor Cyan
foreach ($line in @(
    "F1_RADIO_PLANNER=rules",
    "F1_PG_ENABLED=0",
    "F1_ENGINEER_V2_LIVE=1",
    "F1_ENGINEER_V2_LLM=openai",
    "F1_ENGINEER_V2_TOOLS=1",
    "F1_ENGINEER_V2_TRACE=1",
    "F1_TALKBACK_ACK_S=1.5",
    "F1_LIVE_DIAG=1",
    "F1_ENGINEER_V2_P6_LIVE=1",
    "F1_ENGINEER_V2_P6_ON_AIR=sim_alternative_loss",
    "F1_ENGINEER_V2_P6_SHADOW=0",
    "F1_ENGINEER_V2_P6_LLM=0",
    "F1_ENGINEER_V2_P6_SIM_MIN_MAG_S=1.5",
    "F1_TALKBACK_TTS_FIRST_SENTENCE=0",
    "F1_HTTP_REUSE=0"
)) {
    Write-Host "  $line"
}
Write-Host "`nBuild 2 preflight passed (see docs/BUILD2_LAUNCH_PACK.md for full flag rationale)." -ForegroundColor Green
exit 0