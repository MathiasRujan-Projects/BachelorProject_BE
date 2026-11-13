"""One playback stream. A higher-priority call stops talkback and is not followed by it."""
from __future__ import annotations

import logging
import sys
import tempfile
import threading
import time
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
    """All winsound calls stay on the thread that is already inside play().

    winsound.PlaySound is not safe to call from two threads. A stop from the
    push-to-talk thread only sets an event; the playing thread is the one that
    purges. That is the access-violation path seen as exit code -1073741819.
    """

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._busy = threading.Lock()
        self._winsound = threading.Lock()

    def _purge(self) -> None:
        import winsound

        with self._winsound:
            winsound.PlaySound(None, winsound.SND_PURGE)

    def play(self, wav: bytes, max_s: Optional[float] = None) -> str:
        if sys.platform != "win32" or not wav:
            return "unavailable"
        import winsound

        self._stop.clear()
        path = None
        with self._busy:
            try:
                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
                    handle.write(wav)
                    path = handle.name
                flags = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
                with self._winsound:
                    winsound.PlaySound(path, flags)
                seconds = _wav_seconds(wav)
                limit = seconds if max_s is None else min(seconds, float(max_s))
                waited = 0.0
                state = "played"
                while waited < limit - 1e-6:
                    step = min(0.05, limit - waited)
                    if self._stop.wait(step):
                        state = "stopped"
                        break
                    waited += step
                    check = getattr(self, "_release_check", None)
                    if callable(check) and not check():
                        state = "stopped"
                        break
                if state == "stopped" or (max_s is not None and seconds > float(max_s)):
                    self._purge()
                return "played" if state == "played" else "stopped"
            except Exception:
                logger.warning("audio playback failed", exc_info=True)
                return "error"
            finally:
                if path:
                    try:
                        Path(path).unlink(missing_ok=True)
                    except OSError:
                        pass

    def stop(self) -> None:
        self._stop.set()
        if self._busy.locked() or sys.platform != "win32":
            return
        try:
            self._purge()
        except RuntimeError:
            pass


def _wav_seconds(wav: bytes) -> float:
    """Duration of a WAV. Ignore a header whose frame count cannot fit in the file.

    A WAV written to a pipe often leaves the data size as 0xFFFFFFFF. The wave
    module then reports about 6.8 hours for a one-second clip, and playback
    holds the output for that long.
    """
    try:
        import io

        with wave.open(io.BytesIO(wav), "rb") as handle:
            rate = handle.getframerate() or 1
            channels = max(1, handle.getnchannels())
            width = max(1, handle.getsampwidth())
            block = channels * width
            frames = handle.getnframes()
            if block and frames * block > len(wav):
                frames = max(0, len(wav) - 44) // block
            return max(0.05, min(120.0, frames / float(rate)))
    except (wave.Error, EOFError):
        return 0.2


