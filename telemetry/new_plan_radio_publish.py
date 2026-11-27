"""Publish unannounced-stop plan line without duplicating V1 pit radio."""
from __future__ import annotations

import hashlib
from typing import Any, Mapping, Optional

from telemetry.engineer_v2.p6_dedupe import v1_recent_overlap
from telemetry.strategy_sim import new_plan_radio_line
from telemetry.voice_talkback.driver_intent import clear_driver_intent, driver_intent_wanted_compound


def stop_confirmation_event_id(
    *,
    session_uid: Optional[str],
    lap: int,
    compound: Any,
) -> str:
    raw = "|".join(
        [
            "strategy:new_plan",
            str(session_uid or ""),
            str(int(lap)),
            str(compound if compound is not None else ""),
        ]
    )
    return "evt_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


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
    line = new_plan_radio_line(payload, labels=payload.get("tyre_labels") if isinstance(payload.get("tyre_labels"), dict) else None)
    overlap = v1_recent_overlap(line, detector_id="unannounced_stop", session_uid=session_uid)
    if not overlap:
        compound = payload.get("compound")
        event_id = stop_confirmation_event_id(session_uid=session_uid, lap=lap, compound=compound)
        publish(
            {
                "lap": lap,
                "live_lap": lap + 1,
                "speak": True,
                "radio_line": line,
                "importance": 85,
                "radio_code": "strategy:new_plan",
                "session_uid": session_uid,
                "event_id": event_id,
                "context": {"stint_compound": compound, "stop_lap": lap},
            },
            kind="strategy",
            clock=clock,
            allow_speak=allow_speak,
        )
    clear_driver_intent(session_uid)