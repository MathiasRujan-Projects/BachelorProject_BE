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
# A score of 5 may be said again on a later lap (the driver has not acted yet).
# It is not said again on the same lap: the in-lap pulse re-scores every few seconds.
LEAD_LAPS = 2
# Same driving instruction is not said again until the stint has moved on.
MODE_GAP = 6
_MODES = {"push", "manage_tyres", "manage_fuel", "attack", "defend", "pace_hold", "pace_drop"}
PACE_DROP_MS = 800
PACE_OFF_STINT_MS = 400
AHEAD_RANGE_MS = 1_500
DEFEND_RANGE_MS = 5_000
# One lap that closes by this much is already the "worth saying" gap rule.
# A smaller single step is noise until another observation agrees.
TREND_CLEAR_MS = 200.0
# Steps inside this band are sample wobble, not a direction.
TREND_NOISE_MS = 120.0

# Lower index wins when two rules share a score.
# Critical, then a pit call that is happening now, then a one-lap fact that would
# otherwise be lost, then a driving mode, then a pit window that is still laps away.
_PRIORITY = (
    "repair",
    "box",
    "tyres_limit",
    "fuel_critical",
    "pit_window_now",
    "position_lead",
    "pace_hold",
    "push",
    "attack",
    "defend",
    "manage_tyres",
    "manage_fuel",
    "ahead_close",
    "behind_close",
    "pace_drop",
    "pit_window_far",
    "window",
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


def _gap_points(history: Sequence[dict[str, Any]], key: str) -> list[float]:
    pts = []
    for row in history:
        if not isinstance(row, dict):
            continue
        val = _f(row.get(key))
        if val is None:
            continue
        pts.append(val)
    return pts


def gap_closed_ms(history: Sequence[dict[str, Any]], key: str) -> Optional[float]:
    """Positive when the gap shrank between the oldest and newest sample in the window."""
    pts = _gap_points(history, key)
    if len(pts) < 2:
        return None
    window = pts[-5:]
    return window[0] - window[-1]


def confirmed_close_ms(history: Sequence[dict[str, Any]], key: str) -> Optional[float]:
    """Positive when the gap shrank as a trend, not as one noisy sample.

    A single step of at least ``TREND_CLEAR_MS`` still counts, so one clear lap
    of closing is unchanged. A step that small on its own, a run of wobble, or
    a move the next sample gives back does not. The latest sample opening by a
    clear step means the gap is not closing now.
    """
    pts = _gap_points(history, key)
    if len(pts) < 2:
        return None
    window = pts[-5:]
    steps = [window[i] - window[i + 1] for i in range(len(window) - 1)]
    if steps[-1] <= -TREND_CLEAR_MS:
        return 0.0
    folded: list[float] = []
    index = 0
    while index < len(steps):
        nxt = steps[index + 1] if index + 1 < len(steps) else None
        if nxt is not None and steps[index] * nxt < 0:
            residual = steps[index] + nxt
            if abs(residual) > TREND_NOISE_MS:
                folded.append(residual)
            index += 2
            continue
        folded.append(steps[index])
        index += 1
    if folded and folded[-1] <= -TREND_CLEAR_MS:
        return 0.0
    closes = [step for step in folded if step >= TREND_CLEAR_MS]
    supporting = [step for step in folded if TREND_NOISE_MS < step < TREND_CLEAR_MS]
    if not closes and len(supporting) < 2:
        return 0.0
    return float(sum(step for step in folded if step > 0))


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


def gap_band(ms: float) -> str:
    """Coarse gap bucket. A smaller bucket is a closer car."""
    seconds = ms / 1000.0
    if seconds <= 0.8:
        return "0.8"
    if seconds <= 1.5:
        return "1.5"
    if seconds <= 2.5:
        return "2.5"
    return "3.5"


def _tighter(new: Any, old: Any) -> bool:
    try:
        return float(new) < float(old)
    except (TypeError, ValueError):
        return False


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
    position: Optional[int] = None,
    lead_since: Optional[int] = None,
    lap: Optional[int] = None,
    pitted: bool = False,
    fuel_margin_laps: Optional[float] = None,
    battle: Optional[dict[str, Any]] = None,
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
    if act == "BOX" and not pitted:
        hits.append(
            {
                "score": 5,
                "code": "box",
                "line": "Box, box. This is the stop.",
                "token": "box",
            }
        )
    if (
        wear_delta is not None
        and tyre_age is not None
        and wear_delta >= WEAR_BOX_THRESHOLD
        and tyre_age >= TYRE_AGE_BOX_START
        and act != "BOX"
        and not repairs
        and not pitted
    ):
        hits.append(
            {
                "score": 5,
                "code": "tyres_limit",
                "line": (
                    f"Tyres are past the cut. Age {int(tyre_age)}, "
                    f"wear plus {wear_delta:.1f} a lap."
                ),
                "token": "limit",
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
                "token": gap_band(gap_behind_ms),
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
                "token": gap_band(gap_ahead_ms),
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
                "token": "hold",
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
    if fuel_margin_laps is not None and fuel_margin_laps < 0 and not pitted:
        hits.append(
            {
                "score": 5,
                "code": "fuel_critical",
                "line": "Fuel is critical. Save fuel now.",
                "token": "critical",
            }
        )
    elif act == "MANAGE_FUEL" and not pitted:
        hits.append(
            {
                "score": 4,
                "code": "manage_fuel",
                "line": "Fuel saving now.",
                "token": "MANAGE_FUEL",
            }
        )
    if act == "PUSH" and not pitted:
        hits.append(
            {
                "score": 4,
                "code": "push",
                "line": "Push now. Maximum pace.",
                "token": "PUSH",
            }
        )
    if act == "MANAGE_TYRES" and not pitted:
        hits.append(
            {
                "score": 4,
                "code": "manage_tyres",
                "line": "Protect these tyres.",
                "token": "MANAGE_TYRES",
            }
        )
    if (
        act == "ATTACK"
        and not pitted
        and gap_ahead_ms is not None
        and 0 < gap_ahead_ms <= AHEAD_RANGE_MS
    ):
        hits.append(
            {
                "score": 4,
                "code": "attack",
                "line": f"Car ahead is within range. Gap ahead is {_secs(gap_ahead_ms)} seconds.",
                "token": "ATTACK",
            }
        )
    if act == "DEFEND" and not pitted and (gap_behind_ms is None or 0 < gap_behind_ms <= DEFEND_RANGE_MS):
        if gap_behind_ms is not None:
            defend_line = f"Defend your position. Gap behind is {_secs(gap_behind_ms)} seconds."
        else:
            defend_line = "Defend your position."
        hits.append(
            {
                "score": 4,
                "code": "defend",
                "line": defend_line,
                "token": "DEFEND",
            }
        )
    lead_open = (
        not pitted
        and position == 1
        and lead_since is not None
        and lap is not None
        and 0 <= int(lap) - int(lead_since) < LEAD_LAPS
    )
    if lead_open:
        hits.append(
            {
                "score": 4,
                "code": "position_lead",
                "line": "Manage the gap. No extra push.",
                "token": "lead",
            }
        )
    if (
        not pitted
        and position not in (None, 1)
        and gap_ahead_ms is not None
        and 0 < gap_ahead_ms <= AHEAD_RANGE_MS
        and gap_ahead_closed_ms is not None
        and gap_ahead_closed_ms >= 200
        and act != "BOX"
    ):
        hits.append(
            {
                "score": 4,
                "code": "ahead_close",
                "line": f"The gap ahead is closing. Gap ahead is {_secs(gap_ahead_ms)} seconds.",
                "token": gap_band(gap_ahead_ms),
            }
        )
    if (
        not pitted
        and delta_previous_ms is not None
        and delta_previous_ms >= PACE_DROP_MS
        and pace_delta_ms is not None
        and pace_delta_ms >= PACE_OFF_STINT_MS
        and act not in ("BOX", "NOT_AVAILABLE")
    ):
        hits.append(
            {
                "score": 4,
                "code": "pace_drop",
                "line": "More pace is required.",
                "token": "drop",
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

    from telemetry.battle_radio import obvious_battle

    annotated: list[dict[str, Any]] = []
    kept: list[dict[str, Any]] = []
    for hit in hits:
        if obvious_battle(hit.get("code"), gap_ahead_ms, gap_behind_ms, battle):
            flagged = dict(hit)
            flagged["suppressed"] = "active_battle"
            annotated.append(flagged)
        else:
            annotated.append(hit)
            kept.append(hit)
    if not kept:
        return {
            "score": 0,
            "code": "quiet",
            "line": "",
            "reasons": annotated,
            "suppressed": "active_battle",
        }

    def rank(hit: dict[str, Any]) -> tuple[int, int]:
        code = str(hit.get("priority_code") or str(hit["code"]).split(":", 1)[0])
        try:
            pri = _PRIORITY.index(code)
        except ValueError:
            pri = len(_PRIORITY)
        return (int(hit["score"]), -pri)

    best = max(kept, key=rank)
    return {
        "score": int(best["score"]),
        "code": str(best["code"]),
        "line": str(best["line"]),
        "reasons": annotated,
    }


# Race-control calls. Always spoken: a transition is a new fact, so the "same reason" rule
# below does not apply (two safety cars in one race must both open the radio).
# Wording stays inside what the watcher knows. No box / stay-out call is made here.
TRACK_SCORE = 5
TRACK_LINES: dict[str, str] = {
    "sc_deployed": "Safety car deployed. Stand by.",
    "vsc_deployed": "Virtual safety car. Stand by.",
    "sc_ending": "Safety car in this lap.",
    "restart": "Green flag.",
    "red_flag": "Red flag.",
}


def track_importance(kind: str) -> Optional[dict[str, Any]]:
    """Score, code and line for a track status event. None for an unknown kind."""
    line = TRACK_LINES.get(str(kind))
    if line is None:
        return None
    code = f"track:{kind}"
    return {
        "score": TRACK_SCORE,
        "code": code,
        "line": line,
        "reasons": [{"score": TRACK_SCORE, "code": code, "line": line}],
    }


def speak_allowed(importance: dict[str, Any], last_spoken: Optional[dict[str, Any]]) -> bool:
    """Speak a new 4 or 5. The same reason does not open the radio again.

    This compares only the previous call. The live brief uses ``select_call``, which
    remembers each topic on its own so one gap warning cannot mute a later push.
    """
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


def empty_radio_memory() -> dict[str, Any]:
    return {"topics": {}}


def copy_radio_memory(previous: Any) -> dict[str, Any]:
    raw = previous if isinstance(previous, dict) else {}
    topics = raw.get("topics") if isinstance(raw.get("topics"), dict) else {}
    kept: dict[str, Any] = {}
    for code, row in topics.items():
        if isinstance(row, dict):
            kept[str(code)] = dict(row)
    return {"topics": kept}


def _sort_key(hit: dict[str, Any]) -> tuple[int, int]:
    code = str(hit.get("priority_code") or str(hit.get("code") or "").split(":", 1)[0])
    try:
        pri = _PRIORITY.index(code)
    except ValueError:
        pri = len(_PRIORITY)
    return (-int(hit.get("score") or 0), pri)


def _call_is_new(hit: dict[str, Any], memory: dict[str, Any], lap: Optional[int]) -> bool:
    """True when this hit is new information, not a repeat of the same fact."""
    if hit.get("suppressed"):
        return False
    score = int(hit.get("score") or 0)
    if score < SPEAK_AT:
        return False
    code = str(hit.get("code") or "")
    topics = memory.get("topics") if isinstance(memory.get("topics"), dict) else {}
    prev = topics.get(code)
    if not isinstance(prev, dict) or not prev.get("armed"):
        if code in _MODES and isinstance(prev, dict):
            try:
                if lap is not None and int(lap) - int(prev.get("lap")) < MODE_GAP:
                    return False
            except (TypeError, ValueError):
                pass
        return True
    if score >= 5:
        try:
            return lap is not None and int(lap) > int(prev.get("lap"))
        except (TypeError, ValueError):
            return False
    if code in ("behind_close", "ahead_close", "window") and _tighter(hit.get("token"), prev.get("token")):
        return True
    return False


def select_call(
    hits: Sequence[dict[str, Any]],
    memory: dict[str, Any],
    lap: Optional[int],
) -> tuple[dict[str, Any], bool]:
    """The call to store, and whether the radio opens.

    The highest new fact is spoken. A fact that is still true but unchanged stays
    in the brief (so the log shows it) and does not open the radio. Memory is updated
    in place: topics that stopped are disarmed, and the spoken topic is armed.
    """
    usable = [hit for hit in hits if isinstance(hit, dict) and hit.get("code")]
    topics = memory.setdefault("topics", {})
    # A suppressed gap line still counts as present, so a fight does not forget
    # that the gap was already called and then repeat it the moment it ends.
    fired = {str(hit.get("code")) for hit in usable}
    for code, row in topics.items():
        if isinstance(row, dict) and code not in fired:
            row["armed"] = False
    speakable = [hit for hit in usable if not hit.get("suppressed")]
    if not speakable:
        return {"score": 0, "code": "quiet", "line": "", "reasons": usable}, False
    ordered = sorted(speakable, key=_sort_key)
    chosen = next((hit for hit in ordered if _call_is_new(hit, memory, lap)), None)
    speak = chosen is not None
    display = chosen if chosen is not None else ordered[0]
    if speak and chosen is not None:
        topics[str(chosen.get("code"))] = {
            "lap": None if lap is None else int(lap),
            "token": chosen.get("token"),
            "armed": True,
            "score": int(chosen.get("score") or 0),
        }
    return display, speak
