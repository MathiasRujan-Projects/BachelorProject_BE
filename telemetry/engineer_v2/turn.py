"""One live engineer turn.

Desktop push-to-talk audio goes through the existing microphone and speech
recogniser, then ``ConversationMemory`` (proposals, references, and
``ConversationLayer``), then ``RadioArbiter.submit``. The orchestrator is
what publishes the line. This module does not play audio and does not open
a Realtime session. Confirmed proposals stay stored with
``adopted_by_strategy`` false.

OpenAI, measured TTS, and model facts are imported when those packages are
installed. Tests keep ``FakeLlm`` and never call a paid API.
"""
from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from telemetry.engineer_v2.context import RaceContextBuilder
from telemetry.engineer_v2.contract import (
    AUDIO_DYNAMIC,
    AUDIO_NONE,
    PRIORITY_CONVERSATION,
    Dialogue,
    RaceFacts,
    Utterance,
    make_driver_turn_logical_key,
    make_logical_key,
    make_radio_check_logical_key,
)
from telemetry.engineer_v2.conversation import ConversationLayer
from telemetry.engineer_v2.llm import FakeLlm, ValidatingLlm, phrasing_grounded
from telemetry.engineer_v2.memory import ConversationMemory
from telemetry.engineer_v2.voice_orchestrator import (
    VoiceOrchestrator,
    ack_delay_s,
    scrub_log_fields,
    talkback_synth_cap_s,
    v2_live_enabled,
)
from telemetry.radio_delivery import log_delivery

logger = logging.getLogger("telemetry.engineer_v2.turn")


class _AbandonedTurn(Exception):
    """The caller already returned a rules draft. Drop this worker's result."""


class _CancelGate:
    """Stop a timed-out worker before it starts another model call."""

    def __init__(self, inner: Any, cancelled: threading.Event) -> None:
        self._inner = inner
        self._cancelled = cancelled

    def classify_intent(self, question: str, dialogue: Any = None) -> str:
        if self._cancelled.is_set():
            raise _AbandonedTurn()
        return self._inner.classify_intent(question, dialogue)

    def phrase(self, draft: str, facts_allowed: Any) -> str:
        if self._cancelled.is_set():
            raise _AbandonedTurn()
        return self._inner.phrase(draft, facts_allowed)

_WARMED = False


def warm_live_stack() -> None:
    """Import the live turn stack once per process.

    The first import of the driver profile used to pull scikit-learn through
    the synthetic-race generator. That import is deferred. This still loads the
    modules a question actually uses, including the read-only context builder,
    the speech client, and the TLS context, so the first question does not pay
    for them.
    """
    global _WARMED
    if _WARMED:
        return
    _WARMED = True
    from telemetry.driver_dna import load_preferences, load_profile
    from telemetry.engineer_v2.context import RaceContextBuilder, _load_build_context
    from telemetry.engineer_v2.model_facts import merge_beside_race_facts
    from telemetry.tls import context as tls_context
    from telemetry.voice_talkback.synth import RadioSynthesizer

    RaceContextBuilder()
    _load_build_context()
    merge_beside_race_facts
    RadioSynthesizer()
    tls_context()
    load_profile()
    load_preferences()
    try:
        from telemetry.engineer_v2.llm_openai import OpenAiLlmProvider

        OpenAiLlmProvider()
    except Exception:
        logger.info("openai provider was not warmed")

STT_CAP_S = 2.5
LLM_TIMEOUT_DEFAULT_S = 5.0
TURN_BUDGET_S = 12.0
CAPTURE_MAX_S = 8.0
MIN_RECORD_S = 0.25


def _ptt_min_record_s() -> float:
    raw = (os.getenv("F1_PTT_MIN_S") or "").strip()
    if not raw:
        return MIN_RECORD_S
    try:
        return max(0.25, float(raw))
    except ValueError:
        return 0.35
SILENCE_RMS = 250.0
SAMPLE_RATE = 16000
SAY_AGAIN = "Say again."


def llm_timeout_s() -> float:
    """How long one live classify-and-phrase may run. Default 5 seconds.

    ``F1_ENGINEER_V2_LLM_TIMEOUT_S`` overrides it. A blank, invalid, or
    non-positive value keeps the default. The turn still falls back to the
    rules draft on timeout or error. Phase 5 stays the only pit call.
    """
    raw = (os.getenv("F1_ENGINEER_V2_LLM_TIMEOUT_S") or "").strip()
    if not raw:
        return LLM_TIMEOUT_DEFAULT_S
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return LLM_TIMEOUT_DEFAULT_S
    if value <= 0:
        return LLM_TIMEOUT_DEFAULT_S
    return value


def live_llm_cap_s() -> float:
    """Model wait that still leaves the talkback synth inside the 12 second budget.

    A configured timeout longer than ``12 - talkback synth cap`` is cut.
    The holding acknowledgement stays on its own clock. A row older than
    120 seconds is still stale.
    """
    room = TURN_BUDGET_S - talkback_synth_cap_s()
    if room <= 0:
        return 0.0
    return min(llm_timeout_s(), room)

SnapshotFn = Callable[[], dict[str, Any]]
BriefFn = Callable[[], dict[str, Any]]


