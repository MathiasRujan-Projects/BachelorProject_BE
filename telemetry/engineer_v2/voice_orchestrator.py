"""The only component that starts V2 sound.

A conversational reply is a row on the live message feed. The browser plays
that row through the existing radio claim and ``/api/radio/speak``. This
module does not call winsound and does not open a Realtime ``alloy`` session.

A priority-40 claim replaces the speaker generation immediately so
``GET /api/radio/owner`` shows the preemption. The talkback event that was
cut is marked interrupted and is not played again.
"""
from __future__ import annotations

import logging
import os
import time
import uuid
from dataclasses import dataclass
from typing import Any, Optional

from telemetry.engineer_v2.arbiter import ArbiterDecision, RadioArbiter
from telemetry.engineer_v2.contract import (
    AUDIO_DYNAMIC,
    AUDIO_NONE,
    AUDIO_RECORDED,
    PRIORITY_CONVERSATION,
    PRIORITY_CRITICAL,
    Utterance,
    make_logical_key,
)
from telemetry.engineer_v2.intro import IntroState, PreRaceIntro
from telemetry.radio_delivery import library_voice_id, playback_priority, voice_decision

logger = logging.getLogger("telemetry.engineer_v2.voice_orchestrator")

TTS_CAP_S = 6.0
TTS_DEFAULT_S = 6.0
TALKBACK_STREAM_LATENCY = 3
SPEAK_MAX_AGE_S = 120.0
SPEAKER_OWNER = "engineer_v2"
# Holding line is ``talkback_ack`` (prerecorded copy) at priority 20 — same feed as talkback.
# The current page ignores it at priority 20 until that kind is added there.
FEED_KINDS = frozenset({"lap_radio", "damage", "track", "talkback"})
ACK_KIND = "talkback_ack"
REALTIME_DISABLED_STATUS = 410
REALTIME_DISABLED_DETAIL = "Realtime voice is disabled while engineer v2 live is on"


def v2_live_enabled() -> bool:
    return (os.getenv("F1_ENGINEER_V2_LIVE") or "").strip().lower() in {"1", "true", "yes", "on"}


def realtime_disabled() -> Optional[tuple[int, str]]:
    """Block the second voice while V2 live owns playback. None keeps the current route."""
    if v2_live_enabled():
        return REALTIME_DISABLED_STATUS, REALTIME_DISABLED_DETAIL
    return None


def feed_kind(kind: str, *, priority: int = 0) -> str:
    """Map a playback label onto a kind the page actually plays.

    A priority-40 line is ``track`` unless the caller already named
    ``lap_radio``, ``damage``, or ``track``. Conversational rows stay ``talkback``.
    """
    name = str(kind or "").strip()
    if name == "critical":
        return "track"
    if name == ACK_KIND or name in FEED_KINDS:
        return name
    if int(priority or 0) >= PRIORITY_CRITICAL:
        return "track"
    return "talkback"


def speak_block_reason(event_id: str, *, path: Any = None, now: Any = None) -> Optional[str]:
    """Refuse speech for an interrupted or stale feed row.

    An unknown id is left alone so callers that are not on the feed still render.
    ``interrupted`` wins over age. A row older than two minutes is ``stale``.
    """
    ident = str(event_id or "").strip()
    if not ident or ident == "speak":
        return None
    from datetime import datetime, timezone

    from telemetry.live_message_feed import read_live_messages

    try:
        feed = read_live_messages(path)
    except Exception:
        return None
    row = None
    for item in feed.get("messages") or []:
        if isinstance(item, dict) and str(item.get("event_id") or "") == ident:
            row = item
            break
    if row is None:
        return None
    if str(row.get("playback") or "") == "interrupted":
        return "interrupted"
    moment = now or datetime.now(timezone.utc)
    age = _row_age_s(str(row.get("emitted_utc") or ""), moment)
    if age is None or age > SPEAK_MAX_AGE_S:
        return "stale"
    return None


