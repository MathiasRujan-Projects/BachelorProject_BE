"""Publish unannounced-stop plan line without duplicating V1 pit radio."""
from __future__ import annotations

from typing import Any, Mapping, Optional

from telemetry.engineer_v2.p6_dedupe import v1_recent_overlap
from telemetry.strategy_sim import new_plan_radio_line
from telemetry.voice_talkback.driver_intent import clear_driver_intent, driver_intent_wanted_compound


def maybe_publish_new_plan_radio(
    *,
    lap: int,
    event: Mapping[str, Any],
    v1_radio: Optional[Mapping[str, Any]],
    session_uid: Optional[str],
    publish: Any,
    clock: Any,
    allow_speak: bool = True,
) -> None:
    if not event:
        return
    payload = dict(event)
    wanted = driver_intent_wanted_compound(session_uid)
    if wanted:
        payload["driver_intent_compound"] = wanted
    line = new_plan_radio_line(payload)
    overlap = v1_recent_overlap(line, detector_id="unannounced_stop", session_uid=session_uid)
    if not overlap:
        publish(
            {
                "lap": lap,
                "live_lap": lap + 1,
                "speak": True,
                "radio_line": line,
                "importance": 85,
                "radio_code": "strategy:new_plan",
                "session_uid": session_uid,
            },
            kind="strategy",
            clock=clock,
            allow_speak=allow_speak,
        )
    clear_driver_intent(session_uid)