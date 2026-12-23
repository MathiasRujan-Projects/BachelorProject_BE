"""Talkback runtime. Recording, recognition, and speech run on their own threads.

The completed-lap strategy loop is not called from here. A failure in speech
or the microphone is logged and the next question can still be asked.

One driver turn walks push-to-talk, speech-to-text, understanding, the v1/v2
dispatcher, the grounded answer, synthesis, then the arbiter. A requested
reply is kind ``talkback``. An unsolicited BOX, safety-car, or damage call
stays on the radio feed at priority 40 and is not cut off by this reply.
The same turn id is spoken once.
"""
from __future__ import annotations

import hashlib
import json
import uuid
import logging
import os
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Callable, Optional

from telemetry.voice_talkback.arbiter import AudioArbiter, Generation, Token, is_critical_message
from telemetry.voice_talkback.binding import ButtonRegistration
from telemetry.voice_talkback.capture import MicUnavailable, WindowsMicrophone, pcm_peak, pcm_rms
from telemetry.voice_talkback.config import TalkbackConfig, load_config
from telemetry.voice_talkback.context import build_context, load_shadow_row, same_uid, uid_key
from telemetry.voice_talkback.devices import match_controller, sample_controllers
from telemetry.voice_talkback.modes import PttMachine
from telemetry.voice_talkback.query import Answer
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
        feedback: Any = None,
        controller_reader: Optional[Callable[[], list]] = None,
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
        self.feedback = feedback
        self.controller_reader = controller_reader or sample_controllers
        self.registration = ButtonRegistration()
        self.machine = PttMachine(self.config.mode, self.config.debounce_s, self.config.record_timeout_s)
        self.mic_state = "closed"
        self.wheel_connected = True
        self._wheel_loss_logged = False
        self._devices: list[dict[str, Any]] = []
        self._device_at = 0.0
        self._pending_config: Optional[TalkbackConfig] = None
        self._close_reason: Optional[str] = None
        self._radio_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._dialogue = None
        self.control = None
        self.publish_turns = False
        self.feed_path = None
        self.dialogue_path = None
        self.version_reader = None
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
        self._reply_claims: dict[str, float] = {}
        self._audio_turns: dict[str, tuple[str, float]] = {}

    def ask_text(self, text: str, turn_id: Optional[str] = None) -> dict[str, Any]:
        if self._v2_live():
            return self._v2_ask_text(text)
        ctx = self._context()
        self._note_session(getattr(ctx, "session_uid", None))
        token = Token(self.gate.read(), getattr(ctx, "session_uid", None), self.gate)
        turn = None
        if turn_id:
            turn = self._begin_turn(typed=True)
            turn["turn_id"] = str(turn_id)
        return self._answer_text(text, token, None, turn)

    def submit_text(self, text: str, turn_id: Optional[str] = None) -> bool:
        job: dict[str, Any] = {"kind": "text", "text": text}
        if turn_id:
            job["turn_id"] = str(turn_id)
        return self._enqueue(job)

    def submit_audio(self, pcm: bytes, turn_id: Optional[str] = None) -> bool:
        job: dict[str, Any] = {"kind": "audio", "pcm": pcm}
        if turn_id:
            job["turn_id"] = str(turn_id)
        return self._enqueue(job)

    def start(self, control_port: Optional[int] = None) -> bool:
        self._prime_feed()
        self._stop.clear()
        if self.poller is not None and self.capture is not None:
            self._threads.append(self._spawn(self._ptt_loop, "talkback-ptt"))
        self._threads.append(self._spawn(self._work, "talkback-worker"))
        self._threads.append(self._spawn(self._watch, "talkback-radio"))
        if control_port:
            from telemetry.voice_talkback.control import ControlServer

            self.control = ControlServer(self, control_port)
            if not self.control.start():
                self.stop(timeout=1.0)
                return False
        return True

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        self.gate.bump()
        if self.control is not None:
            self.control.stop()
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
                    self.ask_text(str(job.get("text") or ""), turn_id=job.get("turn_id"))
                elif kind == "audio":
                    self._answer_audio(bytes(job.get("pcm") or b""), turn_id=job.get("turn_id"))
                elif kind == "notice":
                    self._speak_fixed(str(job.get("text") or ""), str(job.get("reason") or "notice"))
            except Exception:
                self.failures += 1
                logger.exception("talkback worker failed")

    def _ptt_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._ptt_once()
            except Exception:
                self.failures += 1
                logger.exception("push-to-talk poll failed")
                self._stop.wait(self.config.poll_s)

    def _ptt_once(self) -> None:
        self._refresh_devices()
        self._sync_wheel()
        with self._radio_lock:
            reg_state = self.registration.state
        if reg_state == "listening":
            devices = self.controller_reader()
            self._devices = devices
            with self._radio_lock:
                if self.registration.state == "listening":
                    self.registration.poll(devices, time.monotonic())
            self._stop.wait(self.config.poll_s)
            return
        if reg_state == "detected":
            self._stop.wait(self.config.poll_s)
            return
        if self._pending_config is not None and self.mic_state == "closed":
            pending = self._pending_config
            self._pending_config = None
            self._install(pending)
        event = self.machine.poll(self._level_down(), time.monotonic())
        if event != "open":
            self._stop.wait(self.config.poll_s)
            return
        self._close_reason = None
        self._set_mic("recording", overwrite=True)
        if self._v2_live():
            self._v2_signal_ptt(True)
        # A new question cancels an in-flight talkback reply. It must not
        # stop a BOX, safety-car, or damage call that already holds the speakers.
        if not self._speakers_blocked(default_bus=True):
            self.gate.bump()
            if self.player is not None:
                self.player.stop()
        self._play_cue("open", max_s=0.32)
        error = None
        pcm = b""
        try:
            pcm = self.capture.record_until(self._still_recording, self.machine.timeout_s + 0.5)
        except MicUnavailable:
            error = "mic_unavailable"
        except Exception:
            self.failures += 1
            logger.exception("microphone capture failed")
            error = "mic_failed"
        if self.machine.open:
            self.machine.force_close(wait_for_release=self._level_down())
        if self._v2_live():
            self._v2_signal_ptt(False)
        reason = self._close_reason or error or "release"
        if reason == "timeout":
            logger.warning("push-to-talk recording timed out after %.1fs", self.machine.timeout_s)
        self._set_mic("closed", overwrite=True)
        if error == "mic_unavailable":
            self._enqueue({"kind": "notice", "text": "No microphone.", "reason": "mic_unavailable"})
        elif error:
            logger.info("push-to-talk recording was not sent: %s", error)
        elif pcm:
            self._play_cue("close", max_s=0.35)
            turn_key = uuid.uuid4().hex
            if self._v2_live():
                if not hasattr(self, "_v2_speech_end_ms_by_turn"):
                    self._v2_speech_end_ms_by_turn = {}
                self._v2_speech_end_ms_by_turn[str(turn_key)] = time.time() * 1000.0
            self._enqueue({"kind": "audio", "pcm": pcm, "turn_id": turn_key})

    def _still_recording(self) -> bool:
        if self._stop.is_set():
            return False
        event = self.machine.poll(self._level_down(), time.monotonic())
        if event in ("close", "timeout"):
            self._close_reason = event
            return False
        return bool(self.machine.open)

    def _level_down(self) -> bool:
        key = bool(self.poller and self.poller.key_down(self.config.ptt_vk))
        button = self.config.wheel_button
        if not button:
            self.wheel_connected = True
            return key
        mask = self.poller.wheel_buttons() if self.poller is not None else None
        if mask is None:
            if self.wheel_connected:
                self.wheel_connected = False
                if not self._wheel_loss_logged:
                    self._wheel_loss_logged = True
                    logger.warning("steering-wheel PTT lost the device; keyboard PTT remains")
            return key
        self.wheel_connected = True
        self._wheel_loss_logged = False
        bit = 1 << (int(button) - 1)
        return key or bool(int(mask) & bit)

    def _refresh_devices(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._device_at) < 0.5:
            return
        self._device_at = now
        try:
            self._devices = self.controller_reader()
        except Exception:
            self.failures += 1
            logger.exception("controller discovery failed")
            self._devices = []

    def _sync_wheel(self) -> None:
        if not self.config.wheel_button or self.poller is None:
            return
        match = match_controller(
            self._devices,
            api=self.config.wheel_api,
            index=self.config.wheel_index,
            vendor_id=self.config.vendor_id,
            product_id=self.config.product_id,
            name=self.config.wheel_name,
        )
        if match is None:
            return
        self.poller.api = match.get("api") or self.config.wheel_api
        self.poller.index = match.get("index")
        self.config.wheel_index = match.get("index")
        self.config.wheel_api = str(match.get("api") or self.config.wheel_api)

    def _play_cue(self, kind: str, force: bool = False, max_s: Optional[float] = None) -> str:
        enabled = self.config.feedback_open if kind == "open" else self.config.feedback_close
        if not force and not enabled:
            return "disabled"
        if self.feedback is None:
            return "missing"
        try:
            wav = self.feedback.wav(kind)
        except Exception:
            self.failures += 1
            logger.exception("radio feedback failed")
            return "error"
        if not wav:
            return "missing"
        try:
            if self.arbiter is not None:
                return self.arbiter.play_effect(wav, max_s=max_s)
            if self.player is None:
                cue_player = getattr(self, "cue_player", None)
                if cue_player is None:
                    return "unavailable"

                def _run() -> None:
                    try:
                        cue_player.play(wav)
                    except Exception:
                        self.failures += 1
                        logger.exception("radio cue playback failed")

                threading.Thread(target=_run, name="talkback-cue", daemon=True).start()
                return "played"
            state = self.player.play(wav)
            return "played" if state == "played" else state
        except Exception:
            self.failures += 1
            logger.exception("radio feedback playback failed")
            return "error"

    def _set_mic(self, state: str, *, overwrite: bool = False) -> None:
        with self._state_lock:
            if self.mic_state == "recording" and not overwrite:
                return
            self.mic_state = state

    def _release_mic(self) -> None:
        with self._state_lock:
            if self.mic_state in ("processing", "responding"):
                self.mic_state = "closed"

    def _conversation_version(self) -> str:
        from telemetry.voice_talkback.versioning import load_conversation_version, normalize_version

        reader = self.version_reader
        try:
            raw = reader() if reader is not None else load_conversation_version()
        except Exception:
            logger.warning("conversation version was not read")
            return "v1"
        return normalize_version(raw)

    def _begin_turn(self, *, typed: bool) -> dict[str, str]:
        import uuid

        if typed:
            source = "typed"
        elif self.config.wheel_button:
            source = "wheel_ptt"
        else:
            source = "keyboard_ptt"
        return {"version": self._conversation_version(), "turn_id": uuid.uuid4().hex, "source": source}

    def _observe(self, payload: dict[str, Any], spoken: Any, turn: dict[str, str], reason: Optional[str] = None) -> dict[str, Any]:
        block: dict[str, Any] = {}
        if spoken is not None:
            details = getattr(spoken, "details", None) or {}
            if isinstance(details, dict):
                stored = details.get("conversation")
                if isinstance(stored, dict):
                    block = stored
        payload["conversation_version"] = block.get("version") or turn["version"]
        payload["turn_id"] = block.get("turn_id") or turn["turn_id"]
        payload["input_source"] = block.get("input_source") or turn["source"]
        payload["entry_point"] = block.get("entry_point")
        grounded = block.get("grounded_sources")
        payload["grounded_sources"] = list(grounded) if grounded is not None else list(payload.get("sources") or [])
        payload["fallback_reason"] = reason or block.get("fallback_reason")
        payload["recognized_text"] = payload.get("transcript") or payload.get("driver") or ""
        delivery = block.get("delivery") if isinstance(block.get("delivery"), dict) else None
        if delivery:
            payload["delivery"] = {
                "kind": delivery.get("kind"),
                "source": delivery.get("source"),
                "priority": delivery.get("priority"),
                "event_id": delivery.get("event_id"),
                "solicited": True,
            }
        return payload

    def status(self) -> dict[str, Any]:
        assets = self.feedback.status() if self.feedback is not None else {"open": {"present": False}, "close": {"present": False}}
        return {
            "service": "online",
            "conversation_version": self._conversation_version(),
            "mic_state": self.mic_state,
            "mode": self.machine.mode,
            "wheel_connected": self.wheel_connected if self.config.wheel_button else None,
            "ptt_key": self.config.ptt_key,
            "wheel_button": self.config.wheel_button,
            "wheel_name": self.config.wheel_name,
            "wheel_api": self.config.wheel_api,
            "wheel_index": self.config.wheel_index,
            "vendor_id": self.config.vendor_id,
            "product_id": self.config.product_id,
            "feedback_open": self.config.feedback_open,
            "feedback_close": self.config.feedback_close,
            "record_timeout_s": self.config.record_timeout_s,
            "registration": self.registration.public(),
            "assets": assets,
            "pending": self._pending_config is not None,
            "audio": self.arbiter.ownership() if self.arbiter is not None else {"owner": "idle", "held_s": None, "critical": False},
            "devices": self.devices(),
        }

    def devices(self) -> list[dict[str, Any]]:
        cleaned = []
        for device in self._devices:
            cleaned.append({key: value for key, value in device.items() if key != "mask"})
        return cleaned

    def registration_status(self) -> dict[str, Any]:
        return self.registration.public()

    def begin_registration(self, timeout_s: float = 15.0) -> dict[str, Any]:
        if self.mic_state != "closed":
            return {"ok": False, "error": "recording_active"}
        if self.poller is None or self.capture is None:
            return {"ok": False, "error": "service_offline"}
        try:
            devices = self.controller_reader()
        except Exception:
            logger.exception("controller discovery failed")
            return {"ok": False, "error": "discovery_failed"}
        self._devices = devices
        self._device_at = time.monotonic()
        if not devices:
            return {"ok": False, "error": "no_wheel"}
        with self._radio_lock:
            self.registration.start(devices, timeout_s, time.monotonic())
            public = self.registration.public()
        return {"ok": True, **public}

    def cancel_registration(self) -> dict[str, Any]:
        with self._radio_lock:
            self.registration.cancel()
            return self.registration.public()

    def finish_registration(self) -> dict[str, Any]:
        with self._radio_lock:
            if self.registration.state != "detected":
                return {"ok": False, "error": "nothing_to_confirm", **self.registration.public()}
            self.registration.cancel()
            return {"ok": True, **self.registration.public()}

    def reload_profile(self) -> dict[str, Any]:
        from telemetry.voice_talkback.profile_radio import apply_profile

        cfg = load_config()
        apply_profile(cfg)
        if self.mic_state == "recording":
            self._pending_config = cfg
            return {"applied": False, "pending": True, "mic_state": self.mic_state}
        self._install(cfg)
        return {"applied": True, "pending": False, "mic_state": self.mic_state}

    def preview(self, kind: str) -> dict[str, Any]:
        if self.mic_state == "recording":
            return {"ok": False, "error": "recording_active", "playback": "busy"}
        playback = self._play_cue(kind, force=True)
        return {"ok": playback == "played", "playback": playback, "error": None if playback == "played" else playback}

    def _install(self, cfg: TalkbackConfig) -> None:
        self.config = cfg
        self.machine.mode = cfg.mode if cfg.mode in ("hold", "toggle") else "hold"
        self.machine.timeout_s = cfg.record_timeout_s
        self.machine.debounce_s = cfg.debounce_s
        if self.poller is not None:
            self.poller.api = cfg.wheel_api
            self.poller.index = cfg.wheel_index if cfg.wheel_button else None
        self._wheel_loss_logged = False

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
                ident = str(message.get("event_id") or message.get("emitted_utc") or "")
                if not ident or ident in self._seen:
                    continue
                self._seen.add(ident)
                if not self._unsolicited_urgent(message):
                    continue
                if self._v2_live():
                    self._v2_preempt_talkback()
                    self.gate.bump()
                    if self.player is not None:
                        self.player.stop()
                    continue
                wav = None
                play_here = False
                if self.config.play_critical and self.synthesizer is not None and message.get("clips"):
                    from telemetry.voice_talkback.audio_bus import claim_event, logical_key

                    ticket = claim_event(
                        ident,
                        logical_key(message),
                        "talkback",
                        producer="talkback",
                        renderer="recorded-clips",
                    )
                    claim_token = str(ticket.get("claim_token") or "")
                    play_here = bool(ticket.get("granted"))
                    if play_here:
                        from telemetry.voice_talkback.audio_bus import event_claim_owned

                        play_here = event_claim_owned(ident, "talkback", claim_token=claim_token)
                    if play_here:
                        try:
                            wav = self.synthesizer._clips(message.get("clips"))
                        except Exception:
                            logger.warning("critical radio clip could not be rendered")
                            wav = None
                        if not event_claim_owned(ident, "talkback", claim_token=claim_token):
                            wav = None
                            play_here = False
                    else:
                        logger.info("critical radio already owned elsewhere: %s", ticket.get("reason"))
                if self.arbiter is not None:
                    # Stop talkback so it cannot talk over a BOX call. Play the
                    # clip only when this process won the event, otherwise the
                    # browser and this process say it twice.
                    self.arbiter.preempt(wav if play_here else None)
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
            if not isinstance(message, dict):
                continue
            if message.get("emitted_utc"):
                self._seen.add(str(message["emitted_utc"]))
            if message.get("event_id"):
                self._seen.add(str(message["event_id"]))

    def _answer_audio(self, pcm: bytes, turn_id: Optional[str] = None) -> dict[str, Any]:
        self._set_mic("processing")
        try:
            return self._answer_audio_body(pcm, turn_id=turn_id)
        finally:
            self._release_mic()

    def _answer_audio_body(self, pcm: bytes, turn_id: Optional[str] = None) -> dict[str, Any]:
        if self._v2_live():
            return self._v2_ask_pcm(pcm, turn_id=turn_id)
        turn = self._begin_turn(typed=False)
        if turn_id:
            turn["turn_id"] = str(turn_id)
        turn["turn_id"] = self._same_utterance(pcm, turn["turn_id"])
        if self._reply_claimed(turn["turn_id"]):
            return self._duplicate_turn(turn, "")
        ctx = self._context()
        self._note_session(getattr(ctx, "session_uid", None))
        token = Token(self.gate.read(), getattr(ctx, "session_uid", None), self.gate)
        if len(pcm) < int(self.config.sample_rate * self.config.min_record_s * 2):
            logger.info("push-to-talk recording was too short to send")
            payload = self._result("", "UNKNOWN_INTENT", None, "skipped", time.perf_counter(), 0, 0, 0, None)
            payload["reason"] = "empty"
            payload["fallback"] = True
            self._observe(payload, None, turn, "empty")
            self._write_log(payload)
            return payload
        level = pcm_rms(pcm)
        logger.info("microphone rms=%.1f peak=%s bytes=%s", level, pcm_peak(pcm), len(pcm))
        if level < self.config.silence_rms:
            logger.info("push-to-talk recording was silence; not sent to speech recognition")
            payload = self._result("", "UNKNOWN_INTENT", None, "skipped", time.perf_counter(), 0, 0, 0, None)
            payload["reason"] = "silence"
            payload["fallback"] = True
            self._observe(payload, None, turn, "silence")
            self._write_log(payload)
            return payload
        if self.config.keep_audio:
            self._keep(pcm)
        if self.recognizer is None:
            return self._speak_fixed("Say again.", "no_speech_engine", token, turn)
        try:
            transcript = self.recognizer.transcribe(pcm, self.config.sample_rate)
        except TimeoutError:
            self.failures += 1
            return self._speak_fixed("Say again.", "stt_timeout", token, turn)
        except Exception:
            self.failures += 1
            logger.exception("speech recognition failed")
            return self._speak_fixed("Say again.", "stt_failed", token, turn)
        if not transcript.accepted:
            return self._speak_fixed("Say again.", transcript.reason or "rejected", token, turn)
        return self._answer_text(transcript.text, token, transcript, turn)

    def _answer_text(
        self,
        text: str,
        token: Token,
        transcript: Optional[Transcript],
        turn: Optional[dict[str, str]] = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        intent_started = time.perf_counter()
        if turn is None:
            turn = self._begin_turn(typed=transcript is None)
        if not self._reserve_reply(turn["turn_id"]):
            return self._duplicate_turn(turn, text)
        ctx = self._context()
        if not token.alive(getattr(ctx, "session_uid", None)):
            payload = self._result(text, "UNKNOWN_INTENT", None, "stale", started, 0.0, 0.0, 0.0, transcript)
            self._observe(payload, None, turn, "stale")
            payload["session_uid"] = getattr(ctx, "session_uid", None)
            self._write_log(payload)
            return payload
        query_started = time.perf_counter()
        intent = "UNKNOWN_INTENT"
        query_error = None
        try:
            previous = self._dialogue
            try:
                from telemetry.voice_talkback.dialogue_state import load_dialogue

                stored = load_dialogue(getattr(ctx, "session_uid", None), path=self.dialogue_path)
                if stored is not None:
                    previous = stored
            except Exception:
                logger.warning("dialogue state was not read")
            from telemetry.voice_talkback.dispatch import answer_driver_request

            spoken = answer_driver_request(
                text,
                ctx,
                previous=previous,
                llm=getattr(self, "interpreter", None),
                version=turn["version"],
                source=turn["source"],
                turn_id=turn["turn_id"],
            )
            intent = spoken.intent
            intent_s = time.perf_counter() - intent_started
            info = (spoken.details or {}).get("understanding") or {}
            from telemetry.voice_talkback.understand import Understanding

            self._dialogue = Understanding(
                str(info.get("intent") or spoken.intent),
                lap=info.get("lap"),
                compound=info.get("compound"),
                follow_up=bool(info.get("follow_up")),
                source=str(info.get("source") or "rules"),
                pit_now=bool(info.get("pit_now")),
                extend_laps=info.get("extend_laps"),
                two_stop=bool(info.get("two_stop")),
            )
            try:
                from telemetry.voice_talkback.dialogue_state import save_dialogue

                save_dialogue(
                    getattr(ctx, "session_uid", None),
                    self._dialogue,
                    path=self.dialogue_path,
                    turn_id=turn["turn_id"],
                )
            except Exception:
                logger.warning("dialogue state was not saved")
        except Exception:
            self.failures += 1
            logger.exception("telemetry query failed")
            spoken = Answer("Stand by. Say that again.", intent, ["error"], "unavailable")
            query_error = "query_error"
            intent_s = time.perf_counter() - intent_started
        query_s = time.perf_counter() - query_started
        ctx = self._context()
        if not token.alive(getattr(ctx, "session_uid", None)):
            payload = self._result(text, intent, spoken, "stale", started, intent_s, query_s, 0.0, transcript)
            self._observe(payload, spoken, turn, query_error or "stale")
            payload["session_uid"] = getattr(ctx, "session_uid", None)
            self._write_log(payload)
            return payload
        audio = None
        tts_s = 0.0
        if self.mic_state == "processing":
            self._set_mic("responding")
        blocked = self._speakers_blocked()
        if self.synthesizer is not None and not blocked:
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
            self._observe(payload, spoken, turn, query_error or "stale")
            payload["session_uid"] = getattr(ctx, "session_uid", None)
            payload["live_lap"] = getattr(ctx, "live_lap", None)
            self._write_log(payload)
            return payload
        playback = "no_audio"
        if blocked or self._speakers_blocked():
            playback = "deferred"
        elif self.arbiter is not None:
            try:
                playback = self.arbiter.play(audio, token, getattr(ctx, "session_uid", None))
            except Exception:
                self.failures += 1
                logger.exception("audio playback failed")
                playback = "error"
        if playback == "played":
            self.last_spoken = spoken.text
        payload = self._result(text, intent, spoken, playback, started, intent_s, query_s, tts_s, transcript)
        payload["session_uid"] = getattr(ctx, "session_uid", None)
        payload["live_lap"] = getattr(ctx, "live_lap", None)
        self._observe(payload, spoken, turn, query_error)
        self._write_log(payload)
        event_id = self._publish_turn(
            text,
            spoken.text,
            playback,
            ctx,
            "voice" if transcript is not None else "typed",
            turn,
            spoken,
        )
        if event_id:
            payload["event_id"] = event_id
            payload["speak"] = False
            payload["playback"] = {
                "played": "played",
                "interrupted": "interrupted",
                "deferred": "queued",
                "stale": "skipped",
                "error": "failed",
                "no_audio": "skipped",
            }.get(playback, playback)
        return payload

    def _publish_turn(
        self,
        question: str,
        reply: str,
        playback: str,
        ctx: Any,
        source: str,
        turn: Optional[dict[str, str]] = None,
        spoken: Any = None,
    ) -> Optional[str]:
        if not self.publish_turns or not str(question or "").strip():
            return None
        shown = {
            "played": "played",
            "interrupted": "interrupted",
            "deferred": "queued",
            "stale": "skipped",
            "error": "failed",
            "no_audio": "skipped",
        }.get(playback, "shown")
        try:
            import uuid

            from telemetry.live_message_feed import publish_live_message

            block: dict[str, Any] = {}
            if spoken is not None:
                details = getattr(spoken, "details", None) or {}
                if isinstance(details, dict) and isinstance(details.get("conversation"), dict):
                    block = details["conversation"]
            from telemetry.voice_talkback.dispatch import talkback_delivery

            turn_id = (turn or {}).get("turn_id") or uuid.uuid4().hex
            stored = block.get("delivery") if isinstance(block.get("delivery"), dict) else {}
            meta = talkback_delivery(
                source=str(stored.get("source") or block.get("input_source") or (turn or {}).get("source") or source),
                turn_id=str(stored.get("turn_id") or turn_id),
                text=reply,
                session_uid=getattr(ctx, "session_uid", None),
                lap=getattr(ctx, "completed_lap", None),
            )
            try:
                priority = int(stored.get("priority") if stored.get("priority") is not None else meta["priority"])
            except (TypeError, ValueError):
                priority = int(meta["priority"])
            if priority >= 40:
                priority = 20
            event_id = str(stored.get("event_id") or meta["event_id"])
            publish_live_message(
                lap_number=int(getattr(ctx, "completed_lap", 0) or 0),
                live_lap=getattr(ctx, "live_lap", None),
                text=reply,
                session_uid=getattr(ctx, "session_uid", None),
                kind=str(stored.get("kind") or meta["kind"]),
                speak=False,
                source=str(meta["source"]),
                playback=shown,
                event_id=event_id,
                turn_id=str(meta["turn_id"]),
                priority=priority,
                importance=1,
                path=self.feed_path,
                lines=[
                    {"who": "driver", "text": question},
                    {"who": "engineer", "text": reply},
                ],
                context={
                    "conversation_version": block.get("version") or (turn or {}).get("version"),
                    "turn_id": str(meta["turn_id"]),
                    "input_source": block.get("input_source") or (turn or {}).get("source"),
                    "entry_point": block.get("entry_point"),
                    "solicited": True,
                    "radio_delivery_id": meta.get("radio_delivery_id"),
                    "priority": priority,
                },
            )
            return event_id
        except Exception:
            logger.warning("team radio turn was not published")
            return None

    def _speak_fixed(
        self,
        text: str,
        reason: str,
        token: Optional[Token] = None,
        turn: Optional[dict[str, str]] = None,
    ) -> dict[str, Any]:
        ctx = self._context()
        if turn is None:
            turn = self._begin_turn(typed=False)
        if not self._reserve_reply(turn["turn_id"]):
            return self._duplicate_turn(turn, "")
        if token is None:
            token = Token(self.gate.read(), getattr(ctx, "session_uid", None), self.gate)
        spoken = Answer(text, "UNKNOWN_INTENT", [reason], "unavailable")
        playback = "no_audio"
        if self._speakers_blocked():
            playback = "deferred"
        elif self.synthesizer is not None and self.arbiter is not None and token.alive(getattr(ctx, "session_uid", None)):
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
            "session_uid": getattr(ctx, "session_uid", None),
        }
        self._observe(payload, None, turn, reason)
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
            "session_uid": getattr(spoken, "session_uid", None),
            "live_lap": None if spoken is None else (spoken.details or {}).get("live_lap"),
            "understanding": None if spoken is None else (spoken.details or {}).get("understanding"),
            "counterfactual": None if spoken is None else (spoken.details or {}).get("counterfactual"),
            "fallback": None if spoken is None else spoken.authority == "unavailable",
        }

    def _reserve_reply(self, turn_id: str) -> bool:
        """One spoken reply per turn id. A repeated PTT or STT event loses."""
        ident = str(turn_id or "").strip()
        if not ident:
            return True
        with self._state_lock:
            now = time.monotonic()
            stale = [key for key, stamp in self._reply_claims.items() if now - stamp > 3600]
            for key in stale:
                self._reply_claims.pop(key, None)
            if ident in self._reply_claims:
                return False
            self._reply_claims[ident] = now
            return True

    def _reply_claimed(self, turn_id: str) -> bool:
        ident = str(turn_id or "").strip()
        if not ident:
            return False
        with self._state_lock:
            return ident in self._reply_claims

    def _same_utterance(self, pcm: bytes, turn_id: str) -> str:
        """Map a repeated recording of the same audio onto the first turn id."""
        from telemetry.radio_delivery import DEDUPE_WINDOW_S

        digest = hashlib.sha256(pcm).hexdigest()[:24]
        with self._state_lock:
            now = time.monotonic()
            prior = self._audio_turns.get(digest)
            if prior is not None and now - prior[1] <= DEDUPE_WINDOW_S:
                return prior[0]
            self._audio_turns[digest] = (turn_id, now)
            expired = [key for key, item in self._audio_turns.items() if now - item[1] > DEDUPE_WINDOW_S]
            for key in expired:
                self._audio_turns.pop(key, None)
            return turn_id

    def _duplicate_turn(self, turn: dict[str, str], driver: str) -> dict[str, Any]:
        payload = {
            "driver": driver,
            "text": None,
            "intent": "UNKNOWN_INTENT",
            "authority": "unavailable",
            "sources": ["duplicate_turn"],
            "experimental": False,
            "playback": "duplicate",
            "reason": "duplicate_turn",
            "speak": False,
            "latencies": {},
            "session_uid": None,
        }
        self._observe(payload, None, turn, "duplicate_turn")
        self._write_log(payload)
        return payload

    def _speakers_blocked(self, *, default_bus: bool = False) -> bool:
        """True while a priority-40 call owns the output. Talkback must not stop it."""
        from telemetry.voice_talkback.arbiter import CRITICAL

        if self.arbiter is not None and self.arbiter.critical:
            return True
        path = None
        if self.arbiter is not None and self.arbiter.bus_path is not None:
            path = self.arbiter.bus_path
        elif default_bus:
            from telemetry.voice_talkback.audio_bus import bus_path

            path = bus_path()
        if path is None:
            return False
        try:
            from telemetry.voice_talkback.audio_bus import snapshot

            owner = snapshot(path=path)
            return int(owner.get("priority") or 0) >= CRITICAL
        except (TypeError, ValueError):
            return False

    def _unsolicited_urgent(self, message: dict) -> bool:
        """Automatic BOX, safety-car, and damage calls. A talkback row is not one of these."""
        if not isinstance(message, dict) or message.get("speak") is False:
            return False
        if str(message.get("kind") or "") == "talkback":
            return False
        source = str(message.get("source") or "automatic")
        if source in ("typed", "keyboard_ptt", "wheel_ptt", "voice"):
            return False
        if is_critical_message(message):
            return True
        try:
            from telemetry.radio_delivery import playback_priority
            from telemetry.voice_talkback.arbiter import CRITICAL

            return int(playback_priority(message)) >= CRITICAL
        except (TypeError, ValueError):
            return False

    def _v2_live(self) -> bool:
        flag = getattr(self, "engineer_v2_live", None)
        if flag is not None:
            return bool(flag)
        from telemetry.engineer_v2.turn import v2_live_enabled

        return v2_live_enabled()

    def _v2_origin(self) -> str:
        explicit = (os.getenv("F1_ENGINEER_V2_API_ORIGIN") or "").strip().rstrip("/")
        if explicit:
            return explicit
        raw = str(getattr(self.config, "telemetry_url", "") or "")
        parts = urllib.parse.urlsplit(raw)
        if parts.scheme and parts.netloc:
            return f"{parts.scheme}://{parts.netloc}"
        return "http://127.0.0.1:8000"

    def _v2_signal_ptt(self, down: bool) -> None:
        """Tell the API process the button state. This process does not hold the arbiter."""
        poster = getattr(self, "v2_ptt_poster", None)
        if poster is not None:
            try:
                poster(bool(down))
            except Exception:
                logger.warning("v2 push-to-talk signal failed")
            return
        url = self._v2_origin() + "/api/race-engineer/ptt"
        payload = json.dumps({"down": bool(down)}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=0.4) as resp:
                resp.read()
        except Exception:
            logger.info("v2 push-to-talk signal was not delivered")

    def _v2_forward_talk(self, text: str, timing: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        cleaned = " ".join(str(text or "").split())
        poster = getattr(self, "v2_talk_poster", None)
        talk_started = time.perf_counter()
        body: Any = None
        self._talkback_in_flight = True
        try:
            if poster is not None:
                try:
                    body = poster(cleaned)
                except Exception:
                    logger.warning("v2 talk forward failed")
                    body = None
            else:
                body = self._v2_http_talk(cleaned, timing=timing)
        finally:
            self._talkback_in_flight = False
        talk_wall_ms = round((time.perf_counter() - talk_started) * 1000.0, 2)
        if isinstance(body, dict):
            body.setdefault("timing", dict(timing) if timing else {})
            if isinstance(body.get("timing"), dict):
                body["timing"]["talk_wall_ms"] = talk_wall_ms
        if not isinstance(body, dict):
            body = {}
        payload = dict(body)
        payload["speak"] = False
        payload.setdefault("text", "")
        payload.setdefault("voice", "text")
        payload.setdefault("question", cleaned)
        self._write_log(payload)
        return payload

    def _v2_talk_timeout_s(self) -> float:
        """Client wait for /talk. A turn may spend the LLM cap plus TTS."""
        raw = (os.getenv("F1_ENGINEER_V2_TALK_TIMEOUT_S") or "").strip()
        if not raw:
            return 13.0
        try:
            value = float(raw)
        except ValueError:
            return 13.0
        return value if value > 0 else 13.0

    def _v2_preempt_talkback(self) -> None:
        """Mark a still-speakable V2 line interrupted on the shared feed.

        The API owns the turn, so this process has no LiveTurn to call.
        ``/api/radio/speak`` reads the same feed and refuses an interrupted id.
        """
        from telemetry.live_message_feed import read_live_messages, update_playback

        try:
            feed = read_live_messages(self.feed_path)
        except Exception:
            logger.exception("v2 preemption could not read the live feed")
            return
        messages = feed.get("messages") if isinstance(feed, dict) else None
        if not isinstance(messages, list):
            return
        for row in messages:
            if not isinstance(row, dict):
                continue
            if str(row.get("kind") or "") not in {"talkback", "talkback_ack"}:
                continue
            if row.get("speak") is False:
                continue
            playback = str(row.get("playback") or "")
            if playback in {"interrupted", "played", "skipped"}:
                continue
            event_id = str(row.get("event_id") or "")
            if not event_id:
                continue
            update_playback(event_id, "interrupted", path=self.feed_path)

    def _v2_http_talk(self, text: str, timing: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        url = (os.getenv("F1_ENGINEER_V2_TALK_URL") or "").strip() or (self._v2_origin() + "/api/race-engineer/talk")
        body_obj: dict[str, Any] = {"text": text}
        if timing:
            body_obj["timing"] = timing
        payload = json.dumps(body_obj).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._v2_talk_timeout_s()) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception:
            logger.warning("v2 talk endpoint was not reached")
            return {"text": "", "reason": "talk_unreachable", "playback": "skipped"}
        return data if isinstance(data, dict) else {}

    def _v2_transcribe(self, pcm: bytes) -> Optional[str]:
        recognizer = self.recognizer
        if recognizer is None or not pcm:
            return None
        try:
            transcript = recognizer.transcribe(pcm, self.config.sample_rate)
        except Exception:
            logger.info("speech recognition failed")
            return None
        if transcript is None or not getattr(transcript, "accepted", False):
            return None
        text = " ".join(str(getattr(transcript, "text", "") or "").split())
        return text or None

    def _v2_ask_text(self, text: str) -> dict[str, Any]:
        return self._v2_forward_talk(text)

    def _v2_ask_pcm(self, pcm: bytes, turn_id: Optional[str] = None) -> dict[str, Any]:
        timing: dict[str, Any] = {}
        end_ms = None
        if turn_id and hasattr(self, "_v2_speech_end_ms_by_turn"):
            end_ms = self._v2_speech_end_ms_by_turn.pop(str(turn_id), None)
        if isinstance(end_ms, (int, float)):
            timing["speech_end_unix_ms"] = float(end_ms)
        stt_started = time.perf_counter()
        text = self._v2_transcribe(pcm)
        timing["stt_ms"] = round((time.perf_counter() - stt_started) * 1000.0, 2)
        if not text:
            payload = {
                "text": "",
                "speak": False,
                "voice": "text",
                "playback": "skipped",
                "reason": "timeout",
                "question": "",
            }
            self._write_log(payload)
            return payload
        return self._v2_forward_talk(text, timing=timing)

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
            logger.info("session changed; resetting dialogue for the new race")
            try:
                from telemetry.voice_talkback.audio_bus import reset_playback_claims

                reset_playback_claims(session_uid=key)
            except Exception:
                logger.warning("playback claims were not reset for the new session")
            self.gate.bump()
            self._dialogue = None
            try:
                from telemetry.voice_talkback.dialogue_state import save_dialogue

                save_dialogue(None, None, path=self.dialogue_path)
            except Exception:
                logger.warning("dialogue state was not cleared")
            if self.player is not None and not self._speakers_blocked(default_bus=True):
                self.player.stop()
            self.last_spoken = None
            if not getattr(self, "_talkback_in_flight", False):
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
        from telemetry.voice_talkback.turn_log import append_turn

        append_turn(payload, self.log_path)


def _get_json(url: str, timeout: float) -> dict[str, Any]:
    from telemetry.tls import context as tls_context

    with urllib.request.urlopen(url, timeout=timeout, context=tls_context()) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    return payload if isinstance(payload, dict) else {}
