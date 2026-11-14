"""Record the Phase 9.1 lines and build the five listening previews.

Uses the voice and model already configured for the radio library.
Skips a file that is already in the manifest. Does not print the API key.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from telemetry.lap_builder import find_backend_dir
from telemetry.phase9_radio import BY_ID, CATALOG, manifest_path, radio_root


def _settings() -> tuple[str, str, str]:
    backend = find_backend_dir()
    load_dotenv(backend / ".env")
    load_dotenv(radio_root() / ".env")
    key = (os.getenv("ELEVENLABS_API_KEY") or "").strip()
    voice = (os.getenv("ELEVENLABS_VOICE_ID") or "").strip()
    model = (os.getenv("ELEVENLABS_MODEL_ID") or "eleven_v4").strip()
    if not key or not voice:
        raise SystemExit("ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID are required. Nothing was generated.")
    return key, voice, model


def _speak(key: str, voice: str, model: str, text: str) -> bytes:
    from telemetry.tls import context as tls_context

    body = json.dumps(
        {
            "text": text,
            "model_id": model,
            "voice_settings": {"stability": 0.75, "similarity_boost": 0.75},
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=mp3_44100_128",
        data=body,
        headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/mpeg"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60, context=tls_context()) as response:
            payload = response.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            import time
            time.sleep(2.0)
            with urllib.request.urlopen(request, timeout=60, context=tls_context()) as response:
                payload = response.read()
        else:
            raise RuntimeError(f"ElevenLabs speech request failed ({exc.code})") from None
    if not payload or not (payload.startswith(b"ID3") or payload[:1] == b"\xff"):
        raise RuntimeError("ElevenLabs did not return an MP3")
    return payload


def _ffmpeg() -> str:
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def _duration(path: Path) -> float:
    proc = subprocess.run(
        [_ffmpeg(), "-i", str(path), "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=False,
    )
    for line in (proc.stderr or "").splitlines():
        if "Duration:" in line:
            stamp = line.split("Duration:", 1)[1].split(",", 1)[0].strip()
            hours, minutes, seconds = stamp.split(":")
            return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    return 0.0


def generate_missing() -> dict:
    """Record catalog lines that are not on disk yet, including the holding acks.

    PHASE9_ACK_001 and PHASE9_ACK_002 are skipped when their MP3 and checksum
    are already in the manifest. This does not run from the live server.
    """
    key, voice, model = _settings()
    root = radio_root()
    folder = root / "audio" / "PHASE9"
    folder.mkdir(parents=True, exist_ok=True)
    path = manifest_path(root)
    payload = {"model_id": model, "voice_id": voice, "messages": {}}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                payload = loaded
                payload["messages"] = dict(loaded.get("messages") or {})
        except (OSError, json.JSONDecodeError):
            pass
    made = 0
    for row in CATALOG:
        audio = root / "audio" / row["filename"]
        existing = payload["messages"].get(row["id"])
        same_text = isinstance(existing, dict) and existing.get("tts_text") == row["tts_text"]
        if audio.is_file() and same_text and existing.get("sha256"):
            if hashlib.sha256(audio.read_bytes()).hexdigest() == existing.get("sha256"):
                continue
        data = _speak(key, voice, model, row["tts_text"])
        audio.parent.mkdir(parents=True, exist_ok=True)
        audio.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        payload["messages"][row["id"]] = {
            "id": row["id"],
            "text": row["text"],
            "tts_text": row["tts_text"],
            "emotion": row["emotion"],
            "intensity": row["intensity"],
            "trigger": row["trigger"],
            "priority": row["priority"],
            "filename": row["filename"],
            "model_id": model,
            "voice_id": voice,
            "sha256": digest,
            "bytes": len(data),
            "duration_s": round(_duration(audio), 3),
            "available": True,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        made += 1
        print(f"recorded {row['id']} ({len(data)} bytes)", flush=True)
    payload["model_id"] = model
    payload["voice_id"] = voice
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"new clips: {made}", flush=True)
    return payload


def _concat(sources: list[tuple[Path, float]], destination: Path) -> None:
    """Join MP3s with a gap in seconds before each item after the first."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = _ffmpeg()
    args = [ffmpeg, "-y"]
    filters = []
    labels = []
    for index, (source, gap) in enumerate(sources):
        args.extend(["-i", str(source)])
        if gap > 0:
            filters.append(f"[{index}:a]adelay={int(gap * 1000)}|{int(gap * 1000)}[a{index}]")
            labels.append(f"[a{index}]")
        else:
            labels.append(f"[{index}:a]")
    filters.append("".join(labels) + f"concat=n={len(sources)}:v=0:a=1[out]")
    args.extend(["-filter_complex", ";".join(filters), "-map", "[out]", "-c:a", "libmp3lame", "-b:a", "192k", str(destination)])
    proc = subprocess.run(args, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not destination.is_file() or destination.stat().st_size < 1000:
        raise RuntimeError("preview assembly failed")


def build_previews() -> list[Path]:
    root = radio_root()
    payload = json.loads(manifest_path(root).read_text(encoding="utf-8"))

    def audio(clip_id: str) -> Path:
        entry = payload["messages"][clip_id]
        return root / "audio" / entry["filename"]

    pit = root / "audio" / "PIT" / "PIT_002.mp3"
    if not pit.is_file():
        raise RuntimeError("PIT_002.mp3 is missing; the pit preview was not built")
    out = find_backend_dir() / "logs" / "voice_talkback" / "previews"
    jobs = {
        "preview_pit_medium_mfd.mp3": [(pit, 0.0), (audio("PHASE9_MEDIUM"), 0.15), (audio("PHASE9_MFD"), 0.15)],
        "preview_race_start.mp3": [(audio("PHASE9_START_001"), 0.0)],
        "preview_final_lap.mp3": [(audio("PHASE9_FINAL_001"), 0.0)],
        "preview_race_engineer_demo.mp3": [
            (audio("PHASE9_START_001"), 0.0),
            (pit, 0.7),
            (audio("PHASE9_MEDIUM"), 0.15),
            (audio("PHASE9_MFD"), 0.15),
            (audio("PHASE9_FINAL_001"), 0.7),
        ],
        "preview_emotion_comparison.mp3": [
            (audio("PHASE9_EMO_NEUTRAL"), 0.0),
            (audio("PHASE9_EMO_FIRM"), 0.8),
            (audio("PHASE9_EMO_EXCITED"), 0.8),
        ],
    }
    written = []
    for name, parts in jobs.items():
        target = out / name
        _concat(parts, target)
        print(f"{target} {target.stat().st_size} bytes { _duration(target):.2f}s", flush=True)
        written.append(target)
    return written


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if "previews" in args and "generate" not in args:
        build_previews()
        return 0
    generate_missing()
    if "previews" in args or not args:
        build_previews()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
