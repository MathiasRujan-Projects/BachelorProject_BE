"""One playback stream. A higher-priority call stops talkback and is not followed by it."""
from __future__ import annotations

import logging
import sys
import tempfile
import threading
import wave
from pathlib import Path
from typing import Optional

logger = logging.getLogger("telemetry.voice_talkback.arbiter")

CRITICAL = 40
URGENT = 30
TALKBACK = 20
INFO = 10


class Generation:
    def __init__(self) -> None:
        self.value = 0
        self._lock = threading.Lock()

    def bump(self) -> int:
        with self._lock:
            self.value += 1
            return self.value

    def read(self) -> int:
        with self._lock:
            return self.value


class Token:
    def __init__(self, generation: int, session_uid: Optional[str], gate: Generation) -> None:
        self.generation = generation
        self.session_uid = session_uid
        self.gate = gate

    def alive(self, session_uid: Optional[str]) -> bool:
        if self.gate.read() != self.generation:
            return False
        from telemetry.voice_talkback.context import same_uid, uid_key

        if uid_key(self.session_uid) in (None, "0"):
            return uid_key(session_uid) in (None, "0")
        return same_uid(self.session_uid, session_uid)


class AudioPlayer:
    def play(self, wav: bytes) -> str:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError


class SilentPlayer(AudioPlayer):
    def __init__(self) -> None:
        self.played: list[int] = []
        self.stopped = 0

    def play(self, wav: bytes) -> str:
        self.played.append(len(wav))
        return "played"

    def stop(self) -> None:
        self.stopped += 1


class WindowsPlayer(AudioPlayer):
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def play(self, wav: bytes) -> str:
        if sys.platform != "win32" or not wav:
            return "unavailable"
        import winsound

        self._stop.clear()
        path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
                handle.write(wav)
                path = handle.name
            flags = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
            winsound.PlaySound(path, flags)
            seconds = _wav_seconds(wav)
            if self._stop.wait(seconds):
                winsound.PlaySound(None, winsound.SND_PURGE)
                return "stopped"
            return "played"
        except Exception:
            logger.warning("audio playback failed")
            return "error"
        finally:
            if path:
                try:
                    Path(path).unlink(missing_ok=True)
                except OSError:
                    pass

    def stop(self) -> None:
        self._stop.set()
        if sys.platform != "win32":
            return
        import winsound

        try:
            winsound.PlaySound(None, winsound.SND_PURGE)
        except RuntimeError:
            pass


def _wav_seconds(wav: bytes) -> float:
    try:
        import io

        with wave.open(io.BytesIO(wav), "rb") as handle:
            frames = handle.getnframes()
            rate = handle.getframerate() or 1
            return max(0.05, frames / float(rate))
    except (wave.Error, EOFError):
        return 0.2


class AudioArbiter:
    def __init__(self, player: AudioPlayer, gate: Generation) -> None:
        self.player = player
        self.gate = gate
        self._playback = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.played: list[tuple[str, int]] = []

    def play(self, wav: Optional[bytes], token: Token, session_uid: Optional[str], priority: int = TALKBACK) -> str:
        if wav is None:
            return "no_audio"
        if not token.alive(session_uid):
            return "stale"
        with self._playback:
            if not token.alive(session_uid):
                return "stale"
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            label = "critical" if priority >= CRITICAL else "talkback"
            self.played.append((label, priority))
            try:
                state = self.player.play(wav)
            finally:
                self.active = max(0, self.active - 1)
        if not token.alive(session_uid) or state == "stopped":
            return "interrupted"
        return "played" if state == "played" else state

    def preempt(self, critical_wav: Optional[bytes] = None) -> str:
        """Stop talkback. The cancelled answer is not played again."""
        self.gate.bump()
        self.player.stop()
        if not critical_wav:
            return "stopped"
        with self._playback:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.played.append(("critical", CRITICAL))
            try:
                self.player.play(critical_wav)
            finally:
                self.active = max(0, self.active - 1)
        return "played_critical"


def is_critical_message(message: dict) -> bool:
    if not isinstance(message, dict):
        return False
    if message.get("speak") is False:
        return False
    if message.get("kind") == "talkback":
        return False
    kind = str(message.get("kind") or "")
    if kind in ("damage", "track"):
        return True
    try:
        return int(message.get("importance") or 0) >= 5
    except (TypeError, ValueError):
        return False
