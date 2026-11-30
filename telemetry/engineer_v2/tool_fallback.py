"""Speak tool rows when the LLM path times out or fails grounding (Build 2.1 PR A)."""
from __future__ import annotations

import re
from typing import Any, Mapping, Optional, Sequence

from telemetry.engineer_v2.conversation import _finish, guard_phase5_text, speak_seconds
from telemetry.engineer_v2.contract import RaceFacts
from telemetry.engineer_v2.tools_race import build_race_field, compound_label, resolve_driver
from telemetry.engineer_v2.grounding_enrich import display_lap_time

_FALLBACK_SKIP_INTENTS = frozenset({"FULL_UPDATE"})


def _row(rows: Sequence[Mapping[str, Any]], name: str) -> Mapping[str, Any]:
    for row in rows:
        if str(row.get("name") or "") == name:
            return row
    return {}


def _result(row: Mapping[str, Any]) -> dict[str, Any]:
    block = row.get("result")
    return dict(block) if isinstance(block, dict) else {}


def _speak_driver_row(row: Mapping[str, Any]) -> Optional[str]:
    if not row.get("available"):
        return None
    res = _result(row)
    driver = res.get("driver") if isinstance(res.get("driver"), dict) else {}
    name = str(driver.get("name") or "").strip()
    pos = driver.get("position")
    if not name:
        return None
    bits = [f"{name} is P{pos}." if pos else f"{name} is in the session."]
    compound = driver.get("compound")
    if compound:
        bits.append(f"On {compound}.")
    last_ms = driver.get("last_lap_time_ms")
    if isinstance(last_ms, int):
        bits.append(f"Last lap {display_lap_time(last_ms)}.")
    return _finish(" ".join(bits))


def _speak_counterfactual(row: Mapping[str, Any]) -> Optional[str]:
    if not row.get("available"):
        return None
    res = _result(row)
    delta = res.get("delta_s")
    if not isinstance(delta, (int, float)):
        return None
    candidate = res.get("candidate") if isinstance(res.get("candidate"), dict) else {}
    pit_laps = candidate.get("pit_laps")
    if not isinstance(pit_laps, list):
        pit_laps = res.get("pit_laps") or []
    pit_laps = [int(lap) for lap in pit_laps if lap is not None]
    two_stop = bool(res.get("two_stop")) or len(pit_laps) >= 2
    label = "Two-stop" if two_stop else "One-stop"
    if pit_laps:
        if len(pit_laps) == 1:
            laps_bit = f"lap {pit_laps[0]}"
        else:
            laps_bit = " and ".join(str(lap) for lap in pit_laps)
    else:
        laps_bit = "the proposed stops"
    direction = "slower" if float(delta) > 0 else "faster"
    delta_spoken = f"{abs(float(delta)):.1f}"
    return _finish(
        f"{label}, laps {laps_bit}, about {delta_spoken} seconds {direction} than the current plan."
    )


def _speak_get_gap(row: Mapping[str, Any], *, question: str, intent: str) -> Optional[str]:
    if not row.get("available"):
        return None
    res = _result(row)
    ms = res.get("gap_ms")
    if ms is None:
        return None
    from telemetry.voice_talkback.query import gap_words

    seconds = gap_words(int(ms))
    to = str(res.get("to") or "")
    name = res.get("target_name")
    folded = question.lower()
    if intent == "GAP_LEADER" or to == "leader" or "leader" in folded:
        return _finish(f"Gap to the leader, {seconds}.")
    if name:
        return _finish(f"Gap to {name}, {seconds}.")
    if to == "behind":
        return _finish(f"Gap behind is {seconds}.")
    if to == "ahead":
        return _finish(f"Gap ahead is {seconds}.")
    pos = res.get("target_position")
    if pos:
        return _finish(f"Gap to P{pos}, {seconds}.")
    return _finish(f"Gap is {seconds}.")


def _speak_compare_lap(row: Mapping[str, Any]) -> Optional[str]:
    if not row.get("available"):
        return None
    res = _result(row)
    player_ms = (res.get("player") or {}).get("last_lap_time_ms")
    rival_ms = (res.get("rival") or {}).get("last_lap_time_ms")
    who = (res.get("rival") or {}).get("name") or "that car"
    if not isinstance(player_ms, int) or not isinstance(rival_ms, int):
        return None
    from telemetry.voice_talkback.player_lap_speech import _single_lap_compare_text

    return _finish(_single_lap_compare_text(player_ms, rival_ms, who))


def _speak_player_lap(row: Mapping[str, Any], question: str) -> Optional[str]:
    if not row.get("available"):
        return None
    res = _result(row)
    laps = res.get("laps") or []
    if not laps:
        return None
    folded = question.lower()
    if re.search(r"\b(behind|car behind)\b", folded) and re.search(r"\b(difference|delta|gap)\b", folded):
        return None
    last = laps[-1]
    ms = last.get("lap_time_ms")
    if not isinstance(ms, int):
        return None
    return _finish(f"Your last lap was {display_lap_time(ms)}.")


