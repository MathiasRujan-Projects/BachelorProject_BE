# Start the voice-talkback process. The saved driver profile is applied by the Python entry point.
# A second copy is not started when 127.0.0.1:8765 already answers as this service.
# Usage: .\scripts\start_voice_talkback.ps1

$ErrorActionPreference = "Stop"
$Backend = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location -LiteralPath $Backend

$VenvPython = Join-Path $Backend ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $VenvPython) {
    $Python = $VenvPython
} else {
    $Python = "python"
}

try {
    $Host.UI.RawUI.WindowTitle = "Voice Talkback"
} catch {
    # Window title is best-effort.
}

function Test-TalkbackReady {
    try {
        $response = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:8765/status" -TimeoutSec 2
        $payload = $response.Content | ConvertFrom-Json
        return ($payload.service -eq "online")
    } catch {
        return $false
    }
}

if (Test-TalkbackReady) {
    Write-Host "Voice talkback is already running on 127.0.0.1:8765. A second instance was not started." -ForegroundColor Yellow
    exit 0
}

$env:TALKBACK_PTT_KEY = "RIGHT_CTRL"
$env:TALKBACK_STT = "auto"
$env:TALKBACK_STT_DEVICE = "cpu"
$env:TALKBACK_STT_MODEL = "tiny"
$env:TALKBACK_PLAY_CRITICAL = "0"

Write-Host "=== VOICE TALKBACK :8765 ===" -ForegroundColor Cyan
Write-Host "Python: $Python"
Write-Host "Saved profile settings override the keyboard default when radio_ptt is configured."

& $Python -m telemetry.voice_talkback
$code = $LASTEXITCODE
if ($code -ne 0) {
    Write-Host "Voice talkback exited with code $code." -ForegroundColor Red
}
exit $code
