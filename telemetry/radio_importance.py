"""Importance gate for engineer-initiated radio.

Every lap still produces a score. The microphone opens only for a new 4 or 5.
Driver questions do not use this gate.
"""
from __future__ import annotations

import re
from typing import Any, Optional, Sequence

from telemetry.decision_engine import (
    DEFAULT_PIT_LOSS_MS,
    TYRE_AGE_BOX_START,
    WEAR_BOX_THRESHOLD,
)

SPEAK_AT = 4

# Lower index wins when two rules share a score.
_PRIORITY = (
    "repair",
    "box",
    "tyres_limit",
    "behind_close",
    "window",
    "pace_hold",
    "behind_gain",
    "manage_watch",
    "pace_noise",
)


def _f(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _secs(ms: float) -> str:
    return f"{ms / 1000.0:.1f}"


def gap_behind_ms(telemetry: Optional[dict[str, Any]]) -> Optional[float]:
    """Gap from the car one place behind. Their delta-to-car-in-front is that gap."""
    if not isinstance(telemetry, dict):
        return None
    cars = telemetry.get("cars_progress")
    if not isinstance(cars, list):
        return None
    rs = telemetry.get("race_state") if isinstance(telemetry.get("race_state"), dict) else {}
    lap = telemetry.get("lap") if isinstance(telemetry.get("lap"), dict) else {}
    pos = _f(rs.get("position"))
    if pos is None:
        pos = _f(lap.get("car_position"))
    if pos is None:
        return None
    target = int(pos) + 1
    for car in cars:
        if not isinstance(car, dict):
            continue
        try:
            if int(car.get("position")) != target:
                continue
        except (TypeError, ValueError):
            continue
        gap = _f(car.get("delta_to_car_in_front_ms"))
        if gap is None or gap <= 0:
            return None
        return gap
    return None


def push_gap_sample(
    history: Sequence[dict[str, Any]],
    lap: int,
    ahead_ms: Optional[float],
    behind_ms: Optional[float],
) -> list[dict[str, Any]]:
    kept = [h for h in history if isinstance(h, dict) and int(h.get("lap", -1)) != int(lap)]
    kept.append(
        {
            "lap": int(lap),
            "ahead_ms": ahead_ms,
            "behind_ms": behind_ms,
        }
    )
    return kept[-8:]


def observed_driver_controls(telemetry: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Current in-race controls only. No recommendation is invented here."""
    setup = {}
    if isinstance(telemetry, dict) and isinstance(telemetry.get("car_setup"), dict):
        setup = telemetry["car_setup"]
    return {
        "adjustable_on_track": ["brake_bias", "differential"],
        "adjustable_at_pit_stop_only": ["front_wing_aero"],
        "brake_bias": setup.get("brake_bias"),
        "front_wing_aero": setup.get("front_wing"),
        "differential_on_throttle": setup.get("on_throttle_diff"),
        "differential_off_throttle": setup.get("off_throttle_diff"),
        "recommended_adjustment": None,
    }


def gap_closed_ms(history: Sequence[dict[str, Any]], key: str) -> Optional[float]:
    """Positive when the gap shrank between the oldest and newest sample in the window."""
    pts = []
    for row in history:
        if not isinstance(row, dict):
            continue
        val = _f(row.get(key))
        if val is None:
            continue
        pts.append(val)
    if len(pts) < 2:
        return None
    window = pts[-5:]
    return window[0] - window[-1]


_HORIZON_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}


def question_horizon_laps(question: str) -> Optional[int]:
    """Lap count in a future question, such as 'in 5 laps' or 'in five laps'."""
    q = " ".join(str(question or "").lower().split())
    match = re.search(
        r"\b(?:in|next|after|within|over)\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+laps?\b",
        q,
    )
    if match is None:
        match = re.search(
            r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+laps?\b",
            q,
        )
    if match is None:
        return None
    token = match.group(1)
    laps = int(token) if token.isdigit() else _HORIZON_WORDS[token]
    if laps < 1 or laps > 30:
        return None
    return laps


def project_margin(question: str, brief: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Project a gap. None when the question is not a future margin.

    The other car's pace is the recent gap trend. Our pace shift comes from the
    model when next_lap_time_ms and the previous-lap baseline are both present.
    """
    q = " ".join(str(question or "").lower().split())
    horizon = question_horizon_laps(q)
    if horizon is None:
        return None
    if not any(word in q for word in ("behind", "ahead", "margin", "gap", "catch", "closing")):
        return None
    if any(word in q for word in ("behind", "back", "rear")):
        side = "behind"
    elif any(word in q for word in ("ahead", "front", "leader")):
        side = "ahead"
    else:
        side = "behind"
    key = "behind_ms" if side == "behind" else "ahead_ms"
    gaps = brief.get("gaps") if isinstance(brief.get("gaps"), dict) else {}
    current = _f(gaps.get(key))
    history = brief.get("gap_history") if isinstance(brief.get("gap_history"), list) else []
    points: list[tuple[int, float]] = []
    for row in history:
        if not isinstance(row, dict):
            continue
        val = _f(row.get(key))
        lap = row.get("lap")
        if val is None or lap is None:
            continue
        try:
            points.append((int(lap), val))
        except (TypeError, ValueError):
            continue
    rates: list[float] = []
    for (lap0, val0), (lap1, val1) in zip(points, points[1:]):
        step = lap1 - lap0
        if step <= 0:
            continue
        rates.append((val0 - val1) / step)
    recent = rates[-3:]
    close_per_lap = sum(recent) / len(recent) if recent else None
    preds = brief.get("predictions") if isinstance(brief.get("predictions"), dict) else {}
    pred_lap = _f(preds.get("next_lap_time_ms"))
    naive_lap = _f(preds.get("naive_next_lap_time_ms"))
    pace_delta = None
    if pred_lap is not None and naive_lap is not None:
        pace_delta = pred_lap - naive_lap
    adjusted = close_per_lap
    if adjusted is not None and pace_delta is not None:
        adjusted = adjusted + pace_delta if side == "behind" else adjusted - pace_delta
    projected = None
    caught = False
    if current is not None and adjusted is not None:
        projected = current - horizon * adjusted
        caught = projected <= 200
        if projected < 0:
            projected = 0.0
    return {
        "side": side,
        "horizon_laps": horizon,
        "current_ms": current,
        "close_per_lap_ms": adjusted,
        "projected_ms": projected,
        "caught": caught,
        "pace_delta_ms": pace_delta,
        "samples": len(recent),
    }


def score_importance(
    *,
    action: Optional[str],
    delta_previous_ms: Optional[float] = None,
    pace_delta_ms: Optional[float] = None,
    wear_delta: Optional[float] = None,
    tyre_age: Optional[float] = None,
    gap_ahead_ms: Optional[float] = None,
    gap_ahead_closed_ms: Optional[float] = None,
    gap_behind_ms: Optional[float] = None,
    gap_behind_gained_ms: Optional[float] = None,
    repair_reasons: Sequence[str] = (),
) -> dict[str, Any]:
    """Highest firing rule. Score 0 means nothing worth noting."""
    act = (action or "").upper()
    hits: list[dict[str, Any]] = []
    repairs = [str(r) for r in repair_reasons if r]

    if repairs:
        hits.append(
            {
                "score": 5,
                "code": "repair:" + "|".join(repairs),
                "line": "Box this lap. " + ". ".join(repairs) + ".",
            }
        )
    if act == "BOX":
        hits.append(
            {
                "score": 5,
                "code": "box",
                "line": "Box, box. This is the stop.",
            }
        )
    if (
        wear_delta is not None
        and tyre_age is not None
        and wear_delta >= WEAR_BOX_THRESHOLD
        and tyre_age >= TYRE_AGE_BOX_START
        and act != "BOX"
        and not repairs
    ):
        hits.append(
            {
                "score": 5,
                "code": "tyres_limit",
                "line": (
                    f"Tyres are past the cut. Age {int(tyre_age)}, "
                    f"wear plus {wear_delta:.1f} a lap."
                ),
            }
        )
    if (
        gap_behind_ms is not None
        and gap_behind_gained_ms is not None
        and gap_behind_ms <= 3500
        and gap_behind_gained_ms >= 200
    ):
        hits.append(
            {
                "score": 4,
                "code": "behind_close",
                "line": f"Car behind is closing. Gap is {_secs(gap_behind_ms)} seconds.",
            }
        )
    pit = float(DEFAULT_PIT_LOSS_MS)
    if (
        gap_ahead_ms is not None
        and gap_ahead_closed_ms is not None
        and (pit - 4000) <= gap_ahead_ms <= (pit + 4000)
        and gap_ahead_closed_ms >= 400
    ):
        hits.append(
            {
                "score": 4,
                "code": "window",
                "line": f"Pit window is close. Gap ahead is {_secs(gap_ahead_ms)} seconds.",
            }
        )
    pace_holding = pace_delta_ms is not None and pace_delta_ms <= 120
    if (
        wear_delta is not None
        and tyre_age is not None
        and wear_delta >= 1.2
        and tyre_age >= 8
        and pace_holding
        and act in ("STAY_OUT", "MANAGE_TYRES", "MANAGE TYRES")
        and act != "BOX"
        and not repairs
    ):
        hits.append(
            {
                "score": 4,
                "code": "pace_hold",
                "line": "Pace is holding with this wear. We can wait on the stop.",
            }
        )
    if (
        gap_behind_ms is not None
        and gap_behind_gained_ms is not None
        and 5000 <= gap_behind_ms <= 12000
        and gap_behind_gained_ms >= 300
    ):
        hits.append(
            {
                "score": 2,
                "code": "behind_gain",
                "line": (
                    f"Car behind gained {_secs(gap_behind_gained_ms)} "
                    f"and is {_secs(gap_behind_ms)} back."
                ),
            }
        )
    if (
        wear_delta is not None
        and tyre_age is not None
        and wear_delta >= 1.0
        and tyre_age >= 8
        and act in ("STAY_OUT", "MANAGE_TYRES", "MANAGE TYRES")
        and not pace_holding
    ):
        hits.append(
            {
                "score": 3,
                "code": "manage_watch",
                "line": "Tyres are wearing and the pace is slipping. Still staying out.",
            }
        )
    if delta_previous_ms is not None and 50 <= delta_previous_ms <= 200:
        hits.append(
            {
                "score": 1,
                "code": "pace_noise",
                "line": "A tenth off the last lap.",
            }
        )

    if not hits:
        return {"score": 0, "code": "quiet", "line": "", "reasons": []}

    def rank(hit: dict[str, Any]) -> tuple[int, int]:
        code = str(hit["code"]).split(":", 1)[0]
        try:
            pri = _PRIORITY.index(code)
        except ValueError:
            pri = len(_PRIORITY)
        return (int(hit["score"]), -pri)

    best = max(hits, key=rank)
    return {
        "score": int(best["score"]),
        "code": str(best["code"]),
        "line": str(best["line"]),
        "reasons": hits,
    }


def speak_allowed(importance: dict[str, Any], last_spoken: Optional[dict[str, Any]]) -> bool:
    """Speak a new 4 or 5. The same reason does not open the radio again."""
    score = int(importance.get("score") or 0)
    if score < SPEAK_AT:
        return False
    code = str(importance.get("code") or "")
    if not isinstance(last_spoken, dict):
        return True
    prev_code = str(last_spoken.get("code") or "")
    prev_score = int(last_spoken.get("score") or 0)
    if code != prev_code:
        return True
    return score > prev_score
