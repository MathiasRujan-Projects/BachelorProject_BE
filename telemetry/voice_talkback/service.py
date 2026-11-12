"""Talkback runtime. Recording, recognition, and speech run on their own threads.

The completed-lap strategy loop is not called from here. A failure in speech
or the microphone is logged and the next question can still be asked.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Callable, Optional

from telemetry.voice_talkback.arbiter import AudioArbiter, Generation, Token, is_critical_message
from telemetry.voice_talkback.capture import MicUnavailable, WindowsMicrophone, pcm_peak, pcm_rms
from telemetry.voice_talkback.config import TalkbackConfig, load_config
from telemetry.voice_talkback.context import build_context, load_shadow_row, same_uid, uid_key
from telemetry.voice_talkback.intents import classify
from telemetry.voice_talkback.ptt import PushToTalk
from telemetry.voice_talkback.query import Answer, answer
from telemetry.voice_talkback.stt import SpeechRecognizer, Transcript

logger = logging.getLogger("telemetry.voice_talkback.service")


class TalkbackService:
    def __init__(
        self,
        config: Optional[TalkbackConfig] = None,
        *,
        context_provider: Optional[Callable[[], Any]] = None,
        recognizer: Optional[SpeechRecognizer] = None,
        synthesizer: Any = None,
        player: Any = None,
        poller: Any = None,
        capture: Any = None,
        feed_reader: Optional[Callable[[], dict]] = None,
        log_path: Optional[Path] = None,
    ) -> None:
        self.config = config or load_config()
        self.context_provider = context_provider or self._live_context
        self.recognizer = recognizer
        self.synthesizer = synthesizer
        self.player = player
        self.poller = poller
        self.capture = capture
        self.feed_reader = feed_reader or (lambda: {"messages": []})
        self.log_path = log_path
        self.gate = Generation()
        self.arbiter = AudioArbiter(self.player, self.gate) if self.player is not None else None
        self.dropped = 0
        self.failures = 0
        self.last_spoken: Optional[str] = None
        self._queue: deque = deque()
        self._cv = threading.Condition()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._seen: set[str] = set()
        self._session: Optional[str] = None
        self._log_lock = threading.Lock()

    def ask_text(self, text: str) -> dict[str, Any]:
        ctx = self._context()
        self._note_session(getattr(ctx, "session_uid", None))
        token = Token(self.gate.read(), getattr(ctx, "session_uid", None), self.gate)
        return self._answer_text(text, token, None)

    def submit_text(self, text: str) -> bool:
        return self._enqueue({"kind": "text", "text": text})

    def submit_audio(self, pcm: bytes) -> bool:
        return self._enqueue({"kind": "audio", "pcm": pcm})

    def start(self) -> None:
        self._prime_feed()
        self._stop.clear()
        if self.poller is not None and self.capture is not None:
            self._threads.append(self._spawn(self._ptt_loop, "talkback-ptt"))
        self._threads.append(self._spawn(self._work, "talkback-worker"))
        self._threads.append(self._spawn(self._watch, "talkback-radio"))

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        self.gate.bump()
        if self.player is not None:
            self.player.stop()
        with self._cv:
            self._cv.notify_all()
        for thread in self._threads:
            if thread is not threading.current_thread():
                thread.join(timeout)
        self._threads = []

    def _spawn(self, target, name: str) -> threading.Thread:
        thread = threading.Thread(target=target, name=name, daemon=True)
        thread.start()
        return thread

    def _enqueue(self, job: dict[str, Any]) -> bool:
        with self._cv:
            if self._stop.is_set():
                self.dropped += 1
                return False
            while len(self._queue) >= self.config.queue_max:
                self._queue.popleft()
                self.dropped += 1
            self._queue.append(job)
            self._cv.notify()
        return True

    def _work(self) -> None:
        while not self._stop.is_set():
            with self._cv:
                if not self._queue and not self._stop.is_set():
                    self._cv.wait(0.2)
                if not self._queue:
                    continue
                job = self._queue.popleft()
            try:
                kind = job.get("kind")
                if kind == "text":
                    self.ask_text(str(job.get("text") or ""))
                elif kind == "audio":
                    self._answer_audio(bytes(job.get("pcm") or b""))
                elif kind == "notice":
                    self._speak_fixed(str(job.get("text") or ""), str(job.get("reason") or "notice"))
            except Exception:
                self.failures += 1
                logger.exception("talkback worker failed")

    def _ptt_loop(self) -> None:
        talk = PushToTalk(
            vk=self.config.ptt_vk,
            wheel_button=self.config.wheel_button,
            poller=self.poller,
            on_press=lambda: None,
            on_release=lambda: None,
        )
        while not self._stop.is_set():
            was = talk.holding
            try:
                talk.poll_once()
            except Exception:
                self.failures += 1
                logger.exception("push-to-talk poll failed")
                self._stop.wait(self.config.poll_s)
                continue
            if talk.holding and not was:
                self.gate.bump()
                if self.player is not None:
                    self.player.stop()
                error = None
                pcm = b""
                try:
                    pcm = self.capture.record_until(
                        lambda: talk._held() and not self._stop.is_set(),
                        self.config.max_record_s,
                    )
                except MicUnavailable:
                    error = "mic_unavailable"
                except Exception:
                    self.failures += 1
                    logger.exception("microphone capture failed")
                    error = "mic_failed"
                while talk._held() and not self._stop.is_set():
                    self._stop.wait(self.config.poll_s)
                talk.holding = False
                talk.releases += 1
                if error == "mic_unavailable":
                    self._enqueue({"kind": "notice", "text": "No microphone.", "reason": "mic_unavailable"})
                elif error:
                    self._enqueue({"kind": "notice", "text": "Say again.", "reason": error})
                elif pcm:
                    self._enqueue({"kind": "audio", "pcm": pcm})
            else:
                self._stop.wait(self.config.poll_s)

    def _watch(self) -> None:
        while not self._stop.is_set():
            try:
                feed = self.feed_reader() or {}
            except Exception:
                self.failures += 1
                logger.exception("radio feed read failed")
                feed = {}
            self._note_session(feed.get("session_uid"))
            for message in feed.get("messages") or []:
                if not isinstance(message, dict):
                    continue
                ident = str(message.get("emitted_utc") or "")
                if not ident or ident in self._seen:
                    continue
                self._seen.add(ident)
                if not is_critical_message(message):
                    continue
                wav = None
                if self.config.play_critical and self.synthesizer is not None and message.get("clips"):
                    try:
                        wav = self.synthesizer._clips(message.get("clips"))
                    except Exception:
                        logger.warning("critical radio clip could not be rendered")
                        wav = None
                if self.arbiter is not None:
                    self.arbiter.preempt(wav)
                else:
                    self.gate.bump()
                    if self.player is not None:
                        self.player.stop()
            self._stop.wait(0.2)

    def _prime_feed(self) -> None:
        try:
            feed = self.feed_reader() or {}
        except Exception:
            return
        for message in feed.get("messages") or []:
            if isinstance(message, dict) and message.get("emitted_utc"):
                self._seen.add(str(message["emitted_utc"]))

    def _answer_audio(self, pcm: bytes) -> dict[str, Any]:
        ctx = self._context()
        self._note_session(getattr(ctx, "session_uid", None))
        token = Token(self.gate.read(), getattr(ctx, "session_uid", None), self.gate)
        if len(pcm) < int(self.config.sample_rate * self.config.min_record_s * 2):
            return self._speak_fixed("Say again.", "empty", token)
        level = pcm_rms(pcm)
        logger.info("microphone rms=%.1f peak=%s bytes=%s", level, pcm_peak(pcm), len(pcm))
        if level < self.config.silence_rms:
            return self._speak_fixed("Say again.", "silence", token)
        if self.config.keep_audio:
            self._keep(pcm)
        if self.recognizer is None:
            return self._speak_fixed("Say again.", "no_speech_engine", token)
        try:
            transcript = self.recognizer.transcribe(pcm, self.config.sample_rate)
        except TimeoutError:
            self.failures += 1
            return self._speak_fixed("Say again.", "stt_timeout", token)
        except Exception:
            self.failures += 1
            logger.exception("speech recognition failed")
            return self._speak_fixed("Say again.", "stt_failed", token)
        if not transcript.accepted:
            return self._speak_fixed("Say again.", transcript.reason or "rejected", token)
        return self._answer_text(transcript.text, token, transcript)

    def _answer_text(self, text: str, token: Token, transcript: Optional[Transcript]) -> dict[str, Any]:
        started = time.perf_counter()
        intent_started = time.perf_counter()
        intent = classify(text)
        intent_s = time.perf_counter() - intent_started
        ctx = self._context()
        if not token.alive(getattr(ctx, "session_uid", None)):
            return self._result(text, intent, None, "stale", started, intent_s, 0.0, 0.0, transcript)
        query_started = time.perf_counter()
        try:
            spoken = answer(intent, ctx, text)
        except Exception:
            self.failures += 1
            logger.exception("telemetry query failed")
            spoken = Answer("Stand by. Say that again.", intent, ["error"], "unavailable")
        query_s = time.perf_counter() - query_started
        ctx = self._context()
        if not token.alive(getattr(ctx, "session_uid", None)):
            return self._result(text, intent, spoken, "stale", started, intent_s, query_s, 0.0, transcript)
        audio = None
        tts_s = 0.0
        if self.synthesizer is not None:
            tts_started = time.perf_counter()
            try:
                audio = self.synthesizer.synthesize(spoken, getattr(ctx, "style", "calm"))
            except TimeoutError:
                self.failures += 1
                logger.warning("speech synthesis timed out")
            except Exception:
                self.failures += 1
                logger.exception("speech synthesis failed")
            tts_s = time.perf_counter() - tts_started
        ctx = self._context()
        self._note_session(getattr(ctx, "session_uid", None))
        if not token.alive(getattr(ctx, "session_uid", None)) or getattr(ctx, "finished", False):
            playback = "stale"
            payload = self._result(text, intent, spoken, playback, started, intent_s, query_s, tts_s, transcript)
            self._write_log(payload)
            return payload
        playback = "no_audio"
        if self.arbiter is not None:
            try:
                playback = self.arbiter.play(audio, token, getattr(ctx, "session_uid", None))
            except Exception:
                self.failures += 1
                logger.exception("audio playback failed")
                playback = "error"
        if playback == "played":
            self.last_spoken = spoken.text
        payload = self._result(text, intent, spoken, playback, started, intent_s, query_s, tts_s, transcript)
        self._write_log(payload)
        return payload

    def _speak_fixed(self, text: str, reason: str, token: Optional[Token] = None) -> dict[str, Any]:
        ctx = self._context()
        if token is None:
            token = Token(self.gate.read(), getattr(ctx, "session_uid", None), self.gate)
        spoken = Answer(text, "UNKNOWN_INTENT", [reason], "unavailable")
        playback = "no_audio"
        if self.synthesizer is not None and self.arbiter is not None and token.alive(getattr(ctx, "session_uid", None)):
            try:
                audio = self.synthesizer.synthesize(spoken, getattr(ctx, "style", "calm"))
                playback = self.arbiter.play(audio, token, getattr(ctx, "session_uid", None))
            except Exception:
                self.failures += 1
                playback = "error"
        payload = {
            "text": text,
            "driver": "",
            "intent": "UNKNOWN_INTENT",
            "authority": "unavailable",
            "sources": [reason],
            "experimental": False,
            "playback": playback,
            "reason": reason,
            "latencies": {},
        }
        self._write_log(payload)
        return payload

    def _result(self, driver, intent, spoken, playback, started, intent_s, query_s, tts_s, transcript) -> dict[str, Any]:
        return {
            "driver": driver,
            "text": None if spoken is None else spoken.text,
            "intent": None if spoken is None else spoken.intent or intent,
            "authority": None if spoken is None else spoken.authority,
            "sources": [] if spoken is None else list(spoken.sources),
            "experimental": False if spoken is None else spoken.experimental,
            "clip_plan": None if spoken is None else spoken.clip_plan,
            "playback": playback,
            "transcript": None if transcript is None else transcript.text,
            "transcript_engine": None if transcript is None else transcript.engine,
            "latencies": {
                "stt_s": None if transcript is None else round(transcript.latency_s, 4),
                "intent_s": round(intent_s, 4),
                "query_s": round(query_s, 4),
                "tts_s": round(tts_s, 4),
                "total_s": round(time.perf_counter() - started, 4),
            },
        }

    def _context(self):
        ctx = self.context_provider()
        if getattr(ctx, "last_message", None) is None and self.last_spoken:
            ctx.last_message = self.last_spoken
        return ctx

    def _note_session(self, uid: Any) -> None:
        key = uid_key(uid)
        if key in (None, "0"):
            return
        if self._session is not None and not same_uid(self._session, key):
            logger.info("session changed; dropping talkback for the previous race")
            self.gate.bump()
            if self.player is not None:
                self.player.stop()
            self.last_spoken = None
            with self._cv:
                self.dropped += len(self._queue)
                self._queue.clear()
        self._session = key

    def _live_context(self):
        from telemetry.live_diagnostics import default_log_root
        from telemetry.race_brief import read_brief

        telemetry: dict[str, Any] = {}
        try:
            telemetry = _get_json(self.config.telemetry_url, self.config.telemetry_timeout_s)
        except Exception:
            logger.warning("live telemetry was not read")
        try:
            brief = read_brief()
        except Exception:
            brief = {}
        root = Path(self.config.shadow_root) if self.config.shadow_root else default_log_root()
        uid = telemetry.get("session_uid") if isinstance(telemetry, dict) else None
        if not uid and isinstance(brief, dict):
            uid = brief.get("session_uid")
        state, row = load_shadow_row(root, uid)
        return build_context(
            telemetry if isinstance(telemetry, dict) else {},
            brief if isinstance(brief, dict) else {},
            row,
            shadow_state=state,
            last_message=self.last_spoken,
            style=self.config.resolved_style(),
            decision_stale_s=self.config.decision_stale_s,
        )

    def _keep(self, pcm: bytes) -> None:
        from telemetry.lap_builder import find_backend_dir
        from telemetry.voice_talkback.stt import pcm_to_wav

        folder = find_backend_dir() / "logs" / "voice_talkback" / "debug"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{int(time.time())}.wav").write_bytes(pcm_to_wav(pcm, self.config.sample_rate))
        except OSError:
            logger.warning("debug audio was not stored")

    def _write_log(self, payload: dict[str, Any]) -> None:
        if self.log_path is None:
            return
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self._log_lock:
                with self.log_path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(payload, ensure_ascii=True) + "\n")
        except OSError:
            logger.warning("talkback log was not written")


def _get_json(url: str, timeout: float) -> dict[str, Any]:
    from telemetry.tls import context as tls_context

    with urllib.request.urlopen(url, timeout=timeout, context=tls_context()) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    return payload if isinstance(payload, dict) else {}