def _row_age_s(stamp: str, now: Any) -> Optional[float]:
    from datetime import datetime, timezone

    text = str(stamp or "").strip()
    if not text:
        return None
    text = text.replace(" UTC", "").replace("Z", "")
    parsed = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            parsed = datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
            break
        except ValueError:
            continue
    if parsed is None:
        return None
    current = now if getattr(now, "tzinfo", None) else now.replace(tzinfo=timezone.utc)
    return (current - parsed).total_seconds()


def ack_delay_s() -> float:
    """How long to wait after STT final before queuing a holding clip.

    Default is 1.5 s so quick answers skip the ack. Set ``F1_TALKBACK_ACK_S=0``
    for immediate ack (A/B only).
    """
    raw = (os.getenv("F1_TALKBACK_ACK_S") or "").strip()
    if not raw:
        return 1.5
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 1.5
    if value < 0:
        return 0.0
    return value


def ack_skip_if_answer_within_s() -> float:
    """Drop a queued holding ack when the answer audio is ready within this window."""
    raw = (os.getenv("F1_TALKBACK_ACK_SKIP_S") or "").strip()
    if not raw:
        return 1.2
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 1.2
    return max(0.0, value)


def talkback_synth_cap_s() -> float:
    """Talkback speech cap. ``F1_TALKBACK_SYNTH_CAP_S`` overrides the 6 second default."""
    raw = (os.getenv("F1_TALKBACK_SYNTH_CAP_S") or "").strip()
    if not raw:
        return TTS_CAP_S
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return TTS_CAP_S
    if value <= 0:
        return TTS_CAP_S
    return value


def talkback_tts_model() -> str:
    """Talkback model only. The voice id stays the library voice.

    ``F1_TALKBACK_TTS_MODEL`` (for example ``eleven_flash_v2_5``) overrides the
    library model. Unset, talkback uses ``ELEVENLABS_MODEL_ID`` or ``eleven_v4``.
    """
    override = (os.getenv("F1_TALKBACK_TTS_MODEL") or "").strip()
    if override:
        return override
    return (os.getenv("ELEVENLABS_MODEL_ID") or "eleven_v4").strip()


