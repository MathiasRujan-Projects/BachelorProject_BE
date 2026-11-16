"""Publish unannounced-stop plan line without duplicating V1 pit radio."""
from __future__ import annotations

import re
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
) -> None:
    if not event:
        return
    v1_announced = False
    radio = v1_radio if isinstance(v1_radio, dict) else {}
    v1_line = str(radio.get("radio_line") or "")
    if radio.get("speak") and re.search(r"\b(box|pit|stop|confirmed)\b", v1_line, re.I):
        v1_announced = True
    payload = dict(event)
    wanted = driver_intent_wanted_compound(session_uid)
    if wanted:
        payload["driver_intent_compound"] = wanted
    line = new_plan_radio_line(payload)
    overlap = v1_recent_overlap(line, detector_id="unannounced_stop", session_uid=session_uid)
    if not v1_announced and not overlap:
        publish(
            {
                "lap": lap,
                "speak": True,
                "radio_line": line,
                "importance": 85,
                "radio_code": "strategy:new_plan",
            },
            kind="strategy",
            clock=clock,
        )
    clear_driver_intent(session_uid)