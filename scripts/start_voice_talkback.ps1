Set-Location C:\Users\mathi\Desktop\BachelorProject\Backend
$env:TALKBACK_PTT_KEY = "RIGHT_CTRL"
$env:TALKBACK_STT = "auto"
$env:TALKBACK_STT_DEVICE = "cpu"
$env:TALKBACK_STT_MODEL = "tiny"
$env:TALKBACK_PLAY_CRITICAL = "0"
python -m telemetry.voice_talkback