def _select_gap_row(
    tool_rows: Sequence[Mapping[str, Any]],
    *,
    question: str,
    intent: str,
) -> Mapping[str, Any]:
    from telemetry.engineer_v2.tool_orchestrator import _scoped_grounding_payload

    scoped = _scoped_grounding_payload(tool_rows, question=question, intent=intent)
    tools = scoped.get("tools") if isinstance(scoped.get("tools"), list) else []
    for chunk in tools:
        if isinstance(chunk, dict) and str(chunk.get("name") or "") == "get_gap":
            name = "get_gap"
            for row in tool_rows:
                if str(row.get("name") or "") == name:
                    res = row.get("result") if isinstance(row.get("result"), dict) else {}
                    chunk_res = chunk.get("result") if isinstance(chunk.get("result"), dict) else {}
                    if str(res.get("to") or "") == str(chunk_res.get("to") or ""):
                        return row
    for row in tool_rows:
        if str(row.get("name") or "") == "get_gap":
            return row
    return {}


def compose_tool_fallback(
    question: str,
    intent: str,
    tool_rows: Sequence[Mapping[str, Any]],
    *,
    snapshot: Mapping[str, Any],
    brief: Mapping[str, Any],
) -> Optional[str]:
    if intent in _FALLBACK_SKIP_INTENTS:
        return None
    if intent in ("RIVAL_LAP_DELTA", "OPPONENT_LAP", "LAP_TIME_AHEAD", "PACE_AHEAD"):
        compare_row = _row(tool_rows, "compare_lap_times")
        spoken_compare = _speak_compare_lap(compare_row)
        if spoken_compare and intent == "RIVAL_LAP_DELTA":
            return spoken_compare
        row = _row(tool_rows, "opponent_recent_laps")
        if row.get("available"):
            res = _result(row)
            dname = res.get("driver_name") or res.get("name")
            laps = res.get("laps") or res.get("cars")
            if isinstance(laps, list) and laps:
                last = laps[-1] if isinstance(laps[-1], dict) else None
                if last and isinstance(last.get("lap_time_ms"), int):
                    who = dname or "That car"
                    return _finish(f"{who}'s last lap was {display_lap_time(int(last['lap_time_ms']))}.")
        return None
    gap_row = _select_gap_row(tool_rows, question=question, intent=intent)
    if gap_row:
        spoken = _speak_get_gap(gap_row, question=question, intent=intent)
        if spoken:
            return spoken
    for name, speaker in (
        ("get_driver", _speak_driver_row),
        ("evaluate_stop_counterfactual", _speak_counterfactual),
    ):
        row = _row(tool_rows, name)
        if row:
            spoken = speaker(row)
            if spoken:
                return spoken
    if re.search(r"\b(undercut|overcut)\b", question, re.I):
        row = _row(tool_rows, "evaluate_overtake_strategy") or _row(tool_rows, "v1_bridge_answer")
        if row.get("available"):
            res = _result(row)
            text = res.get("text") or res.get("spoken")
            if isinstance(text, str) and text.strip():
                return _finish(text.strip())
    row = _row(tool_rows, "get_player_lap_history")
    if row:
        spoken = _speak_player_lap(row, question)
        if spoken:
            return spoken
    field = build_race_field(snapshot, brief)
    if re.search(r"\b(hamilton|verstappen|leclerc|sainz|norris|stroll)\b", question, re.I):
        car, kind, _ = resolve_driver(question, field)
        if car and kind not in ("missing", "ambiguous", "team_ambiguous") and not car.get("player"):
            name = car.get("name") or "That driver"
            pos = car.get("position")
            comp = compound_label(car.get("compound_actual"))
            lap_ms = car.get("last_lap_time_ms")
            bits = [f"{name} is P{pos}." if pos else f"{name} is in the session."]
            if comp:
                bits.append(f"On {comp}.")
            if isinstance(lap_ms, int):
                bits.append(f"Last lap {display_lap_time(lap_ms)}.")
            return _finish(" ".join(bits))
    return None


