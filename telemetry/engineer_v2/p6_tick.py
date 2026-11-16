"""P6 proactive tick loop — shadow mode first (ORCHESTRATOR_P6_DESIGN §6)."""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Sequence

from telemetry.engineer_v2.contract import Dialogue, Fact, RaceFacts, Utterance
from telemetry.engineer_v2.conversation import guard_phase5_text
from telemetry.engineer_v2.policy import decide, note_policy_spoken
from telemetry.engineer_v2.trace import new_trace_id, utc_now_iso, validate_trace_record
from telemetry.engineer_v2.model_facts import ModelFacts
from telemetry.engineer_v2.p6_cliff import cliff_laps_from_forecast_row, normalize_cliff_laps, render_cliff_candidate
from telemetry.engineer_v2.p6_phrase import apply_proactive_llm_phrasing, p6_llm_phrasing_enabled
from telemetry.engineer_v2.p6_grounding import proactive_results_grounded
from telemetry.engineer_v2.p6_render import format_sim_alternative_draft, round_sim_loss_for_speech, sim_spoken_magnitude
from telemetry.engineer_v2.tools_registry import forecast_beats_naive_from_e0
from telemetry.engineer_v2.undercut_speech import sim_seconds_from_rows

_LOG = logging.getLogger(__name__)

DEFAULT_TICK_S = 1.0
_MAX_ERROR_BACKOFF_S = 30.0
_STOP_JOIN_TIMEOUT_S = 5.0
FORECAST_TYRE_CLIFF_MAX_LAPS = 3
# Shadow trace may log near-cliff forecasts even when on-air speech stays gated to <= MAX.
FORECAST_TYRE_CLIFF_SHADOW_MAX_LAPS = 8


def p6_shadow_enabled() -> bool:
    return os.environ.get("F1_ENGINEER_V2_P6_SHADOW", "0").strip().lower() in ("1", "true", "yes", "on")


def p6_tick_enabled() -> bool:
    from telemetry.engineer_v2.p6_airgate import p6_live_enabled

    return p6_shadow_enabled() or p6_live_enabled()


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
    active_detector: Optional[str] = None
    air_decision: str = "shadow"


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
    loss_spoken = round_sim_loss_for_speech(loss)
    if loss_spoken == 0 or sim_spoken_magnitude(loss) is None:
        return None, "sim_margin_zero"
    text = format_sim_alternative_draft(loss)
    if not text:
        return None, "sim_margin_zero"
    return (
        P6Candidate(
            "sim_alternative_loss",
            (f"alternative_loss_s={loss_spoken:g}", f"sim_source={source}"),
            text,
            disposition="kept",
        ),
        None,
    )


def detect_forecast_tyre_cliff(
    facts: RaceFacts,
    model: Optional[ModelFacts] = None,
    *,
    tool_rows: Optional[Sequence[Mapping[str, Any]]] = None,
) -> tuple[Optional[P6Candidate], Optional[str]]:
    """Shadow until E0 artifact passes (``forecast_beats_naive_from_e0``)."""
    if not facts.decision_fresh:
        return None, "brief_stale"
    if model is None:
        return None, "model_facts_missing"
    cliff_fact = model.tyre_laps_to_cliff
    if cliff_fact is None or not cliff_fact.fresh or cliff_fact.value is None:
        return None, "forecast_missing"
    laps = normalize_cliff_laps(cliff_fact.value)
    if laps is None:
        return None, "forecast_invalid"
    if laps > FORECAST_TYRE_CLIFF_SHADOW_MAX_LAPS:
        return None, "cliff_band_clear"
    rows = tuple(tool_rows or ())
    if rows:
        row_laps = cliff_laps_from_forecast_row(rows)
        if row_laps is None:
            return None, "forecast_tool_missing"
        if row_laps != laps:
            return None, "forecast_tool_mismatch"
    e0_ok = forecast_beats_naive_from_e0()
    # On-air only inside the tight band when E0 passes; wider band still records shadow.
    on_air_band = laps <= FORECAST_TYRE_CLIFF_MAX_LAPS
    disposition = "kept" if (e0_ok and on_air_band) else "shadow"
    text = render_cliff_candidate(laps)
    band_tag = "on_air" if on_air_band else "shadow_trace"
    evidence = (
        f"tyre_laps_to_cliff={laps}",
        f"e0_gate={'passed' if e0_ok else 'blocked'}",
        f"cliff_band={band_tag}",
        "source=phase5_forecast",
    )
    return (
        P6Candidate("forecast_tyre_cliff", evidence, text, disposition=disposition),
        None,
    )


