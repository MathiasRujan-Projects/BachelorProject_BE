"""Fixture rows/session for P6-9 live eval (mock session only)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from telemetry.engineer_v2.context import RaceContextBuilder, frame_inputs, load_mock_session
from telemetry.engineer_v2.contract import Fact, RaceFacts
from telemetry.engineer_v2.model_facts import ModelFacts
from telemetry.engineer_v2.model_facts import merge_beside_race_facts
from telemetry.session_lifecycle import LIVE_CONFIRMED


def proactive_picker_facts() -> RaceFacts:
    """Stable facts without policy utterances conflicting with P6 picker."""
    return RaceFacts(
        session_uid="race-p6-eval",
        lifecycle_phase=LIVE_CONFIRMED,
        bound_to_session=True,
        live_lap=Fact(18, "observed_udp", True, "laps"),
        decision_fresh=True,
        action="STAY_OUT",
        target_lap=35,
    )


def _prepare_brief(brief: dict[str, Any], now: datetime) -> dict[str, Any]:
    from telemetry.engineer_v2.context import _prepare_brief

    return _prepare_brief(brief, now)


def race_facts_for_frame(frame_index: int) -> RaceFacts:
    frames = load_mock_session()["frames"]
    idx = max(0, min(len(frames) - 1, int(frame_index)))
    telemetry, brief, shadow = frame_inputs(frames[idx])
    built = RaceContextBuilder().build(telemetry, brief, shadow)
    composed = merge_beside_race_facts(built, brief=brief, telemetry=telemetry, shadow=shadow)
    return composed.race


def proactive_eval_model(*, laps_to_cliff: int = 2) -> ModelFacts:
    return ModelFacts(
        tyre_laps_to_cliff=Fact(laps_to_cliff, "phase5_forecast", True, "laps"),
    )


def proactive_picker_tool_rows() -> list[dict[str, Any]]:
    """Sim + cliff tool rows so both detectors exist; sim usually wins the tick."""
    frames = load_mock_session()["frames"]
    frame = next(f for f in frames if f.get("id") == "green_p6_gap_2_5")
    telemetry, brief, shadow = frame_inputs(frame)
    brief = dict(brief)
    strategy = dict(brief.get("strategy") or {})
    strategy.update(
        {
            "available": True,
            "plan": "lap 35 C4",
            "alternative": "lap 32 C4",
            "alternative_loss_s": 2.4,
            "target_lap": 35,
            "total_laps": 66,
            "recommended_tyre": "mediums",
        }
    )
    brief["strategy"] = strategy
    brief["action"] = "STAY_OUT"
    brief["radio_action"] = "STAY_OUT"
    brief = _prepare_brief(brief, datetime.now(timezone.utc))
    return [
        {
            "name": "strategy_alternatives",
            "available": True,
            "basis": {"decision_fresh": True},
            "result": {
                "alternative_loss_s": 2.4,
                "plan": strategy["plan"],
                "alternative": strategy["alternative"],
                "source": "brief",
            },
        },
        {
            "name": "forecast_outlook",
            "available": True,
            "result": {"tyre_laps_to_cliff": 2, "beats_naive": True},
        },
    ]


__all__ = [
    "proactive_eval_model",
    "proactive_picker_facts",
    "proactive_picker_tool_rows",
    "race_facts_for_frame",
]