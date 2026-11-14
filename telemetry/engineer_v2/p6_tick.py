"""P6 proactive tick loop — shadow mode first (ORCHESTRATOR_P6_DESIGN §6)."""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from telemetry.engineer_v2.contract import Dialogue, RaceFacts, Utterance
from telemetry.engineer_v2.conversation import guard_phase5_text
from telemetry.engineer_v2.policy import decide
from telemetry.engineer_v2.trace import new_trace_id, utc_now_iso, validate_trace_record

DEFAULT_TICK_S = 1.0
_SIM_ALT_LOSS_THRESHOLD_S = 2.0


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
    *,
    alternative_loss_s: Optional[float],
    threshold: float = _SIM_ALT_LOSS_THRESHOLD_S,
) -> Optional[P6Candidate]:
    if not facts.decision_fresh or alternative_loss_s is None:
        return None
    try:
        loss = float(alternative_loss_s)
    except (TypeError, ValueError):
        return None
    if loss < threshold:
        return None
    text = f"Alternative plan is about {loss:g} seconds slower on the sim."
    return P6Candidate(
        "sim_alternative_loss",
        (f"alternative_loss_s={loss:g}",),
        text,
    )


def collect_p6_candidates(
    facts: RaceFacts,
    *,
    alternative_loss_s: Optional[float] = None,
) -> list[P6Candidate]:
    out: list[P6Candidate] = []
    candidate = detect_sim_alternative_loss(facts, alternative_loss_s=alternative_loss_s)
    if candidate is not None:
        out.append(candidate)
    return out


def build_proactive_trace_record(
    *,
    facts: RaceFacts,
    spoken_text: str,
    candidates: list[P6Candidate],
    utterances: list[Utterance],
    guards: dict[str, Any],
    session_uid: Optional[str] = None,
    lap: Optional[int] = None,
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
        "llm_calls": [],
        "candidates": [
            {
                "detector_id": row.detector_id,
                "evidence": list(row.evidence),
                "spoken_candidate": row.spoken_candidate,
                "disposition": row.disposition,
            }
            for row in candidates
        ],
        "fallback_reason": None,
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
    alternative_loss_s: Optional[float] = None,
    shadow: Optional[bool] = None,
) -> Optional[P6TickResult]:
    """One P6 tick. Returns None when shadow mode is off or trace validation fails."""
    shadow_mode = p6_shadow_enabled() if shadow is None else shadow
    if not shadow_mode:
        return None
    utterances = decide(previous, facts, dialogue, ptt_down)
    candidates = collect_p6_candidates(facts, alternative_loss_s=alternative_loss_s)
    spoken_parts = [row.text for row in utterances if row.text]
    if candidates and not spoken_parts:
        spoken_parts = [candidates[0].spoken_candidate]
    spoken_raw = spoken_parts[0] if spoken_parts else ""
    spoken = guard_phase5_text(spoken_raw, facts) if spoken_raw else ""
    guards = {
        "phase5_text": "allowed" if spoken == spoken_raw or not spoken_raw else "held",
        "phase5_quote": "n/a",
        "grounding": "n/a",
        "reason": None,
    }
    trace = build_proactive_trace_record(
        facts=facts,
        spoken_text=spoken,
        candidates=candidates,
        utterances=utterances,
        guards=guards,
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
            tuple[Optional[RaceFacts], RaceFacts, Dialogue, bool, Optional[float]],
        ],
        on_result: Optional[Callable[[P6TickResult], None]] = None,
    ) -> None:
        self._tick_s = max(0.05, float(tick_s))
        self._read_inputs = read_inputs
        self._on_result = on_result
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="engineer_v2_p6_tick", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self._tick_s + 1.0)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            if p6_shadow_enabled():
                previous, facts, dialogue, ptt_down, alt_loss = self._read_inputs()
                result = run_p6_tick(
                    previous,
                    facts,
                    dialogue,
                    ptt_down=ptt_down,
                    alternative_loss_s=alt_loss,
                    shadow=True,
                )
                if result is not None and self._on_result is not None:
                    self._on_result(result)
            if self._stop.wait(self._tick_s):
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