"""P6 proactive tick loop — shadow mode first (ORCHESTRATOR_P6_DESIGN §6)."""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Sequence

from telemetry.engineer_v2.contract import Dialogue, RaceFacts, Utterance
from telemetry.engineer_v2.conversation import guard_phase5_text
from telemetry.engineer_v2.policy import decide
from telemetry.engineer_v2.trace import new_trace_id, utc_now_iso, validate_trace_record
from telemetry.engineer_v2.p6_phrase import apply_proactive_llm_phrasing, p6_llm_phrasing_enabled
from telemetry.engineer_v2.undercut_speech import sim_seconds_from_rows

_LOG = logging.getLogger(__name__)

DEFAULT_TICK_S = 1.0
_MAX_ERROR_BACKOFF_S = 30.0
_STOP_JOIN_TIMEOUT_S = 5.0


def p6_shadow_enabled() -> bool:
    return os.environ.get("F1_ENGINEER_V2_P6_SHADOW", "0").strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class P6Candidate:
    detector_id: str
    evidence: tuple[str, ...]
    spoken_candidate: str
    disposition: str = "kept"


@dataclass
class P6TickResult:
    utterances: list[Utterance]
    candidates: list[P6Candidate]
    spoken_text: str
    trace_record: dict[str, Any]
    published: bool


def detect_sim_alternative_loss(
    facts: RaceFacts,
    tool_rows: Sequence[Mapping[str, Any]],
) -> tuple[Optional[P6Candidate], Optional[str]]:
    """Sim margin sign: positive ``alternative_loss_s`` means the alt is slower; negative means faster."""
    if not facts.decision_fresh:
        return None, "brief_stale"
    loss, source = sim_seconds_from_rows(tool_rows)
    if loss is None:
        return None, source
    if loss == 0:
        return None, "sim_margin_zero"
    mag = abs(loss)
    if loss > 0:
        text = f"Alternative plan is about {mag:g} seconds slower on the sim."
    else:
        text = f"Alternative plan is about {mag:g} seconds faster on the sim."
    return (
        P6Candidate(
            "sim_alternative_loss",
            (f"alternative_loss_s={loss:g}", f"sim_source={source}"),
            text,
            disposition="kept",
        ),
        None,
    )


def collect_p6_candidates(
    facts: RaceFacts,
    *,
    tool_rows: Optional[Sequence[Mapping[str, Any]]] = None,
) -> tuple[list[P6Candidate], Optional[str]]:
    rows = list(tool_rows or ())
    candidate, reject_reason = detect_sim_alternative_loss(facts, rows)
    if candidate is not None:
        return [candidate], None
    return [], reject_reason


def build_proactive_trace_record(
    *,
    facts: RaceFacts,
    spoken_text: str,
    candidates: list[P6Candidate],
    utterances: list[Utterance],
    guards: dict[str, Any],
    session_uid: Optional[str] = None,
    lap: Optional[int] = None,
    fallback_reason: Optional[str] = None,
    llm_calls: Optional[Sequence[Mapping[str, Any]]] = None,
) -> dict[str, Any]:
    evidence = [f"policy:{row.topic}" for row in utterances if row.topic]
    for row in candidates:
        evidence.extend(row.evidence)
    live = facts.fact("live_lap")
    lap_value = lap
    if lap_value is None and live is not None and isinstance(live.value, (int, float)) and not isinstance(live.value, bool):
        lap_value = int(live.value)
    models: list[dict[str, str]] = []
    if any(row.detector_id == "sim_alternative_loss" for row in candidates):
        models.append({"name": "phase5_sim", "version": "alternative_loss_s"})
    detector_id = candidates[0].detector_id if candidates else None
    if detector_id is None and utterances:
        detector_id = utterances[0].topic or None
    return {
        "trace_id": new_trace_id(),
        "timestamp_utc": utc_now_iso(),
        "session_uid": session_uid or facts.session_uid,
        "lap": lap_value,
        "kind": "proactive_p6",
        "trigger": {
            "driver_text": "",
            "intent": "PROACTIVE",
            "detector_id": detector_id,
            "source": "p6_tick",
        },
        "telemetry_inputs": [],
        "tools_called": [],
        "models_used": models,
        "predicted_outcomes": [],
        "phase5_action": {
            "action": facts.action,
            "decision_fresh": facts.decision_fresh,
            "target_lap": facts.target_lap,
        },
        "evidence": evidence,
        "spoken_text": spoken_text,
        "guards": guards,
        "llm_calls": [dict(row) for row in llm_calls or ()],
        "candidates": [
            {
                "detector_id": row.detector_id,
                "evidence": list(row.evidence),
                "spoken_candidate": row.spoken_candidate,
                "disposition": row.disposition,
            }
            for row in candidates
        ],
        "fallback_reason": fallback_reason,
        "latencies": {
            "stt_ms": None,
            "ack_ms": None,
            "tts_ms": None,
            "speech_end_to_audio_ms": None,
            "orchestration_ms": None,
        },
    }