def talkback_tts_first_sentence() -> bool:
    """When true, synthesise the first radio sentence before the remainder (talkback only)."""
    return (os.getenv("F1_TALKBACK_TTS_FIRST_SENTENCE") or "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def render_timeout_s(kind: str = "", priority: Any = None, dynamic: bool = False) -> float:
    """Talkback uses the configurable cap. Other speech keeps the 6 second synthesizer cap."""
    if str(kind or "") == "talkback":
        return talkback_synth_cap_s()
    try:
        pri = int(priority)
    except (TypeError, ValueError):
        pri = None
    if dynamic and pri == PRIORITY_CONVERSATION:
        return talkback_synth_cap_s()
    return TTS_DEFAULT_S


def credential_status() -> dict[str, bool]:
    """Booleans only. Key and voice-id strings are not returned."""
    openai = bool((os.getenv("OPENAI_API_KEY") or os.getenv("OPEN_AI_API_KEY") or "").strip())
    eleven = bool((os.getenv("ELEVENLABS_API_KEY") or "").strip())
    voice = bool((os.getenv("ELEVENLABS_VOICE_ID") or "").strip())
    return {
        "openai_key_configured": openai,
        "elevenlabs_key_configured": eleven,
        "voice_id_configured": voice,
        "engineer_v2_live": v2_live_enabled(),
    }


def _secret_values() -> list[str]:
    found: list[str] = []
    for name in ("OPENAI_API_KEY", "OPEN_AI_API_KEY", "ELEVENLABS_API_KEY"):
        raw = (os.getenv(name) or "").strip()
        if len(raw) >= 8:
            found.append(raw)
    return found


def scrub_log_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Drop secrets, audio bytes, and key-like names before a delivery log write."""
    secrets = _secret_values()
    drop = {
        "api_key",
        "authorization",
        "xi-api-key",
        "key",
        "openai_api_key",
        "elevenlabs_api_key",
        "pcm",
        "wav",
        "audio_bytes",
        "sdp",
        "secret",
        "password",
    }
    clean: dict[str, Any] = {}
    for key, value in fields.items():
        name = str(key)
        low = name.lower()
        if low in drop or low.endswith("_key") or low.endswith("_secret") or isinstance(value, (bytes, bytearray)):
            continue
        if isinstance(value, str):
            for secret in secrets:
                value = value.replace(secret, "[redacted]")
        clean[name] = value
    return clean


def render_dynamic(
    text: str,
    style: str = "calm",
    timeout_s: Optional[float] = None,
    *,
    talkback: bool = False,
    model: str = "",
) -> tuple[Optional[bytes], dict[str, Any]]:
    """Render one dynamic line. Uses the measured synthesizer when that module is installed.

    A missing voice configuration returns no bytes and does not call the network.
    The returned record is safe to log. PCM is not part of it. Talkback may use a
    faster model and ElevenLabs latency optimization. The voice id does not change.
    """
    spoken = " ".join(str(text or "").split())
    cap = talkback_synth_cap_s() if timeout_s is None and talkback else (TTS_DEFAULT_S if timeout_s is None else timeout_s)
    chosen = model or (talkback_tts_model() if talkback else "")
    latency = TALKBACK_STREAM_LATENCY if talkback else None
    try:
        from telemetry.engineer_v2.tts_log import InstrumentedRadioSynthesizer, log_record_safe
        from telemetry.voice_talkback.synth import RadioSynthesizer

        tool = InstrumentedRadioSynthesizer(
            RadioSynthesizer(timeout_s=cap, model=chosen, optimize_streaming_latency=latency)
        )
        chunks = None
        if talkback and talkback_tts_first_sentence():
            from telemetry.engineer_v2.radio_sentence import tts_chunks

            split = tts_chunks(spoken)
            if len(split) > 1:
                chunks = split
        wav: Optional[bytes] = None
        safe: dict[str, Any] = {}
        if chunks:
            from telemetry.engineer_v2.wav_concat import concat_wav_bytes

            wav_parts: list[bytes] = []
            first_byte_ms: Optional[float] = None
            total_ms = 0.0
            total_chars = 0
            total_est = 0.0
            chunked_ok = True
            for index, chunk in enumerate(chunks):
                part = tool.synthesize_tts(chunk, style)
                record = tool.last_record
                if part is None or record is None or record.fallback:
                    chunked_ok = False
                    break
                wav_parts.append(part)
                total_ms += float(record.tts_ms)
                total_chars += int(record.tts_chars)
                total_est += float(record.est_cost_usd or 0.0)
                if index == 0:
                    first_byte_ms = float(record.tts_ms)
            if chunked_ok and len(wav_parts) == len(chunks):
                wav = concat_wav_bytes(wav_parts)
                if wav is None:
                    chunked_ok = False
            else:
                chunked_ok = False
            if chunked_ok and wav is not None:
                record = tool.last_record
                safe = log_record_safe(record) if record is not None else {}
                safe["tts_ms"] = round(total_ms, 2)
                safe["tts_chars"] = total_chars
                safe["tts_est_cost_usd"] = round(total_est, 8)
                if first_byte_ms is not None:
                    safe["tts_first_byte_ms"] = round(first_byte_ms, 2)
            else:
                wav = tool.synthesize_tts(spoken, style)
                record = tool.last_record
                safe = log_record_safe(record) if record is not None else {}
        else:
            wav = tool.synthesize_tts(spoken, style)
            record = tool.last_record
            safe = log_record_safe(record) if record is not None else {}
        if "cache_hit" not in safe and "tts_cache_hit" in safe:
            safe["cache_hit"] = safe["tts_cache_hit"]
        if talkback and wav:
            from telemetry.engineer_v2.radio_frame import frame_talkback_wav

            raw_len = len(wav)
            framed = frame_talkback_wav(wav)
            if framed:
                safe["radio_framed"] = len(framed) > raw_len
                wav = framed
        return wav, scrub_log_fields(safe)
    except ImportError:
        logger.info("tts measurement module is not installed; using the existing synthesizer")
    except Exception:
        logger.warning("measured tts render failed", exc_info=True)
        return None, {"tts_ms": 0.0, "tts_chars": len(spoken), "fallback": "tts_failed", "cache_hit": False}

    decision = voice_decision()
    chars = len(spoken)
    if not decision.get("allow_tts"):
        return None, {
            "tts_ms": 0.0,
            "tts_chars": chars,
            "tts_cache_hit": False,
            "cache_hit": False,
            "voice_id": None,
            "fallback": str(decision.get("reason") or "voice_unconfigured"),
            "tts_est_cost_usd": 0.0,
        }
    from telemetry.voice_talkback.synth import RadioSynthesizer

    started = time.perf_counter()
    wav = RadioSynthesizer(timeout_s=cap, model=chosen, optimize_streaming_latency=latency)._tts(spoken, style)
    elapsed = (time.perf_counter() - started) * 1000.0
    voice = decision.get("voice_id")
    meta = {
        "tts_ms": round(elapsed, 2),
        "tts_chars": chars,
        "tts_cache_hit": False,
        "cache_hit": False,
        "voice_id": voice if isinstance(voice, str) else None,
        "fallback": None if wav else "timeout",
        "tts_est_cost_usd": None,
    }
    if talkback and wav:
        from telemetry.engineer_v2.radio_frame import frame_talkback_wav

        raw_len = len(wav)
        framed = frame_talkback_wav(wav)
        if framed:
            meta["radio_framed"] = len(framed) > raw_len
            wav = framed
    return wav, meta


@dataclass
class PlaybackTicket:
    event_id: str
    text: str
    priority: int
    audio: str
    logical_key: str
    kind: str
    generation: Optional[str] = None
    preempted_event_id: Optional[str] = None

    def public(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "text": self.text,
            "priority": self.priority,
            "audio": self.audio,
            "logical_key": self.logical_key,
            "kind": self.kind,
            "generation": self.generation,
            "preempted_event_id": self.preempted_event_id,
        }


class VoiceOrchestrator:
    """Turn a granted utterance into one feed row, or stop that row for a critical call."""

    def __init__(
        self,
        arbiter: Optional[RadioArbiter] = None,
        player: Any = None,
        *,
        feed_path: Any = None,
        bus_path: Any = None,
        claims_path: Any = None,
        log_path: Any = None,
    ) -> None:
        self.arbiter = arbiter or RadioArbiter()
        self.player = player
        self.feed_path = feed_path
        self.bus_path = bus_path
        self.claims_path = claims_path
        self.log_path = log_path
        self.intro = PreRaceIntro()
        self.intro_state = IntroState()
        self._active_event: Optional[str] = None
        self._active_logical: str = ""
        self._preempted: set[str] = set()
        self._played: set[str] = set()
        self._acked_turns: set[str] = set()
        self._holding_ack_by_answer: dict[str, str] = {}
        self._holding_ack_suppressed: set[str] = set()

    def set_ptt(self, down: bool) -> list[dict[str, Any]]:
        """Hold non-critical lines while the driver is talking. Release drains one queued line."""
        self.arbiter.ptt_down = bool(down)
        if down:
            return []
        return self._drain_one()

    def submit(
        self,
        utterance: Utterance,
        *,
        facts: Any = None,
        question: str = "",
        source: str = "engineer_v2",
        duration_s: float = 8.0,
        fallback: Optional[str] = None,
        event_id: Optional[str] = None,
    ) -> dict[str, Any]:
        voice = library_voice_id() if utterance.audio == AUDIO_DYNAMIC else None
        decision = self.arbiter.submit(
            utterance,
            voice_id=voice,
            duration_s=duration_s,
        )
        if utterance.priority >= PRIORITY_CRITICAL:
            self.intro_state.critical_event_seen = True
        if decision.queued or not decision.granted:
            return self._idle(utterance, decision, fallback=fallback)
        if utterance.priority >= PRIORITY_CRITICAL:
            return self._start_critical(utterance, decision, fallback=fallback)
        return self._start_talkback(
            utterance,
            decision,
            facts=facts,
            question=question,
            source=source,
            fallback=fallback,
            event_id=event_id,
        )

    def preempt_feed_row(self, message: dict[str, Any]) -> dict[str, Any]:
        """A critical row is already on the feed. Bump the speaker and drop the talkback."""
        if not isinstance(message, dict) or not self._row_is_critical(message):
            return {"preempted": False, "generation": None}
        self.intro_state.critical_event_seen = True
        claim = self._claim_speaker(PRIORITY_CRITICAL, 8.0)
        preempted = self._interrupt_active()
        return {
            "preempted": preempted is not None,
            "preempted_event_id": preempted,
            "generation": claim.get("generation"),
            "priority": PRIORITY_CRITICAL,
            "played_locally": False,
        }

    def replay(self, event_id: str) -> dict[str, Any]:
        """A preempted or already played event is not started again."""
        ident = str(event_id or "")
        if not ident:
            return {"granted": False, "reason": "missing_event"}
        if ident in self._preempted:
            return {"granted": False, "reason": "preempted"}
        if ident in self._played:
            return {"granted": False, "reason": "already_played"}
        from telemetry.voice_talkback.audio_bus import claim_event

        result = claim_event(ident, "", "replay-check", path=self.claims_path)
        if result.get("granted"):
            self._finish(ident, "interrupted")
            return {"granted": False, "reason": "not_playing"}
        return {"granted": False, "reason": str(result.get("reason") or "duplicate_event")}

    def publish_holding_ack(
        self,
        *,
        answer_event_id: str,
        clip: dict[str, Any],
        facts: Any = None,
        question: str = "",
    ) -> Optional[str]:
        """One prerecorded holding line for this turn. A second call does nothing.

        The row is ``talkback_ack`` at priority 20 and points at the answer
        ``event_id``. No speech is synthesized. A critical call can still cut it.
        """
        ident = str(answer_event_id or "").strip()
        text = str(clip.get("text") or "").strip()
        clips = clip.get("clips") if isinstance(clip.get("clips"), list) else []
        if not ident or not text or not clips or ident in self._acked_turns:
            return None
        from telemetry.engineer_v2.holding_ack_context import holding_ack_category

        clip_id = ""
        if clips and isinstance(clips[0], dict):
            clip_id = str(clips[0].get("message") or clips[0].get("clip_id") or "")
        category = holding_ack_category(question)
        if ident in self._holding_ack_suppressed:
            return None
        self._acked_turns.add(ident)
        event_id = "evt_" + uuid.uuid4().hex[:24]
        self._holding_ack_by_answer[ident] = event_id
        if ident in self._holding_ack_suppressed:
            self._holding_ack_by_answer.pop(ident, None)
            return None
        utterance = Utterance(
            text=text,
            priority=PRIORITY_CONVERSATION,
            audio=AUDIO_RECORDED,
            topic="talkback_ack",
            logical_key=make_logical_key(topic="talkback_ack", text=ident),
        )
        if ident in self._holding_ack_suppressed:
            self._holding_ack_by_answer.pop(ident, None)
            return None
        self._publish(
            utterance,
            event_id=event_id,
            facts=facts,
            question=question,
            source="engineer_v2",
            audio=AUDIO_RECORDED,
            speak=True,
            playback="queued",
            kind=ACK_KIND,
            clips=clips,
            extra_context={
                "holding_ack": True,
                "answer_event_id": ident,
                "holding_ack_clip_id": clip_id or None,
                "holding_ack_category": category,
                "radio_code": clip_id or None,
            },
        )
        self._active_event = event_id
        self._active_logical = utterance.logical_key
        if self.player is not None:
            self._start_player(
                PlaybackTicket(
                    event_id=event_id,
                    text=text,
                    priority=PRIORITY_CONVERSATION,
                    audio=AUDIO_RECORDED,
                    logical_key=utterance.logical_key,
                    kind=ACK_KIND,
                )
            )
        return event_id

    def suppress_holding_ack_for_answer(self, answer_event_id: str) -> bool:
        """Cancel a queued or playing holding line once the answer exists."""
        ident = str(answer_event_id or "").strip()
        if not ident:
            return False
        self._holding_ack_suppressed.add(ident)
        ack_id = self._holding_ack_by_answer.pop(ident, None)
        if not ack_id:
            return True
        if ack_id == self._active_event:
            self._active_event = None
        self._preempted.add(ack_id)
        self._stop_player(ack_id)
        self._mark_feed(ack_id, "interrupted")
        return True

    def announce(self, facts: Any, *, source: str = "engineer_v2") -> Optional[dict[str, Any]]:
        utterance = self.intro.maybe_intro(facts, self.intro_state, ptt_down=bool(self.arbiter.ptt_down))
        if utterance is None:
            return None
        return self.submit(utterance, facts=facts, source=source, duration_s=6.0)

    def _start_talkback(
        self,
        utterance: Utterance,
        decision: ArbiterDecision,
        *,
        facts: Any,
        question: str,
        source: str,
        fallback: Optional[str],
        event_id: Optional[str] = None,
    ) -> dict[str, Any]:
        event_id = event_id or ("evt_" + uuid.uuid4().hex[:24])
        allowed = self._tts_allowed()
        audio = AUDIO_DYNAMIC if allowed else AUDIO_NONE
        reasons = _reasons(fallback)
        if not allowed and "voice_unconfigured" not in reasons:
            reasons.append("voice_unconfigured")
        self._publish(
            utterance,
            event_id=event_id,
            facts=facts,
            question=question,
            source=source,
            audio=audio,
            speak=allowed,
            playback="queued" if allowed else "shown",
        )
        # The API turn has no local player. Claiming here would win the
        # first-player lock, and the browser's later claim would be
        # duplicate_event, so the answer and the intro would never play.
        # Claim only when this process is about to play the audio itself.
        previous = self._active_event
        if previous and previous not in self._preempted and previous not in self._played:
            self._played.add(previous)
            self._finish(previous, "played")
        self._active_event = event_id
        self._active_logical = utterance.logical_key
        generation = None
        holding = allowed and self.player is not None
        if holding and self._claim_event(event_id, utterance.logical_key, renderer="engineer_v2"):
            generation = self._start_player(
                PlaybackTicket(
                    event_id=event_id,
                    text=utterance.text,
                    priority=utterance.priority,
                    audio=audio,
                    logical_key=utterance.logical_key,
                    kind="talkback",
                )
            )
        elif decision.token_id:
            # The browser owns the samples. Release the in-memory token so the
            # next question is not stuck behind it, without starting whatever
            # else is queued. The feed event stays active so a critical call
            # can still cut it.
            held = self.arbiter.ptt_down
            self.arbiter.ptt_down = True
            try:
                self.arbiter.finish(decision.token_id)
            finally:
                self.arbiter.ptt_down = held
            self._active_event = event_id
        return {
            "granted": True,
            "queued": False,
            "played": bool(allowed and self.player is not None),
            "playback": "queued" if allowed else "text",
            "audio": audio,
            "speak": allowed,
            "event_id": event_id,
            "text": utterance.text,
            "priority": utterance.priority,
            "logical_key": utterance.logical_key,
            "generation": generation,
            "preempted_event_id": None,
            "fallback": ",".join(reasons) if reasons else None,
            "reason": decision.reason,
            "token_id": decision.token_id,
        }

    def _start_critical(self, utterance: Utterance, decision: ArbiterDecision, *, fallback: Optional[str]) -> dict[str, Any]:
        claim = self._claim_speaker(PRIORITY_CRITICAL, 8.0)
        preempted = self._interrupt_active()
        event_id = "evt_" + uuid.uuid4().hex[:24]
        played = False
        if self.player is not None and event_id not in self._played:
            owned = self._claim_event(event_id, utterance.logical_key, renderer="engineer_v2")
            if owned:
                self._played.add(event_id)
                self._start_player(
                    PlaybackTicket(
                        event_id=event_id,
                        text=utterance.text,
                        priority=utterance.priority,
                        audio=utterance.audio or AUDIO_RECORDED,
                        logical_key=utterance.logical_key,
                        kind="track",
                        generation=claim.get("generation"),
                        preempted_event_id=preempted,
                    )
                )
                self._finish(event_id, "played")
                played = True
        elif self.player is None:
            self._publish(
                utterance,
                event_id=event_id,
                facts=None,
                question="",
                source="engineer_v2",
                audio=utterance.audio or AUDIO_RECORDED,
                speak=True,
                playback="queued",
                kind="track",
            )
        return {
            "granted": True,
            "queued": False,
            "played": played,
            "playback": "played" if played else "queued",
            "audio": utterance.audio or AUDIO_RECORDED,
            "speak": True,
            "event_id": event_id,
            "text": utterance.text,
            "priority": utterance.priority,
            "logical_key": utterance.logical_key,
            "generation": claim.get("generation"),
            "preempted": decision.preempted or preempted is not None,
            "preempted_event_id": preempted,
            "fallback": fallback,
            "reason": decision.reason,
            "token_id": decision.token_id,
        }

    def _idle(self, utterance: Utterance, decision: ArbiterDecision, *, fallback: Optional[str]) -> dict[str, Any]:
        playback = "queued" if decision.queued else "denied"
        return {
            "granted": False,
            "queued": bool(decision.queued),
            "played": False,
            "playback": playback,
            "audio": utterance.audio,
            "speak": False,
            "event_id": None,
            "text": utterance.text,
            "priority": utterance.priority,
            "logical_key": utterance.logical_key,
            "generation": None,
            "preempted_event_id": None,
            "fallback": fallback,
            "reason": decision.reason or playback,
            "token_id": decision.token_id,
        }

    def _interrupt_active(self) -> Optional[str]:
        event_id = self._active_event
        if not event_id:
            return None
        self._preempted.add(event_id)
        self._active_event = None
        self._finish(event_id, "interrupted")
        self._stop_player(event_id)
        self._mark_feed(event_id, "interrupted")
        return event_id

    def _drain_one(self) -> list[dict[str, Any]]:
        if self.arbiter._active is not None:
            return []
        before = self.arbiter._active
        self.arbiter.tick()
        active = self.arbiter._active
        if active is None or active is before:
            return []
        utterance = active.utterance
        if utterance.priority >= PRIORITY_CRITICAL:
            decision = ArbiterDecision(granted=True, token_id=active.token_id)
            return [self._start_critical(utterance, decision, fallback=None)]
        decision = ArbiterDecision(granted=True, token_id=active.token_id)
        return [
            self._start_talkback(
                utterance,
                decision,
                facts=None,
                question="",
                source="engineer_v2",
                fallback=None,
            )
        ]

    def _tts_allowed(self) -> bool:
        try:
            return bool(voice_decision().get("allow_tts"))
        except Exception:
            logger.warning("voice decision failed")
            return False

    def _row_is_critical(self, message: dict[str, Any]) -> bool:
        if message.get("speak") is False:
            return False
        if str(message.get("kind") or "") == "talkback":
            return False
        raw = message.get("priority")
        try:
            priority = int(raw) if raw is not None else playback_priority(message)
        except (TypeError, ValueError):
            priority = playback_priority(message)
        return priority >= PRIORITY_CRITICAL

    def _claim_speaker(self, priority: int, seconds: float) -> dict[str, Any]:
        from telemetry.voice_talkback.audio_bus import claim

        try:
            return claim(SPEAKER_OWNER, int(priority), float(seconds), path=self.bus_path)
        except Exception:
            logger.exception("speaker claim failed")
            return {"granted": False, "reason": "claim_error"}

    def _claim_event(self, event_id: str, logical: str, *, renderer: str) -> bool:
        from telemetry.voice_talkback.audio_bus import claim_event

        try:
            result = claim_event(
                event_id,
                logical,
                SPEAKER_OWNER,
                producer="engineer_v2",
                renderer=renderer,
                path=self.claims_path,
            )
        except Exception:
            logger.exception("event claim failed")
            return False
        return bool(result.get("granted"))

    def _finish(self, event_id: str, state: str) -> None:
        from telemetry.voice_talkback.audio_bus import finish_event

        try:
            finish_event(event_id, state, owner=SPEAKER_OWNER, renderer="engineer_v2", path=self.claims_path)
        except Exception:
            logger.warning("event finish was not recorded")

    def _start_player(self, ticket: PlaybackTicket) -> Optional[str]:
        if self.player is None:
            return ticket.generation
        try:
            self.player.start(ticket)
        except TypeError:
            self.player.start(ticket.public())
        return ticket.generation

    def _stop_player(self, event_id: str) -> None:
        if self.player is None:
            return
        try:
            self.player.stop(event_id)
        except TypeError:
            self.player.stop()

    def _publish(
        self,
        utterance: Utterance,
        *,
        event_id: str,
        facts: Any,
        question: str,
        source: str,
        audio: str,
        speak: bool,
        playback: str,
        kind: str = "talkback",
        clips: Optional[list[dict[str, Any]]] = None,
        extra_context: Optional[dict[str, Any]] = None,
    ) -> None:
        from telemetry.live_message_feed import publish_live_message

        lap = _lap(facts)
        session = getattr(facts, "session_uid", None) if facts is not None else None
        lines = []
        if question:
            lines.append({"who": "driver", "text": question})
        lines.append({"who": "engineer", "text": utterance.text})
        try:
            publish_live_message(
                lap_number=lap,
                live_lap=lap,
                text=utterance.text,
                session_uid=session,
                kind=feed_kind(kind, priority=int(utterance.priority or 0)),
                speak=speak,
                source=source,
                playback=playback,
                event_id=event_id,
                priority=int(utterance.priority or PRIORITY_CONVERSATION),
                importance=1 if utterance.priority < PRIORITY_CRITICAL else 5,
                dynamic=audio == AUDIO_DYNAMIC,
                path=self.feed_path,
                lines=lines,
                clips=clips,
                context={
                    "audio": audio,
                    "priority": int(utterance.priority or PRIORITY_CONVERSATION),
                    "logical_key": utterance.logical_key,
                    "topic": utterance.topic,
                    "solicited": bool(question),
                    "engineer_v2": True,
                    **(extra_context or {}),
                },
            )
        except Exception:
            logger.warning("v2 line was not published")
            return
        self._stamp_audio(event_id, audio)

    def _stamp_audio(self, event_id: str, audio: str) -> None:
        try:
            from telemetry.live_message_feed import _atomic_write, _locked_feed, read_live_messages
        except Exception:
            return
        target = self.feed_path
        if target is None:
            from telemetry.live_message_feed import live_messages_path

            target = live_messages_path()

        def action() -> None:
            feed = read_live_messages(target)
            for row in feed.get("messages") or []:
                if isinstance(row, dict) and row.get("event_id") == event_id:
                    row["audio"] = audio
            _atomic_write(target, feed)

        try:
            _locked_feed(target, action)
        except Exception:
            logger.warning("audio field was not stamped")

    def _mark_feed(self, event_id: str, playback: str) -> None:
        try:
            from telemetry.live_message_feed import update_playback

            update_playback(event_id, playback, path=self.feed_path)
        except Exception:
            logger.warning("preempted row was not marked")


def _reasons(fallback: Optional[str]) -> list[str]:
    if not fallback:
        return []
    return [part for part in str(fallback).split(",") if part]


def _lap(facts: Any) -> int:
    if facts is None:
        return 0
    for attr in ("live_lap", "lap"):
        if hasattr(facts, attr):
            raw = getattr(facts, attr)
            if raw is not None and hasattr(raw, "value"):
                raw = raw.value
            if raw is not None:
                try:
                    return int(raw)
                except (TypeError, ValueError):
                    pass
    if hasattr(facts, "fact"):
        try:
            item = facts.fact("live_lap")
        except Exception:
            item = None
        if item is not None and getattr(item, "value", None) is not None:
            try:
                return int(item.value)
            except (TypeError, ValueError):
                pass
    return 0
