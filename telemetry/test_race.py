"""Fifteen-lap radio test. Same importance gate as a live race, no OpenAI call."""
from __future__ import annotations

from typing import Any, Optional
from pathlib import Path

from telemetry.race_brief import commit_radio, plan_radio

TEST_LAPS = 15
TEST_SESSION = "test-15"

# lap, action, delta_ms, pace_ms, wear, age, ahead_ms, behind_ms, reason, compound, fuel_kg, wear_pct
_ROWS = (
    (1, "STAY_OUT", 100, 40, 0.3, 2, 28000, 8000, None, "medium", 42.0, 8),
    (2, "STAY_OUT", 80, 40, 0.4, 3, 27500, 7600, None, "medium", 40.4, 10),
    (3, "STAY_OUT", 80, 40, 0.5, 4, 27000, 7200, None, "medium", 38.8, 12),
    (4, "STAY_OUT", 80, 50, 0.7, 6, 26500, 6800, None, "medium", 37.2, 15),
    (5, "STAY_OUT", 40, 80, 1.3, 9, 25000, 6400, "pace is holding", "medium", 35.6, 18),
    (6, "STAY_OUT", 40, 80, 1.4, 10, 24500, 6000, "pace is holding", "medium", 34.0, 20),
    (7, "STAY_OUT", 40, 80, 1.5, 11, 24000, 5400, "pace is holding", "medium", 32.4, 23),
    (8, "STAY_OUT", 40, 80, 1.6, 12, 19000, 4600, "window open", "medium", 30.8, 25),
    (9, "STAY_OUT", 40, 90, 1.8, 13, 18500, 3200, "car behind closing", "medium", 29.2, 27),
    (10, "BOX", 200, 220, 2.2, 14, 18000, 3000, "tyres are done", "medium", 27.6, 30),
    (11, "STAY_OUT", 120, 40, 0.2, 0, 9000, 14000, "out lap", "hard", 26.2, 2),
    (12, "STAY_OUT", 80, 40, 0.3, 1, 8500, 11000, None, "hard", 24.8, 3),
    (13, "STAY_OUT", 60, 50, 0.4, 2, 8000, 9000, None, "hard", 23.4, 5),
    (14, "STAY_OUT", 50, 50, 0.5, 3, 7600, 7000, None, "hard", 22.0, 6),
    (15, "STAY_OUT", 40, 60, 0.6, 4, 7200, 3200, "car behind closing", "hard", 20.6, 8),
)


def _controls() -> dict[str, Any]:
    return {
        "adjustable_on_track": ["brake_bias", "differential"],
        "adjustable_at_pit_stop_only": ["front_wing_aero"],
        "brake_bias": 56,
        "front_wing_aero": 8,
        "differential_on_throttle": 55,
        "differential_off_throttle": 50,
        "recommended_adjustment": None,
    }


def build_test_race() -> list[dict[str, Any]]:
    """One brief per lap. Speak only when the importance gate opens."""
    brief: dict[str, Any] = {}
    laps: list[dict[str, Any]] = []
    for lap, action, delta, pace, wear, age, ahead, behind, reason, compound, fuel, wear_pct in _ROWS:
        brief = plan_radio(
            brief,
            lap=lap,
            live_lap=lap,
            session_uid=TEST_SESSION,
            vehicle_idx=3,
            action=action,
            decision_reason=reason,
            delta_previous_ms=delta,
            pace_delta_ms=pace,
            wear_delta=wear,
            tyre_age=age,
            gap_ahead_ms=ahead,
            gap_behind_ms=behind,
            gap_leader_ms=ahead + 2500,
            driver_controls=_controls(),
            tyres={"wear_delta_avg": wear, "tyre_age_at_start": age, "compound": compound},
            fuel={"fuel_in_tank_kg": fuel},
            pace={"delta_previous_lap_ms": delta, "pace_delta_from_stint_baseline_ms": pace},
        )
        laps.append(
            {
                "lap": lap,
                "total_laps": TEST_LAPS,
                "action": brief.get("action"),
                "importance": brief.get("importance"),
                "speak": bool(brief.get("speak")),
                "radio_code": brief.get("radio_code"),
                "radio_line": brief.get("radio_line") or "",
                "decision_reason": brief.get("decision_reason"),
                "gap_ahead_ms": ahead,
                "gap_behind_ms": behind,
                "gap_leader_ms": ahead + 2500,
                "tyre_age": age,
                "wear_pct": wear_pct,
                "compound": compound,
                "fuel_kg": fuel,
                "last_lap_ms": 80500 + int(delta),
                "in_pit": lap == 10,
                "brief": brief,
            }
        )
    return laps


def public_test_race() -> dict[str, Any]:
    laps = []
    for row in build_test_race():
        view = dict(row)
        view.pop("brief", None)
        laps.append(view)
    return {"laps": laps, "total_laps": TEST_LAPS, "lap_ms": 80500}


def commit_test_lap(lap: int, path: Optional[Path] = None) -> dict[str, Any]:
    """Store this lap's brief so a driver question answers from the test, not a live race."""
    for row in build_test_race():
        if int(row["lap"]) == int(lap):
            commit_radio(row["brief"], path)
            return {"lap": int(lap), "speak": bool(row["speak"]), "radio_line": row["radio_line"]}
    raise ValueError(f"lap {lap} is outside the 15-lap test")