def run_p6_tick(
    previous: Optional[RaceFacts],
    facts: RaceFacts,
    dialogue: Dialogue,
    *,
    ptt_down: bool = False,
    tool_rows: Optional[Sequence[Mapping[str, Any]]] = None,
    shadow: Optional[bool] = None,
) -> Optional[P6TickResult]:
    """One P6 tick. Returns None when shadow mode is off or trace validation fails."""
    shadow_mode = p6_shadow_enabled() if shadow is None else shadow
    if not shadow_mode:
        return None
    tick_started = time.perf_counter()
    utterances = decide(previous, facts, dialogue, ptt_down)
    candidates, gate_reason = collect_p6_candidates(facts, tool_rows=tool_rows)
    spoken_parts = [row.text for row in utterances if row.text]
    proactive_candidate = candidates[0] if candidates and not spoken_parts else None
    if proactive_candidate is not None and not spoken_parts:
        spoken_raw = proactive_candidate.spoken_candidate
    else:
        spoken_raw = spoken_parts[0] if spoken_parts else ""
    phrase_out = apply_proactive_llm_phrasing(
        proactive_candidate,
        facts,
        fallback_draft=spoken_raw,
        tool_rows=tool_rows,
        tick_started=tick_started,
    )
    draft_line = phrase_out.draft_text or spoken_raw
    if phrase_out.dropped:
        candidate = ""
    else:
        candidate = phrase_out.spoken_text
    guarded = guard_phase5_text(candidate, facts) if candidate else ""
    phase5_rejected = bool(candidate) and guarded != candidate
    if phase5_rejected:
        spoken = "" if phrase_out.dropped else draft_line
        phase5_text = "rejected"
        grounding = "rejected" if p6_llm_phrasing_enabled() else "n/a"
    else:
        spoken = guarded
        if not p6_llm_phrasing_enabled():
            grounding = "n/a"
            phase5_text = "allowed" if spoken == candidate or not candidate else "held"
        elif phrase_out.grounding_passed:
            grounding = "passed"
            phase5_text = "allowed"
        elif phrase_out.llm_calls:
            grounding = "rejected"
            phase5_text = "allowed"
        else:
            grounding = "n/a"
            phase5_text = "allowed" if spoken == candidate or not candidate else "held"
    guards = {
        "phase5_text": phase5_text,
        "phase5_quote": "n/a",
        "grounding": grounding,
        "reason": phrase_out.selection_reason,
    }
    trace = build_proactive_trace_record(
        facts=facts,
        spoken_text=spoken,
        candidates=candidates,
        utterances=utterances,
        guards=guards,
        fallback_reason=gate_reason,
        llm_calls=phrase_out.llm_calls,
    )
    if validate_trace_record(trace):
        return None
    return P6TickResult(
        utterances=utterances,
        candidates=candidates,
        spoken_text=spoken,
        trace_record=trace,
        published=False,
    )


class P6TickThread:
    """Background ``engineer_v2_p6_tick`` thread (not for the UDP receive loop)."""

    def __init__(
        self,
        *,
        tick_s: float = DEFAULT_TICK_S,
        read_inputs: Callable[
            [],
            tuple[Optional[RaceFacts], RaceFacts, Dialogue, bool, Sequence[Mapping[str, Any]]],
        ],
        on_result: Optional[Callable[[P6TickResult], None]] = None,
        on_error: Optional[Callable[[BaseException], None]] = None,
    ) -> None:
        self._tick_s = max(0.05, float(tick_s))
        self._read_inputs = read_inputs
        self._on_result = on_result
        self._on_error = on_error
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._consecutive_errors = 0
        self._tick_errors = 0

    @property
    def tick_errors(self) -> int:
        return self._tick_errors

    @property
    def thread_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._consecutive_errors = 0
        self._thread = threading.Thread(target=self._loop, name="engineer_v2_p6_tick", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is None:
            return
        join_timeout = max(self._tick_s + 1.0, _STOP_JOIN_TIMEOUT_S)
        self._thread.join(timeout=join_timeout)
        if self._thread.is_alive():
            _LOG.warning(
                "engineer_v2_p6_tick thread still alive after stop(); join timed out after %ss",
                join_timeout,
            )
            return
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            delay = self._tick_s
            try:
                if p6_shadow_enabled():
                    previous, facts, dialogue, ptt_down, tool_rows = self._read_inputs()
                    result = run_p6_tick(
                        previous,
                        facts,
                        dialogue,
                        ptt_down=ptt_down,
                        tool_rows=tool_rows,
                        shadow=True,
                    )
                    if result is not None and self._on_result is not None:
                        self._on_result(result)
                self._consecutive_errors = 0
            except Exception as exc:
                self._consecutive_errors += 1
                self._tick_errors += 1
                _LOG.exception("engineer_v2_p6_tick iteration failed")
                if self._on_error is not None:
                    try:
                        self._on_error(exc)
                    except Exception:
                        _LOG.exception("engineer_v2_p6_tick on_error callback failed")
                if self._consecutive_errors >= 3:
                    delay = min(
                        self._tick_s * (2 ** min(self._consecutive_errors - 2, 4)),
                        _MAX_ERROR_BACKOFF_S,
                    )
            if self._stop.wait(delay):
                break


__all__ = [
    "DEFAULT_TICK_S",
    "P6Candidate",
    "P6TickResult",
    "P6TickThread",
    "build_proactive_trace_record",
    "collect_p6_candidates",
    "detect_sim_alternative_loss",
    "p6_shadow_enabled",
    "run_p6_tick",
]