def v2_live_enabled() -> bool:
    from telemetry.engineer_v2.voice_orchestrator import v2_live_enabled as enabled

    return enabled()


@dataclass
class TurnResult:
    text: str
    question: str = ""
    event_id: Optional[str] = None
    playback: str = "text"
    audio: str = "none"
    priority: int = PRIORITY_CONVERSATION
    speak: bool = False
    fallback: Optional[str] = None
    reason: str = ""
    latencies: dict[str, Any] = field(default_factory=dict)
    ticket: dict[str, Any] = field(default_factory=dict)
    voice: str = "text"

    def public(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "question": self.question,
            "driver": self.question,
            "event_id": self.event_id,
            "playback": self.playback,
            "audio": self.audio,
            "priority": self.priority,
            "speak": self.speak,
            "fallback": self.fallback,
            "reason": self.reason,
            "latencies": dict(self.latencies),
            "ticket": dict(self.ticket),
            "voice": self.voice,
        }


class _ReplyFacts:
    """RaceFacts attributes plus model facts, for ``ConversationLayer.reply``."""

    def __init__(self, composed: Any) -> None:
        self._composed = composed

    def fact(self, name: str) -> Any:
        return self._composed.fact(name)

    @property
    def unknown(self) -> list[str]:
        raw = self._composed.unknown
        if callable(raw):
            raw = raw()
        return list(raw or [])

    def __getattr__(self, name: str) -> Any:
        race = self._composed.race
        if name in getattr(race, "__dataclass_fields__", {}):
            return getattr(race, name)
        model = getattr(self._composed, "model", None)
        if model is not None and hasattr(model, "fact"):
            item = model.fact(name)
            if item is not None:
                return item
        raise AttributeError(name)


_USE_DISK = object()


class HoldingAck:
    """Play one prerecorded line when the answer audio is still not ready."""

    def __init__(self, orchestrator: VoiceOrchestrator, clip_source: Callable[[], Any]) -> None:
        self.orchestrator = orchestrator
        self.clip_source = clip_source
        self._lock = threading.Lock()
        self._timer: Optional[threading.Timer] = None
        self._ready = False
        self._started = False
        self._answer_id = ""
        self._clip: Any = None
        self._facts: Any = None
        self._question = ""
        self._speech_ended = 0.0
        self._ack_event_id: Optional[str] = None

    def arm(self, answer_event_id: str, speech_ended: float, facts: Any, question: str) -> None:
        from telemetry.engineer_v2.holding_ack_policy import should_arm_holding_ack

        session_uid = getattr(facts, "session_uid", None) if facts is not None else None
        if not should_arm_holding_ack(question, facts=facts, session_uid=session_uid):
            return
        try:
            clip = self.clip_source(question)
        except TypeError:
            try:
                clip = self.clip_source()
            except Exception:
                logger.warning("holding clip was not looked up")
                return
        except Exception:
            logger.warning("holding clip was not looked up")
            return
        if not clip:
            return
        from telemetry.engineer_v2.voice_orchestrator import ack_delay_s

        with self._lock:
            previous = self._timer
            self._timer = None
            self._ready = False
            self._started = False
            self._answer_id = answer_event_id
            self._clip = clip
            self._facts = facts
            self._question = question
            self._speech_ended = float(speech_ended)
            self._ack_event_id = None
            wait = max(0.0, ack_delay_s() - (time.perf_counter() - speech_ended))
            bound = answer_event_id
        if previous is not None:
            previous.cancel()
        if wait <= 0:
            self._fire(bound)
        else:
            timer = threading.Timer(wait, lambda: self._fire(bound))
            timer.daemon = True
            with self._lock:
                self._timer = timer
            timer.start()

    def cancel_pending_if_fast(self, speech_ended: float, event_id: Optional[str] = None) -> None:
        """Drop a timer that has not fired when orchestration finished before the ack delay."""
        from telemetry.engineer_v2.voice_orchestrator import ack_delay_s

        if (time.perf_counter() - float(speech_ended)) >= ack_delay_s():
            return
        with self._lock:
            if event_id and self._answer_id and event_id != self._answer_id:
                return
            if self._started:
                return
            self._ready = True
            timer = self._timer
        if timer is not None:
            timer.cancel()

    def mark_ready(self, event_id: Optional[str] = None) -> None:
        """Answer is ready — cancel a pending ack timer only; an ack already playing finishes naturally."""
        with self._lock:
            if event_id and self._answer_id and event_id != self._answer_id:
                return
            self._ready = True
            timer = self._timer
            started = self._started
        if timer is not None:
            timer.cancel()
        if started:
            return
        ident = str(event_id or self._answer_id or "").strip()
        if ident:
            try:
                self.orchestrator.suppress_holding_ack_for_answer(ident)
            except Exception:
                logger.warning("holding ack was not suppressed for a fast answer")

    def _fire(self, answer_id: str) -> None:
        with self._lock:
            if answer_id != self._answer_id or self._ready or self._started or not self._clip:
                return
            self._started = True
            clip = self._clip
            facts = self._facts
            question = self._question
        try:
            published = self.orchestrator.publish_holding_ack(
                answer_event_id=answer_id,
                clip=clip,
                facts=facts,
                question=question,
            )
            if published:
                with self._lock:
                    self._ack_event_id = str(published)
        except Exception:
            logger.warning("holding acknowledgement was not published")