def collect_p6_candidates(
    facts: RaceFacts,
    *,
    tool_rows: Optional[Sequence[Mapping[str, Any]]] = None,
    model: Optional[ModelFacts] = None,
) -> tuple[list[P6Candidate], Optional[str]]:
    rows = list(tool_rows or ())
    candidates: list[P6Candidate] = []
    sim, sim_reason = detect_sim_alternative_loss(facts, rows)
    if sim is not None:
        candidates.append(sim)
    cliff, cliff_reason = detect_forecast_tyre_cliff(facts, model, tool_rows=rows)
    if cliff is not None:
        candidates.append(cliff)
    if candidates:
        return candidates, None
    return [], sim_reason or cliff_reason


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
    if any(row.detector_id == "forecast_tyre_cliff" for row in candidates):
        models.append({"name": "phase5_forecast", "version": "tyre_cliff"})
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


def _note_policy_proactive(
    dialogue: Dialogue,
    utterances: Sequence[Utterance],
    spoken: str,
    facts: RaceFacts,
) -> None:
    """Move policy re-alert baselines when a proactive policy line is spoken."""
    spoken_norm = " ".join(str(spoken).split())
    if not spoken_norm:
        return
    for utt in utterances:
        if not utt.text or not utt.facts_used:
            continue
        line = " ".join(utt.text.split())
        if line != spoken_norm and line not in spoken_norm and spoken_norm not in line:
            continue
        values: dict[str, Any] = {}
        for name in utt.facts_used:
            fact = getattr(facts, name, None)
            if isinstance(fact, Fact):
                values[name] = fact.value
        if values:
            note_policy_spoken(dialogue, utt, values=values)


