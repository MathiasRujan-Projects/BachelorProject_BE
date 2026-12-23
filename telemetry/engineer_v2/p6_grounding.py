"""Proactive P6 grounding — spoken numbers must match tool values after speech rounding."""
from __future__ import annotations

import json
from typing import Any, Mapping, Optional, Sequence

from telemetry.engineer_v2.llm import _claims_supported
from telemetry.engineer_v2.p6_cliff import cliff_laps_from_forecast_row
from telemetry.engineer_v2.p6_render import round_sim_loss_for_speech, sim_spoken_magnitude
from telemetry.engineer_v2.speech_numbers import spoken_numeric_unparsed, spoken_numeric_values
from telemetry.engineer_v2.tool_orchestrator import _flatten_tool_payloads
from telemetry.engineer_v2.undercut_speech import sim_seconds_from_rows

_PROACTIVE_DETECTORS = frozenset({"sim_alternative_loss", "forecast_tyre_cliff"})


def proactive_results_grounded(
    spoken: str,
    tool_rows: Sequence[Mapping[str, Any]],
    *,
    detector_id: str,
    facts: Optional[Mapping[str, Any]] = None,
) -> bool:
    """Ground proactive sim/cliff lines against rounded tool figures."""
    text = " ".join(str(spoken or "").split())
    if not text or detector_id not in _PROACTIVE_DETECTORS:
        return False
    if not tool_rows:
        return False
    allowed: dict[str, Any] = dict(_flatten_tool_payloads(tool_rows))
    if detector_id == "sim_alternative_loss":
        raw, _source = sim_seconds_from_rows(tool_rows)
        if raw is None:
            return False
        mag = sim_spoken_magnitude(raw)
        if mag is None:
            return False
        rounded = round_sim_loss_for_speech(raw)
        allowed["alternative_loss_s"] = rounded
        allowed["alternative_loss_magnitude"] = mag
        for value in spoken_numeric_values(text):
            if round(float(value), 1) != float(mag):
                return False
    elif detector_id == "forecast_tyre_cliff":
        laps = cliff_laps_from_forecast_row(tool_rows)
        if laps is None:
            return False
        allowed["tyre_laps_to_cliff"] = laps
        for value in spoken_numeric_values(text):
            if int(round(float(value))) != laps:
                return False
    else:
        return False
    if spoken_numeric_unparsed(text):
        return False
    for value in spoken_numeric_values(text):
        if not _value_in_allowed(allowed, value):
            return False
    try:
        corpus = json.dumps(allowed, default=str, ensure_ascii=True).lower()
    except (TypeError, ValueError):
        corpus = str(allowed).lower()
    facts_map = dict(facts or {})
    facts_map.update(allowed)
    if not _claims_supported(text, corpus):
        return False
    return True


def _value_in_allowed(allowed: Mapping[str, Any], target: float) -> bool:
    from telemetry.engineer_v2.llm import _has_number

    return _has_number(allowed, target)


def grounding_accepted(guards: Mapping[str, Any]) -> bool:
    grounding = str(guards.get("grounding") or "")
    phase5_text = str(guards.get("phase5_text") or "")
    if grounding != "passed":
        return False
    if phase5_text == "rejected":
        return False
    return True


__all__ = [
    "grounding_accepted",
    "proactive_results_grounded",
]