class LiveTurn:
    """Persistent dialogue and one arbiter for the life of the process."""

    def __init__(
        self,
        *,
        microphone: Any = None,
        recognizer: Any = None,
        llm: Any = None,
        tool_controller: Any = None,
        orchestrator: Optional[VoiceOrchestrator] = None,
        snapshot_provider: Optional[SnapshotFn] = None,
        brief_provider: Optional[BriefFn] = None,
        shadow_provider: Optional[Callable[[], Any]] = None,
        dialogue: Optional[Dialogue] = None,
        memory: Optional[ConversationMemory] = None,
        memory_root: Any = None,
        context_provider: Optional[Callable[..., Any]] = None,
        composer: Any = None,
        feed_path: Any = None,
        bus_path: Any = None,
        claims_path: Any = None,
        log_path: Any = None,
        player: Any = None,
        stt_cap_s: float = STT_CAP_S,
        llm_cap_s: Optional[float] = None,
        min_record_s: Optional[float] = None,
        silence_rms: float = SILENCE_RMS,
        sample_rate: int = SAMPLE_RATE,
        max_record_s: float = CAPTURE_MAX_S,
        answer_synth: Optional[Callable[[str], Any]] = None,
        ack_clip: Any = _USE_DISK,
    ) -> None:
        self.microphone = microphone
        self.recognizer = recognizer
        self.llm = llm
        self.tool_controller = tool_controller
        self.snapshot_provider = snapshot_provider or (lambda: {})
        self.brief_provider = brief_provider or (lambda: {})
        self.shadow_provider = shadow_provider or (lambda: None)
        self.dialogue = dialogue or (memory.dialogue if memory is not None else Dialogue())
        self.memory = memory
        self.memory_root = memory_root
        self.context_provider = context_provider
        self._brief: dict[str, Any] = {}
        self._shadow: Any = None
        self.composer = composer
        self._composer_loaded = composer is not None
        self.log_path = log_path
        self.stt_cap_s = float(stt_cap_s)
        self.llm_cap_s = live_llm_cap_s() if llm_cap_s is None else float(llm_cap_s)
        self.min_record_s = float(min_record_s if min_record_s is not None else _ptt_min_record_s())
        self.silence_rms = float(silence_rms)
        self.sample_rate = int(sample_rate)
        self.max_record_s = float(max_record_s)
        self.orchestrator = orchestrator or VoiceOrchestrator(
            player=player,
            feed_path=feed_path,
            bus_path=bus_path,
            claims_path=claims_path,
            log_path=log_path,
        )
        self._builder = RaceContextBuilder()
        self._llm_calls = 0
        if answer_synth is None:
            from telemetry.engineer_v2.tts_warm import default_answer_synth

            answer_synth = default_answer_synth
        self.answer_synth = answer_synth
        self._ack_clip = ack_clip
        self._hold = HoldingAck(self.orchestrator, self._ack_clip_now)

    def _ack_clip_now(self, question: str = "") -> Any:
        if self._ack_clip is _USE_DISK:
            from telemetry.phase9_radio import next_holding_ack_clip

            return next_holding_ack_clip(question=question)
        return self._ack_clip

    def note_answer_audio(self, event_id: str) -> None:
        """The speak route has the answer audio. A holding clip that has not started is dropped."""
        self._hold.mark_ready(event_id)

    def set_ptt(self, down: bool) -> list[dict[str, Any]]:
        return self.orchestrator.set_ptt(down)

    def announce_intro(self) -> Optional[dict[str, Any]]:
        facts, _snapshot = self._load_facts()
        return self.orchestrator.announce(facts)

    def ask_text(self, question: str, *, client_timing: Optional[dict[str, Any]] = None) -> TurnResult:
        started = time.perf_counter()
        facts, snapshot = self._load_facts()
        self._maybe_announce(facts)
        return self._from_question(
            question,
            facts,
            snapshot,
            started,
            stt_ms=None,
            client_timing=client_timing,
        )

    def ask_pcm(self, pcm: bytes) -> TurnResult:
        """Transcribe one clip that was already recorded. No second capture."""
        started = time.perf_counter()
        return self._from_pcm(pcm or b"", started)

    def ask_ptt(self, still_down: Callable[[], bool]) -> TurnResult:
        """Record with the existing microphone until the button is released."""
        started = time.perf_counter()
        mic = self.microphone
        if mic is None:
            from telemetry.voice_talkback.capture import WindowsMicrophone

            mic = WindowsMicrophone(sample_rate=self.sample_rate)
        self.orchestrator.arbiter.ptt_down = True
        try:
            pcm = mic.record_until(still_down, self.max_record_s)
        except Exception:
            logger.warning("push-to-talk capture failed")
            self.orchestrator.arbiter.ptt_down = False
            return self._finish(
                text="",
                question="",
                playback="skipped",
                reason="mic_unavailable",
                fallback=None,
                started=started,
                stt_ms=None,
                llm_ms=None,
                facts=None,
                provider=None,
            )
        finally:
            self.orchestrator.set_ptt(False)
        return self._from_pcm(bytes(pcm or b""), started, speech_ended=time.perf_counter())

    def preempt_critical(self, message: dict[str, Any]) -> dict[str, Any]:
        return self.orchestrator.preempt_feed_row(message)

    def _from_pcm(self, pcm: bytes, started: float, speech_ended: Optional[float] = None) -> TurnResult:
        if not self._audible(pcm):
            reason = "empty" if len(pcm) < self._min_bytes() else "silence"
            logger.info("push-to-talk clip was not sent to speech recognition (%s)", reason)
            return self._finish(
                text="",
                question="",
                playback="skipped",
                reason=reason,
                fallback=None,
                started=started,
                stt_ms=None,
                llm_ms=None,
                facts=None,
                provider=None,
            )
        transcript, stt_ms, stt_fallback = self._transcribe(pcm)
        if transcript is None:
            facts, _snapshot = self._load_facts()
            utterance = Utterance(
                text=SAY_AGAIN,
                priority=PRIORITY_CONVERSATION,
                audio=AUDIO_DYNAMIC,
                topic="say_again",
                logical_key=make_logical_key(topic="say_again", text=SAY_AGAIN + " " + uuid.uuid4().hex[:8]),
            )
            played = self.orchestrator.submit(utterance, facts=facts, fallback=stt_fallback or "timeout")
            return self._from_play(
                played,
                question="",
                fallback=stt_fallback or "timeout",
                reason=stt_fallback or "timeout",
                started=started,
                stt_ms=stt_ms,
                llm_ms=None,
                facts=facts,
                provider=None,
            )
        facts, snapshot = self._load_facts()
        self._maybe_announce(facts)
        return self._from_question(
            transcript,
            facts,
            snapshot,
            started,
            stt_ms=stt_ms,
            speech_ended=speech_ended,
        )

    def _maybe_announce(self, facts: Any) -> None:
        """Publish the pre-race intro once, without holding the speaker ahead of this answer."""
        if not v2_live_enabled():
            return
        player = self.orchestrator.player
        if player is not None and self.orchestrator._tts_allowed():
            return
        self.orchestrator.announce(facts)

    def _from_question(
        self,
        question: str,
        facts: Any,
        snapshot: dict[str, Any],
        started: float,
        *,
        stt_ms: Optional[float],
        speech_ended: Optional[float] = None,
        client_timing: Optional[dict[str, Any]] = None,
    ) -> TurnResult:
        try:
            from telemetry.phase5_damage import maybe_set_damage_ack_from_driver_text

            maybe_set_damage_ack_from_driver_text(question, snapshot)
        except Exception:
            logger.debug("damage_ack hook skipped", exc_info=True)
        event_id = "evt_" + uuid.uuid4().hex[:24]
        request_start_ms = time.time() * 1000.0
        ended = time.perf_counter() if speech_ended is None else speech_ended
        if client_timing and isinstance(client_timing.get("stt_ms"), (int, float)) and stt_ms is None:
            stt_ms = float(client_timing["stt_ms"])
        self._hold.arm(event_id, ended, facts, question)
        try:
            llm, early_fallback, provider = self._resolve_llm()
            utterance, llm_ms, fallback = self._reply(
                question, facts, snapshot, llm, provider, turn_event_id=event_id
            )
            if not utterance.text.strip() and utterance.topic in ("TRANSCRIPT_GATE", "transcript_gate"):
                self._hold.mark_ready(event_id)
                return self._finish(
                    text="",
                    question=question,
                    playback="skipped",
                    reason="transcript_gate",
                    fallback=fallback,
                    started=started,
                    stt_ms=stt_ms,
                    llm_ms=llm_ms,
                    facts=facts,
                    provider=provider,
                )
            if not utterance.text.strip() and (
                fallback == "stale_critical" or utterance.topic == "stale_critical_suppressed"
            ):
                self._hold.mark_ready(event_id)
                return self._finish(
                    text="",
                    question=question,
                    playback="suppressed",
                    reason="stale_critical",
                    fallback=fallback,
                    started=started,
                    stt_ms=stt_ms,
                    llm_ms=llm_ms,
                    facts=facts,
                    provider=provider,
                )
            if self.answer_synth is not None:
                self.answer_synth(utterance.text)
        except Exception:
            self._hold.mark_ready(event_id)
            raise
        reasons = [part for part in (early_fallback, fallback) if part]
        self._hold.mark_ready(event_id)
        played = self.orchestrator.submit(
            utterance,
            facts=facts,
            question=question,
            source="typed" if stt_ms is None else "voice",
            fallback=",".join(reasons) if reasons else None,
            event_id=event_id,
        )
        if not played.get("granted"):
            self._hold.mark_ready(event_id)
        if played.get("fallback"):
            reasons.append(str(played["fallback"]))
        speech_end_ms = request_start_ms
        if client_timing and isinstance(client_timing.get("speech_end_unix_ms"), (int, float)):
            speech_end_ms = float(client_timing["speech_end_unix_ms"])
        self._register_voice_latency(
            event_id=str(played.get("event_id") or event_id),
            question=question,
            stt_ms=stt_ms,
            orchestration_ms=llm_ms,
            speech_end_ms=speech_end_ms,
            client_timing=client_timing,
            source="typed" if stt_ms is None else "voice",
        )
        return self._from_play(
            played,
            question=question,
            fallback=_join(reasons),
            reason=str(played.get("reason") or ""),
            started=started,
            stt_ms=stt_ms,
            llm_ms=llm_ms,
            facts=facts,
            provider=provider,
        )

    def _reply(
        self,
        question: str,
        facts: Any,
        snapshot: dict[str, Any],
        llm: Any,
        provider: Any,
        *,
        turn_event_id: Optional[str] = None,
    ) -> tuple[Utterance, Optional[float], Optional[str]]:
        self._llm_calls += 1
        from telemetry.engineer_v2.tools_registry import tools_v2_enabled

        if tools_v2_enabled():
            from telemetry.engineer_v2.tool_orchestrator import (
                EmptyToolController,
                OpenAiToolController,
                run_tool_turn,
            )

            controller = self.tool_controller
            if controller is None and provider is not None:
                controller = OpenAiToolController(provider)
            elif controller is None:
                controller = EmptyToolController()
            trace_on = (os.getenv("F1_ENGINEER_V2_TRACE", "1") or "").strip().lower() not in {
                "0",
                "false",
                "no",
                "off",
            }
            race_facts = facts if isinstance(facts, RaceFacts) else facts
            result = run_tool_turn(
                question,
                race_facts,
                snapshot,
                brief=self._brief or {},
                shadow=self._shadow if isinstance(self._shadow, dict) else None,
                dialogue=self.dialogue,
                deadline_s=self.llm_cap_s,
                controller=controller,
                write_trace=trace_on,
            )
            self._last_driver_trace = result.trace_record
            if result.suppressed or result.fallback_reason == "stale_critical":
                turn_key = make_driver_turn_logical_key(turn_event_id or "")
                utterance = Utterance(
                    text="",
                    priority=PRIORITY_CONVERSATION,
                    audio=AUDIO_NONE,
                    facts_used=(),
                    topic="stale_critical_suppressed",
                    logical_key=turn_key,
                )
                return utterance, result.orchestration_ms, result.fallback_reason
            text = " ".join(str(result.text or "").split()) or SAY_AGAIN
            topic = result.intent or "conversation"
            if topic == "RADIO_CHECK":
                turn_key = make_radio_check_logical_key(turn_event_id or "")
            else:
                turn_key = make_driver_turn_logical_key(turn_event_id or "")
            utterance = Utterance(
                text=text,
                priority=PRIORITY_CONVERSATION,
                audio=AUDIO_DYNAMIC,
                facts_used=tuple(row.get("name", "") for row in result.tool_rows if row.get("available")),
                topic=topic,
                logical_key=turn_key,
            )
            return utterance, result.orchestration_ms, result.fallback_reason
        if isinstance(llm, FakeLlm):
            started = time.perf_counter()
            try:
                utterance = self._via_memory(
                    question, facts, snapshot, llm, turn_event_id=turn_event_id
                )
            except Exception:
                logger.warning("memory reply failed; using the conversation draft")
                utterance = ConversationLayer(llm=FakeLlm()).reply(question, facts, self.dialogue, snapshot)
                return utterance, (time.perf_counter() - started) * 1000.0, "fake"
            return utterance, (time.perf_counter() - started) * 1000.0, None
        if self.llm_cap_s <= 0:
            logger.info("conversation reply has no time left inside the %.0fs budget", TURN_BUDGET_S)
            utterance = ConversationLayer(llm=FakeLlm()).reply(question, facts, self.dialogue, snapshot)
            return utterance, 0.0, "timeout"
        holder: dict[str, Any] = {}
        cancelled = threading.Event()
        fork = self._memory_for(llm).fork()
        gated = _CancelGate(llm, cancelled)
        fork.llm = gated

        def run() -> None:
            try:
                holder["utterance"] = self._via_memory(
                    question,
                    facts,
                    snapshot,
                    gated,
                    memory=fork,
                    commit=False,
                    turn_event_id=turn_event_id,
                )
                holder["memory"] = fork
            except _AbandonedTurn:
                holder["abandoned"] = True
            except Exception as exc:
                holder["error"] = exc

        worker = threading.Thread(target=run, name="engineer-v2-llm", daemon=True)
        started = time.perf_counter()
        worker.start()
        worker.join(self.llm_cap_s)
        elapsed = (time.perf_counter() - started) * 1000.0
        if worker.is_alive() or holder.get("abandoned"):
            cancelled.set()
            fork.discarded = True
            logger.info("conversation reply missed the %.1fs cap", self.llm_cap_s)
            utterance = ConversationLayer(llm=FakeLlm()).reply(question, facts, self.dialogue, snapshot)
            return utterance, elapsed, "timeout"
        error = holder.get("error")
        if error is not None:
            fork.discarded = True
            reason = _provider_fallback(error)
            logger.info("conversation provider fell back (%s)", reason)
            utterance = ConversationLayer(llm=FakeLlm()).reply(question, facts, self.dialogue, snapshot)
            return utterance, elapsed, reason
        installed = holder.get("memory")
        if installed is not None and not installed.discarded:
            self.memory = installed
            self.dialogue = installed.dialogue
        rejected = bool(getattr(provider, "grounding_rejected", False))
        return holder["utterance"], elapsed, "grounding" if rejected else None

    def _memory_for(self, llm: Any) -> ConversationMemory:
        if self.memory is None:
            self.memory = ConversationMemory(
                session_uid="pending",
                root=self.memory_root,
                dialogue=self.dialogue,
                llm=llm,
                load=True,
            )
            return self.memory
        self.memory.llm = llm
        if self.memory.dialogue is not self.dialogue and not self.memory.turns:
            self.memory.dialogue = self.dialogue
        return self.memory

    def _proposal_context(self, snapshot: dict[str, Any]) -> Any:
        """Published-plan context for a proposal comparison. Does not decide or simulate."""
        if self.context_provider is not None:
            try:
                return self.context_provider(snapshot, self._brief, self._shadow)
            except Exception:
                logger.info("proposal context was not built")
                return None
        try:
            from telemetry.voice_talkback.context import build_context

            shadow = self._shadow if isinstance(self._shadow, dict) else None
            return build_context(snapshot, self._brief, shadow)
        except Exception:
            logger.info("proposal context was not built")
            return None

    def _via_memory(
        self,
        question: str,
        facts: Any,
        snapshot: dict[str, Any],
        llm: Any,
        *,
        memory: Optional[ConversationMemory] = None,
        commit: bool = True,
        turn_event_id: Optional[str] = None,
    ) -> Utterance:
        if memory is None:
            memory = self._memory_for(llm)
        else:
            memory.llm = llm
        record = memory.respond(
            question,
            facts,
            ctx=self._proposal_context(snapshot),
            telemetry=snapshot if isinstance(snapshot, dict) else None,
            conversation=ConversationLayer(llm=llm),
        )
        if commit:
            self.memory = memory
            self.dialogue = memory.dialogue
        text = " ".join(str(record.spoken or "").split()) or SAY_AGAIN
        names = tuple(str(name) for name, _value in (record.facts_quoted or ()))
        topic = str(record.route or "conversation")
        turn_key = make_driver_turn_logical_key(turn_event_id or "")
        return Utterance(
            text=text,
            priority=PRIORITY_CONVERSATION,
            audio=AUDIO_DYNAMIC,
            facts_used=names,
            topic=topic,
            logical_key=turn_key,
        )

    def _resolve_llm(self) -> tuple[Any, Optional[str], Any]:
        if self.llm is not None:
            return self.llm, None, getattr(self.llm, "provider", None)
        mode = (os.getenv("F1_ENGINEER_V2_LLM") or "").strip().lower()
        if mode != "openai":
            return FakeLlm(), None, None
        try:
            from telemetry.engineer_v2.llm_openai import (
                OpenAiLlmConfig,
                OpenAiLlmMissingKeyError,
                OpenAiLlmProvider,
                api_key as openai_api_key,
            )
        except ImportError:
            logger.info("openai provider is not installed; using FakeLlm")
            return FakeLlm(), "fake", None
        if not openai_api_key():
            logger.info("openai key is not configured; using FakeLlm")
            return FakeLlm(), "fake", None
        try:
            provider = OpenAiLlmProvider(OpenAiLlmConfig(timeout_s=self.llm_cap_s))
        except OpenAiLlmMissingKeyError:
            logger.info("openai provider refused the missing key; using FakeLlm")
            return FakeLlm(), "fake", None
        original = provider.phrase

        def phrase(draft: str, facts_allowed: Any) -> str:
            spoken = original(draft, facts_allowed)
            if isinstance(spoken, str) and not phrasing_grounded(spoken, draft, facts_allowed):
                provider.grounding_rejected = True
            return spoken

        provider.phrase = phrase
        provider.grounding_rejected = False
        return ValidatingLlm(provider), None, provider

    def _load_facts(self) -> tuple[Any, dict[str, Any]]:
        try:
            snapshot = dict(self.snapshot_provider() or {})
        except Exception:
            logger.warning("telemetry snapshot was not read")
            snapshot = {}
        try:
            brief = self.brief_provider() or {}
            brief = dict(brief) if isinstance(brief, dict) else {}
        except Exception:
            logger.warning("phase 5 brief was not read")
            brief = {}
        try:
            shadow = self.shadow_provider()
        except Exception:
            shadow = None
        self._brief = brief
        self._shadow = shadow
        race = self._builder.build(snapshot, brief, shadow if isinstance(shadow, dict) else None)
        composed = self._compose(race, brief, snapshot, shadow if isinstance(shadow, dict) else None)
        if composed is None:
            return race, snapshot
        if hasattr(composed, "decision_fresh") and not callable(getattr(composed, "unknown", None)):
            return composed, snapshot
        return _ReplyFacts(composed), snapshot

    def _compose(self, race: RaceFacts, brief: dict[str, Any], snapshot: dict[str, Any], shadow: Any) -> Any:
        composer = self.composer
        if composer is None and not self._composer_loaded:
            self._composer_loaded = True
            try:
                from telemetry.engineer_v2.model_facts import merge_beside_race_facts

                composer = merge_beside_race_facts
                self.composer = composer
            except ImportError:
                self.composer = False
                return None
        if not composer:
            return None
        try:
            return composer(race, brief=brief, telemetry=snapshot, shadow=shadow)
        except Exception:
            logger.warning("model facts were not attached")
            return None

    def _transcribe(self, pcm: bytes) -> tuple[Optional[str], float, Optional[str]]:
        recognizer = self._recognizer()
        holder: dict[str, Any] = {}

        def run() -> None:
            try:
                holder["value"] = recognizer.transcribe(pcm, self.sample_rate)
            except Exception as exc:
                holder["error"] = exc

        worker = threading.Thread(target=run, name="engineer-v2-stt", daemon=True)
        started = time.perf_counter()
        worker.start()
        worker.join(self.stt_cap_s)
        elapsed = (time.perf_counter() - started) * 1000.0
        if worker.is_alive():
            logger.info("speech recognition missed the %.1fs cap", self.stt_cap_s)
            return None, elapsed, "timeout"
        if holder.get("error") is not None:
            logger.info("speech recognition failed")
            return None, elapsed, "timeout"
        transcript = holder.get("value")
        if transcript is None or not getattr(transcript, "accepted", False):
            return None, elapsed, "timeout"
        text = " ".join(str(getattr(transcript, "text", "") or "").split())
        if not text:
            return None, elapsed, "timeout"
        return text, elapsed, None

    def _recognizer(self) -> Any:
        if self.recognizer is not None:
            return self.recognizer
        from telemetry.voice_talkback.config import load_config
        from telemetry.voice_talkback.stt import build_recognizer

        cfg = load_config()
        self.recognizer = build_recognizer(
            cfg.stt,
            cfg.stt_model,
            cfg.stt_device,
            cfg.stt_compute,
            cfg.stt_min_confidence,
            cfg.language,
            min(float(cfg.stt_timeout_s), self.stt_cap_s),
        )
        return self.recognizer

    def _audible(self, pcm: bytes) -> bool:
        if len(pcm) < self._min_bytes():
            return False
        from telemetry.voice_talkback.capture import pcm_rms

        return pcm_rms(pcm) >= self.silence_rms

    def _min_bytes(self) -> int:
        return int(self.sample_rate * self.min_record_s * 2)

    def _from_play(
        self,
        played: dict[str, Any],
        *,
        question: str,
        fallback: Optional[str],
        reason: str,
        started: float,
        stt_ms: Optional[float],
        llm_ms: Optional[float],
        facts: Any,
        provider: Any,
    ) -> TurnResult:
        total_ms = (time.perf_counter() - started) * 1000.0
        measurements = _measurements(provider, llm_ms, played.get("text") or "")
        if fallback and measurements.get("fallback"):
            measurements["fallback"] = _join([fallback, measurements["fallback"]])
        elif fallback:
            measurements["fallback"] = fallback
        latencies = {
            "stt_ms": None if stt_ms is None else round(stt_ms, 2),
            "stt_s": None if stt_ms is None else round(stt_ms / 1000.0, 4),
            "llm_ms": measurements.get("llm_ms"),
            "tts_ms": measurements.get("tts_ms"),
            "total_ms": round(total_ms, 2),
            "fallback": measurements.get("fallback"),
            "prompt_tokens": measurements.get("prompt_tokens"),
            "completion_tokens": measurements.get("completion_tokens"),
            "llm_est_cost_usd": measurements.get("llm_est_cost_usd"),
            "tts_chars": measurements.get("tts_chars"),
            "tts_cache_hit": measurements.get("tts_cache_hit"),
            "cache_hit": measurements.get("cache_hit"),
            "voice_id": measurements.get("voice_id"),
            "tts_est_cost_usd": measurements.get("tts_est_cost_usd"),
        }
        result = TurnResult(
            text=str(played.get("text") or ""),
            question=question,
            event_id=played.get("event_id"),
            playback=str(played.get("playback") or "text"),
            audio=str(played.get("audio") or "none"),
            priority=int(played.get("priority") or PRIORITY_CONVERSATION),
            speak=bool(played.get("speak")),
            fallback=measurements.get("fallback"),
            reason=reason,
            latencies=latencies,
            ticket={
                "event_id": played.get("event_id"),
                "logical_key": played.get("logical_key"),
                "generation": played.get("generation"),
                "priority": played.get("priority"),
                "audio": played.get("audio"),
                "preempted_event_id": played.get("preempted_event_id"),
            },
            voice="elevenlabs" if played.get("speak") else "text",
        )
        self._log(result, facts)
        return result

    def _finish(
        self,
        *,
        text: str,
        question: str,
        playback: str,
        reason: str,
        fallback: Optional[str],
        started: float,
        stt_ms: Optional[float],
        llm_ms: Optional[float],
        facts: Any,
        provider: Any,
    ) -> TurnResult:
        return self._from_play(
            {"text": text, "playback": playback, "audio": "none", "speak": False, "priority": PRIORITY_CONVERSATION},
            question=question,
            fallback=fallback,
            reason=reason,
            started=started,
            stt_ms=stt_ms,
            llm_ms=llm_ms,
            facts=facts,
            provider=provider,
        )

    def _register_voice_latency(
        self,
        *,
        event_id: str,
        question: str,
        stt_ms: Optional[float],
        orchestration_ms: Optional[float],
        speech_end_ms: float,
        client_timing: Optional[dict[str, Any]],
        source: str,
    ) -> None:
        from telemetry.engineer_v2.voice_latency import register_driver_turn

        trace_rec = getattr(self, "_last_driver_trace", None)
        trace_id = trace_rec.get("trace_id") if isinstance(trace_rec, dict) else None
        lat = trace_rec.get("latencies") if isinstance(trace_rec, dict) and isinstance(trace_rec.get("latencies"), dict) else {}
        register_driver_turn(
            event_id,
            trace_id=str(trace_id) if trace_id else None,
            question=question,
            speech_end_ms=speech_end_ms,
            stt_ms=stt_ms,
            orchestration_ms=orchestration_ms,
            talk_wall_ms=client_timing.get("talk_wall_ms") if isinstance(client_timing, dict) else None,
            tool_exec_ms=lat.get("tool_exec_ms"),
            llm_total_ms=lat.get("llm_total_ms"),
            source=source,
        )

    def _log(self, result: TurnResult, facts: Any) -> None:
        fields = scrub_log_fields(
            {
                "kind": "engineer_v2_turn",
                "playback": result.playback,
                "reason": result.reason,
                "priority": result.priority,
                "audio": result.audio,
                "voice": result.voice,
                **result.latencies,
            }
        )
        if facts is not None and hasattr(facts, "unknown"):
            unknown = facts.unknown() if callable(facts.unknown) else facts.unknown
            fields["unknown_count"] = len(list(unknown or []))
        try:
            log_delivery(
                "completed" if result.text else "failed",
                str(result.event_id or "turn"),
                path=self.log_path,
                **fields,
            )
        except Exception:
            logger.warning("turn log was not written")


