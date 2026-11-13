"""Microphone open and close sounds.

These are the files supplied for the radio control, not ElevenLabs speech.
Playback waits until the file has been decoded so the microphone opens after
the opening sound, and capture stops before the closing sound.
"""
from __future__ import annotations

import logging
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

logger = logging.getLogger("telemetry.voice_talkback.feedback")

OPEN_NAME = "OpenRadio.mp3"
CLOSE_NAME = "CloseRadio.mp3"


def asset_dir() -> Path:
    return Path(__file__).resolve().parent / "assets"


class FeedbackBank:
    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = root or asset_dir()
        self._wav: dict[str, Optional[bytes]] = {}

    def path(self, kind: str) -> Path:
        name = OPEN_NAME if kind == "open" else CLOSE_NAME
        return self.root / name

    def status(self) -> dict[str, dict]:
        report = {}
        for kind in ("open", "close"):
            path = self.path(kind)
            report[kind] = {"present": path.is_file(), "filename": path.name, "bytes": path.stat().st_size if path.is_file() else 0}
        return report

    def wav(self, kind: str) -> Optional[bytes]:
        if kind not in ("open", "close"):
            return None
        if kind in self._wav:
            return self._wav[kind]
        path = self.path(kind)
        if not path.is_file():
            self._wav[kind] = None
            return None
        try:
            decoded = _decode_mp3(path)
        except Exception:
            logger.exception("radio feedback could not be decoded: %s", path.name)
            decoded = None
        self._wav[kind] = decoded
        return decoded


def _decode_mp3(path: Path) -> bytes:
    """Decode to a seekable WAV so the header sizes are real.

    ffmpeg cannot rewrite the RIFF sizes when the output is a pipe, and those
    files then look several hours long to the wave module.
    """
    import imageio_ffmpeg

    target = None
    proc = None
    data = b""
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
            target = handle.name
        proc = subprocess.run(
            [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-v", "error", "-i", str(path), "-ac", "2", "-ar", "44100", target],
            capture_output=True,
            check=False,
        )
        data = Path(target).read_bytes() if Path(target).is_file() else b""
    finally:
        if target:
            Path(target).unlink(missing_ok=True)
    if proc is None or proc.returncode != 0 or not data.startswith(b"RIFF"):
        detail = (proc.stderr or b"").decode("utf-8", errors="replace")[-240:]
        raise RuntimeError(detail or "ffmpeg did not return a WAV")
    return data
