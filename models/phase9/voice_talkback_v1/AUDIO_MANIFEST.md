# Audio manifest

The files that ship with this repository are in `models/phase9/voice_talkback_v1/pack/`. `metadata/phase9_radio.json` lists the 32 lines. Each entry has the clean text, the synthesis string, emotion, intensity, trigger, filename, byte size, duration, sha256, model id `eleven_v4`, and the same voice id as the original library. The API key is not in the file.

Playback loads an entry only when the MP3 is beside that manifest and the sha256 matches. A changed or missing file is ignored. The box call then stays on `PIT_002` alone.

`logs/voice_talkback/previews/` is only for listening copies. It is gitignored.

Regenerate a missing line, without touching the original 96, from the Backend directory:

```powershell
python -m telemetry.phase9_radio_build
```

That command skips files whose checksum already matches.