class AudioArbiter:
    def __init__(self, player: AudioPlayer, gate: Generation) -> None:
        self.player = player
        self.gate = gate
        self._playback = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.critical = False
        self.owner = "idle"
        self.owner_since: float | None = None
        self.played: list[tuple[str, int]] = []
        self.bus_path = None

    def ownership(self) -> dict:
        held = None
        if self.owner != "idle" and self.owner_since is not None:
            held = round(time.monotonic() - self.owner_since, 2)
        return {"owner": self.owner, "held_s": held, "critical": self.critical}

    def _acquire_owner(self, owner: str) -> None:
        self.owner = owner
        self.owner_since = time.monotonic()
        logger.info("audio acquire owner=%s", owner)

    def _release_owner(self, owner: str, state: str) -> None:
        held = 0.0 if self.owner_since is None else time.monotonic() - self.owner_since
        logger.info("audio release owner=%s state=%s held=%.2fs", owner, state, held)
        self.owner = "idle"
        self.owner_since = None

    def _arm_release(self, owner: str, generation: str) -> None:
        from telemetry.voice_talkback.audio_bus import still_owner

        path = self.bus_path
        if self.player is not None:
            self.player._release_check = lambda: still_owner(owner, generation, path=path)
        self._ticket = (owner, generation)

    def _drop_release(self) -> None:
        ticket = getattr(self, "_ticket", None)
        if ticket:
            from telemetry.voice_talkback.audio_bus import release

            release(ticket[0], ticket[1], path=self.bus_path)
        self._ticket = None
        if self.player is not None:
            self.player._release_check = None

    def play(self, wav: Optional[bytes], token: Token, session_uid: Optional[str], priority: int = TALKBACK) -> str:
        if wav is None:
            return "no_audio"
        if not token.alive(session_uid):
            return "stale"
        claimed = False
        state = "error"
        try:
            if priority < CRITICAL:
                from telemetry.voice_talkback.audio_bus import claim
                from telemetry.voice_talkback.lease import wait_for_speakers

                if wait_for_speakers() == "held":
                    logger.info("audio deferred owner=browser-radio")
                    return "deferred"
                ticket = claim("talkback", priority, _wav_seconds(wav) + 1.5, path=self.bus_path)
                if not ticket.get("granted"):
                    logger.info("audio deferred owner=%s", ticket.get("owner"))
                    return "deferred"
                self._arm_release("talkback", str(ticket.get("generation") or ""))
                claimed = True
            with self._playback:
                if not token.alive(session_uid):
                    return "stale"
                self.active += 1
                self.max_active = max(self.max_active, self.active)
                label = "critical" if priority >= CRITICAL else "talkback"
                self.played.append((label, priority))
                self._acquire_owner(label)
                try:
                    try:
                        state = self.player.play(wav) or "error"
                    except Exception:
                        logger.exception("audio playback failed")
                        state = "error"
                finally:
                    self.active = max(0, self.active - 1)
                    self._release_owner(label, "done" if state == "played" else str(state))
        except Exception:
            logger.exception("audio playback failed")
            state = "error"
        finally:
            if claimed:
                self._drop_release()
        if not token.alive(session_uid) or state == "stopped":
            return "interrupted"
        return "played" if state == "played" else state

    def preempt(self, critical_wav: Optional[bytes] = None) -> str:
        """Stop talkback. The cancelled answer is not played again.

        A critical clip is played only when this process holds the speakers.
        Playing it anyway is the second copy, about half a second after the
        browser. One playback error clears the critical flag so the next
        message can still be heard.
        """
        self.critical = True
        try:
            self.gate.bump()
            try:
                self.player.stop()
            except Exception:
                logger.exception("audio stop failed")
            if not critical_wav:
                return "stopped"
            from telemetry.voice_talkback.audio_bus import CRITICAL as BUS_CRITICAL, claim

            ticket = claim("talkback", BUS_CRITICAL, _wav_seconds(critical_wav) + 0.4, path=self.bus_path)
            if not ticket.get("granted"):
                logger.info(
                    "critical audio deferred owner=%s reason=%s",
                    ticket.get("owner"),
                    ticket.get("reason"),
                )
                return "deferred"
            self._arm_release("talkback", str(ticket.get("generation") or ""))
            try:
                with self._playback:
                    self.active += 1
                    self.max_active = max(self.max_active, self.active)
                    self.played.append(("critical", CRITICAL))
                    self._acquire_owner("critical")
                    try:
                        self.player.play(critical_wav)
                    except Exception:
                        logger.exception("critical audio playback failed")
                        return "error"
                    finally:
                        self.active = max(0, self.active - 1)
                        self._release_owner("critical", "done")
            finally:
                self._drop_release()
            return "played_critical"
        finally:
            self.critical = False

    def play_effect(self, wav: Optional[bytes], max_s: Optional[float] = None) -> str:
        """UI feedback. A critical call keeps the output. Any other held player is busy, not a race call."""
        if not wav:
            return "missing"
        from telemetry.voice_talkback.lease import active_lease

        lease = active_lease()
        if self.critical or (lease is not None and int(lease.get("priority") or 0) >= CRITICAL):
            logger.info("audio preview deferred owner=critical")
            return "critical"
        if lease is not None:
            logger.info("audio preview deferred owner=race-radio")
            return "busy"
        from telemetry.voice_talkback.audio_bus import claim

        seconds = min(_wav_seconds(wav), float(max_s)) if max_s is not None else _wav_seconds(wav)
        ticket = claim("talkback-cue", 25, seconds + 0.2, path=self.bus_path)
        if not ticket.get("granted"):
            logger.info("audio preview deferred owner=%s", ticket.get("owner"))
            return "busy"
        self._arm_release("talkback-cue", ticket["generation"])
        if not self._playback.acquire(blocking=False):
            self._drop_release()
            logger.info("audio preview deferred owner=%s held=%s", self.owner, self.ownership().get("held_s"))
            return "busy"
        state = "error"
        try:
            if self.critical:
                logger.info("audio preview deferred owner=critical")
                return "critical"
            self._acquire_owner("preview")
            try:
                try:
                    state = self.player.play(wav, max_s) if max_s is not None else self.player.play(wav)
                except Exception:
                    logger.exception("audio preview failed")
                    raise
            finally:
                self._release_owner("preview", state)
        finally:
            self._playback.release()
            self._drop_release()
        return "played" if state == "played" else state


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