def _copy_dialogue(source: Dialogue) -> Dialogue:
    return Dialogue(
        last_referent=source.last_referent,
        recent_questions=list(source.recent_questions),
        recent_spoken=list(source.recent_spoken),
    )


def _provider_fallback(exc: BaseException) -> str:
    name = type(exc).__name__
    if name == "OpenAiLlmMissingKeyError":
        return "fake"
    cause = getattr(exc, "__cause__", None)
    if isinstance(exc, TimeoutError) or isinstance(cause, TimeoutError):
        return "timeout"
    if name == "OpenAiLlmError":
        return "timeout" if "timeout" in str(exc).lower() else "fake"
    return "fake"


def _join(parts: list[str]) -> Optional[str]:
    ordered: list[str] = []
    for part in parts:
        for item in str(part or "").split(","):
            item = item.strip()
            if item and item not in ordered:
                ordered.append(item)
    return ",".join(ordered) if ordered else None


def _measurements(provider: Any, llm_ms: Optional[float], text: str) -> dict[str, Any]:
    prompt = 0
    completion = 0
    measured: Optional[float] = None
    model = ""
    if provider is not None:
        for attr in ("last_classify_usage", "last_phrase_usage"):
            usage = getattr(provider, attr, None)
            if usage is None:
                continue
            prompt += int(getattr(usage, "prompt_tokens", 0) or 0)
            completion += int(getattr(usage, "completion_tokens", 0) or 0)
            sample = getattr(usage, "llm_ms", None)
            if sample is not None:
                measured = (measured or 0.0) + float(sample)
            model = str(getattr(usage, "model", "") or model)
    cost = None
    if provider is not None:
        try:
            from telemetry.engineer_v2.llm_openai import estimate_cost

            cost = estimate_cost(prompt, completion, model or "gpt-4.1-mini")
        except ImportError:
            cost = None
    from telemetry.radio_delivery import voice_decision

    decision = voice_decision()
    allowed = bool(decision.get("allow_tts"))
    voice = decision.get("voice_id") if allowed else None
    tts_cost = 0.0
    try:
        from telemetry.engineer_v2.tts_log import estimate_elevenlabs_cost

        tts_cost = estimate_elevenlabs_cost(len(text)) if allowed and text else 0.0
    except ImportError:
        tts_cost = None
    shown_ms = measured if measured is not None else (None if llm_ms is None else round(llm_ms, 2))
    return {
        "llm_ms": None if shown_ms is None else round(float(shown_ms), 2),
        "prompt_tokens": prompt if provider is not None else None,
        "completion_tokens": completion if provider is not None else None,
        "llm_est_cost_usd": cost,
        "tts_ms": 0.0 if not allowed else None,
        "tts_chars": len(text),
        "tts_cache_hit": False,
        "cache_hit": False,
        "voice_id": voice if isinstance(voice, str) else None,
        "tts_est_cost_usd": tts_cost,
        "fallback": None if allowed else "voice_unconfigured",
    }