def run_p6_tick(
    previous: Optional[RaceFacts],
    facts: RaceFacts,
    dialogue: Dialogue,
    *,
    ptt_down: bool = False,
    tool_rows: Optional[Sequence[Mapping[str, Any]]] = None,
    shadow: Optional[bool] = None,
    live: Optional[bool] = None,
    model: Optional[ModelFacts] = None,
    llm: Optional[Any] = None,
) -> Optional[P6TickResult]:
    """One P6 tick. Returns None when neither live nor shadow mode is active."""
    from telemetry.engineer_v2.p6_airgate import detector_air_decision, may_publish_on_air, p6_live_enabled

    shadow_mode = p6_shadow_enabled() if shadow is None else bool(shadow)
    live_mode = p6_live_enabled() if live is None else bool(live)
    if not shadow_mode and not live_mode:
        return None
    tick_started = time.perf_counter()
    utterances = decide(previous, facts, dialogue, ptt_down)
    candidates, gate_reason = collect_p6_candidates(facts, tool_rows=tool_rows, model=model)
    spoken_parts = [row.text for row in utterances if row.text]
    speakable = [row for row in candidates if row.disposition != "shadow"]
    proactive_candidate = None
    active_detector: Optional[str] = None
    if speakable and not spoken_parts:
        first = speakable[0]
        active_detector = first.detector_id
        if first.detector_id in ("sim_alternative_loss", "forecast_tyre_cliff"):
            proactive_candidate = first
        spoken_raw = first.spoken_candidate
    else:
        spoken_raw = spoken_parts[0] if spoken_parts else ""
    rows = tuple(tool_rows or ())
    phrase_out = apply_proactive_llm_phrasing(
        proactive_candidate,
        facts,
        fallback_draft=spoken_raw,
        tool_rows=tool_rows,
        tick_started=tick_started,
        llm=llm,
    )
    draft_line = phrase_out.draft_text or spoken_raw
    if phrase_out.dropped:
        candidate = ""
    else:
        candidate = phrase_out.spoken_text
    guarded = guard_phase5_text(candidate, facts) if candidate else ""
    phase5_rejected = bool(candidate) and guarded != candidate
    grounding_reason: Optional[str] = phrase_out.selection_reason
    if phase5_rejected:
        spoken = ""
        phase5_text = "rejected"
        grounding = "rejected"
        grounding_reason = grounding_reason or "phase5_guard"
    else:
        spoken = guarded
        phase5_text = "allowed" if spoken == candidate or not candidate else "held"
        if active_detector in ("sim_alternative_loss", "forecast_tyre_cliff") and spoken:
            if not rows:
                spoken = ""
                grounding = "rejected"
                grounding_reason = grounding_reason or "empty_tool_rows"
            elif proactive_results_grounded(
                spoken,
                rows,
                detector_id=active_detector,
                facts=facts.public(),
            ):
                grounding = "passed"
            else:
                spoken = ""
                grounding = "rejected"
                grounding_reason = grounding_reason or "grounding"
        elif spoken_parts:
            grounding = "n/a"
        elif p6_llm_phrasing_enabled() and phrase_out.grounding_passed and spoken:
            grounding = "passed"
        elif p6_llm_phrasing_enabled() and phrase_out.llm_calls:
            spoken = ""
            grounding = "rejected"
            grounding_reason = grounding_reason or "grounding"
        elif active_detector and not spoken:
            grounding = "rejected"
            grounding_reason = grounding_reason or "no_line"
        elif active_detector:
            grounding = "n/a"
        else:
            grounding = "n/a"
    if grounding == "rejected":
        spoken = ""
    proactive_cand = None
    if active_detector and candidates:
        proactive_cand = next((row for row in candidates if row.detector_id == active_detector), candidates[0])
    air_decision = detector_air_decision(active_detector, proactive_cand)
    published = may_publish_on_air(
        live_mode=live_mode,
        detector_id=active_detector,
        candidate=proactive_cand,
        spoken=spoken,
        grounding=grounding,
    )
    if spoken and spoken_parts and (published or not active_detector):
        _note_policy_proactive(dialogue, utterances, spoken, facts)
    guards = {
        "phase5_text": phase5_text,
        "phase5_quote": "n/a",
        "grounding": grounding,
        "reason": grounding_reason,
        "p6_air": air_decision,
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
    if tool_rows:
        traced = [
            row
            for row in tool_rows
            if isinstance(row, dict)
            and isinstance(row.get("name"), str)
            and isinstance(row.get("latency_ms"), (int, float))
            and isinstance(row.get("available"), bool)
            and isinstance(row.get("basis"), dict)
            and isinstance(row.get("result"), dict)
        ]
        if traced:
            trace["tools_called"] = traced
    if validate_trace_record(trace):
        return None
    return P6TickResult(
        utterances=utterances,
        candidates=candidates,
        spoken_text=spoken,
        trace_record=trace,
        published=published,
        active_detector=active_detector,
        air_decision=air_decision,
    )


class P6TickThread:
    """Background ``engineer_v2_p6_tick`` thread (not for the UDP receive loop)."""

    def __init__(
        self,
        *,
        tick_s: float = DEFAULT_TICK_S,
        read_inputs: Callable[
            ...,
            tuple[
                Optional[RaceFacts],
                RaceFacts,
                Dialogue,
                bool,
                Sequence[Mapping[str, Any]],
                Optional[ModelFacts],
            ],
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
                if p6_tick_enabled():
                    previous, facts, dialogue, ptt_down, tool_rows, model = self._read_inputs()
                    result = run_p6_tick(
                        previous,
                        facts,
                        dialogue,
                        ptt_down=ptt_down,
                        tool_rows=tool_rows,
                        model=model,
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
    "FORECAST_TYRE_CLIFF_MAX_LAPS",
    "FORECAST_TYRE_CLIFF_SHADOW_MAX_LAPS",
    "detect_forecast_tyre_cliff",
    "detect_sim_alternative_loss",
    "p6_shadow_enabled",
    "p6_tick_enabled",
    "run_p6_tick",
]