def fallback_utterance_for_turn(
    question: str,
    intent: str,
    tool_rows: Sequence[Mapping[str, Any]],
    facts: RaceFacts,
    dialogue: Any,
    snapshot: Mapping[str, Any],
    brief: Mapping[str, Any],
    shadow: Optional[Mapping[str, Any]],
    reason: str,
    *,
    conversation_fallback: Any,
) -> str:
    from telemetry.engineer_v2.multipart_compose import compose_multipart_answer
    from telemetry.engineer_v2.request_slots import answer_language, extract_request_slots
    from telemetry.engineer_v2.tool_orchestrator import (
        _enrich_tool_rows_for_grounding,
        tool_results_grounded,
    )

    slots = extract_request_slots(question)
    if slots and tool_rows:
        multipart = compose_multipart_answer(slots, tool_rows, language=answer_language(question))
        if multipart:
            ground = _enrich_tool_rows_for_grounding(tool_rows)
            facts_map = facts.public() if hasattr(facts, "public") else {}
            if tool_results_grounded(
                multipart, ground, facts=facts_map, question=question, intent=intent
            ):
                return polish_driver_speech(multipart, facts)

    composed = compose_tool_fallback(question, intent, tool_rows, snapshot=snapshot, brief=brief)
    if composed and tool_rows:
        ground = _enrich_tool_rows_for_grounding(tool_rows)
        facts_map = facts.public() if hasattr(facts, "public") else {}
        if tool_results_grounded(
            composed, ground, facts=facts_map, question=question, intent=intent
        ):
            return polish_driver_speech(composed, facts)

    try:
        from telemetry.voice_talkback.context import build_context
        from telemetry.voice_talkback.fast_path import try_rules_fast_answer

        if len(slots) <= 1:
            ctx = build_context(snapshot, brief, shadow)
            fast = try_rules_fast_answer(question, ctx, facts=facts)
            if fast is not None and fast.text and intent not in _FALLBACK_SKIP_INTENTS:
                pin = {
                    "RIVAL_LAP_DELTA",
                    "GAP_TARGET",
                    "GAP_LEADER",
                    "GAP_TREND",
                    "OPPONENT_LAP",
                    "FASTEST_LAP",
                    "TARGET_LAP_TIME",
                    "DAMAGE_STATUS",
                    "TYRE_STATUS",
                }
                if intent in pin and fast.intent and fast.intent != intent:
                    fast = None
                if fast is not None and fast.text:
                    return polish_driver_speech(fast.text.strip(), facts)
    except Exception:
        pass

    if intent == "FULL_UPDATE" and reason in ("grounding", "timeout", "phase5_text"):
        from telemetry.engineer_v2.conversation import _render
        from telemetry.engineer_v2.llm import UNKNOWN

        draft = _render(UNKNOWN, question, facts, dialogue, snapshot)
        return polish_driver_speech(draft.text, facts)

    text = conversation_fallback(question, facts, dialogue, snapshot, intent, reason)
    return polish_driver_speech(text, facts)


_CLAUSE_SUBS = (
    (re.compile(r"\btie[- ]margin between\b[^.!?]*[.!?]?", re.I), ""),
    (re.compile(r"\bbest mode\b[^.!?]*min[_ ]mode[_ ]score[^.!?)]*(?:\([^)]*\))?[^.!?]*[.!?]?", re.I), ""),
    (re.compile(r"\bbelow min[_ ]mode[_ ]score\s*\([^)]*\)[^.!?]*[.!?]?", re.I), ""),
    (re.compile(r"\blap is not green\b[^.!?]*[.!?]?", re.I), ""),
    (re.compile(r"\bhighest score among applicable modes\s*\([^)]*\)[.!?]?", re.I), ""),
    (re.compile(r"\bthe strategy call is not current[.!?]?", re.I), ""),
    (re.compile(r"\bthe last strategy call is not current[.!?]?", re.I), ""),
    (re.compile(r"\bon the sim(?:ulation)?\b[.!?]?", re.I), ""),
    (re.compile(r"\bthe sim\b[.!?]?", re.I), ""),
    (re.compile(r"\bridge(?:\s+model)?[.!?]?", re.I), ""),
    (re.compile(r"\b\d+\s+milliseconds(?:\s+per\s+lap)?[.!?]?", re.I), ""),
    (re.compile(r"\bmilliseconds?\b", re.I), ""),
)


def scrub_engineer_internals(text: str) -> str:
    from telemetry.decision_reason_speech import scrub_internal_decision_sentences

    out = str(text or "")
    for pattern, repl in _CLAUSE_SUBS:
        out = pattern.sub(repl, out)
    out = scrub_internal_decision_sentences(out)
    out = re.sub(r"\s*\(\d+\.\d+\)\s*", " ", out)
    out = re.sub(r"\s+\d{1,4}\)\s*", " ", out)
    out = re.sub(r"\s+([.!?])", r"\1", out)
    return " ".join(out.split())


def polish_driver_speech(
    text: str,
    facts: RaceFacts,
    *,
    strategy: Optional[dict[str, Any]] = None,
) -> str:
    from telemetry.driver_tyre_speech import replace_c_codes_in_text
    from telemetry.engineer_v2.conversation import guard_phase5_text
    from telemetry.spoken_text import normalize_raw_lap_times_in_text, scrub_phase_labels_in_radio

    shaped = normalize_raw_lap_times_in_text(scrub_phase_labels_in_radio(scrub_engineer_internals(text)))
    shaped = replace_c_codes_in_text(shaped, session_uid=facts.session_uid, strategy=strategy)
    guarded = guard_phase5_text(shaped, facts)
    return guarded


__all__ = [
    "compose_tool_fallback",
    "fallback_utterance_for_turn",
    "polish_driver_speech",
    "scrub_engineer_internals",
]