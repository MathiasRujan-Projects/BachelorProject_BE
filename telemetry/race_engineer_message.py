"""
PHASE 4.1 — Race Engineer message (presentation only).

Turns Race State + predictions + Decision Engine output into terminal text.
Does not decide, predict, or invent values. Missing → ``N/A``.
"""
from __future__ import annotations

from typing import Any, Optional

from telemetry.decision_engine import GapContext
from telemetry.feature_validator import COMPOUND_NAMES, fmt_ms
from telemetry.race_state import compound_name as rs_compound_name

NA = "N/A"
PRED_UNAVAILABLE = "Prediction unavailable"
# Observed bodywork % at/above this -> live BOX for end of THIS lap (not a DE weight).
LIVE_REPAIR_WING_PCT = 15
LIVE_REPAIR_BODY_PCT = 20


def _is_missing(v: Any) -> bool:
    return v is None or v == "" or v == "NULL"


def _na(v: Any, render=None) -> str:
    if _is_missing(v):
        return NA
    if render is None:
        return str(v)
    try:
        return render(v)
    except (TypeError, ValueError):
        return NA


def _fmt_lap_time(ms: Any) -> str:
    if _is_missing(ms):
        return NA
    text = fmt_ms(float(ms))
    return NA if text == "NULL" else text


def _fmt_delta_s(ms: Any) -> str:
    if _is_missing(ms):
        return NA
    sec = float(ms) / 1000.0
    return f"{sec:+.3f} s"


def _fmt_kg(v: Any) -> str:
    if _is_missing(v):
        return NA
    return f"{float(v):.2f} kg/lap"


def _fmt_pct(v: Any) -> str:
    if _is_missing(v):
        return NA
    return f"{float(v):+.1f} %/lap"


def _fmt_pos(v: Any) -> str:
    if _is_missing(v):
        return NA
    return f"P{int(v)}"


def _fmt_gap_s(ms: Any) -> str:
    if _is_missing(ms):
        return NA
    return f"{float(ms) / 1000.0:.3f} s"


def _fmt_int(v: Any) -> str:
    if _is_missing(v):
        return NA
    return str(int(v))


def _fmt_float(v: Any, nd: int = 2) -> str:
    if _is_missing(v):
        return NA
    return f"{float(v):.{nd}f}"


def confidence_band(value: Optional[float]) -> str:
    """Presentation bands over the existing Decision Engine score. Not a new model."""
    if value is None:
        return NA
    try:
        c = float(value)
    except (TypeError, ValueError):
        return NA
    if c < 0.45:
        return "LOW"
    if c < 0.75:
        return "MEDIUM"
    return "HIGH"


def _nested(d: Optional[dict], *keys: str) -> Any:
    cur: Any = d or {}
    for k in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    return cur


def _pred_line(v: Any, render) -> str:
    if _is_missing(v):
        return PRED_UNAVAILABLE
    try:
        return render(v)
    except (TypeError, ValueError):
        return PRED_UNAVAILABLE


def format_race_engineer_message(
    *,
    processed_lap: int,
    state: dict[str, Any],
    decision: Optional[dict[str, Any]] = None,
    gaps: Optional[GapContext] = None,
    prediction_error: Optional[str] = None,
) -> str:
    """Deterministic text. ``processed_lap`` is the completed lap N (header uses N+1)."""
    decision = decision or {}
    gaps = gaps or GapContext()
    preds = decision.get("predictions") if isinstance(decision.get("predictions"), dict) else {}
    if not preds:
        preds = {}

    live_lap = processed_lap + 1
    track = _na(_nested(state, "track"))
    pace = state.get("pace") if isinstance(state.get("pace"), dict) else {}
    tyres = state.get("tyres") if isinstance(state.get("tyres"), dict) else {}
    fuel = state.get("fuel") if isinstance(state.get("fuel"), dict) else {}
    pos = state.get("position") if isinstance(state.get("position"), dict) else {}
    conditions = state.get("conditions") if isinstance(state.get("conditions"), dict) else {}

    compound = tyres.get("compound_name")
    if _is_missing(compound):
        compound = rs_compound_name(tyres.get("compound"))
        if compound is None:
            compound = NA

    action = decision.get("action")
    rec = NA if _is_missing(action) else str(action).replace("_", " ")

    conf = decision.get("confidence")
    band = confidence_band(conf if isinstance(conf, (int, float)) else None)
    if band == NA:
        conf_line = NA
    else:
        conf_line = f"{band} ({float(conf):.2f}; not a probability)"

    pred_block_note = ""
    if prediction_error:
        pred_block_note = f"\n{PRED_UNAVAILABLE}: {prediction_error}"

    next_time = _pred_line(preds.get("next_lap_time_ms"), _fmt_lap_time)
    next_wear = _pred_line(preds.get("next_wear_delta"), _fmt_pct)
    next_fuel = _pred_line(preds.get("next_fuel_kg"), _fmt_kg)

    lines = [
        "==================================================",
        f"RACE ENGINEER -- LAP {live_lap}",
        "==================================================",
        "",
        f"Previous lap: {processed_lap}",
        f"Track:                 {track}",
        "",
        "PACE  (observed / derived)",
        f"Lap time:              {_fmt_lap_time(pace.get('lap_time_ms'))}   [observed]",
        f"Delta previous:        {_fmt_delta_s(pace.get('delta_previous_lap_ms'))}   [derived]",
        f"Rolling 3:             {_fmt_lap_time(pace.get('rolling_mean_3_lap_ms'))}   [derived]",
        f"Stint baseline:        {_fmt_delta_s(pace.get('pace_delta_from_stint_baseline_ms'))}   [derived]",
        "",
        "TYRES  (observed / derived)",
        f"Compound:              {_na(compound)}   [observed]",
        f"Tyre age:              {_fmt_int(tyres.get('tyre_age_at_start'))}   [observed]",
        f"Wear end:              {_fmt_float(tyres.get('wear_avg_end'), 1)} %   [observed]",
        f"Degradation:           {_fmt_pct(tyres.get('wear_delta_avg'))}   [derived]",
        "",
        "FUEL  (observed / derived)",
        f"At end:                {_fmt_float(fuel.get('fuel_at_end_kg'), 2)} kg   [observed]",
        f"Consumption:           {_fmt_kg(fuel.get('fuel_consumed_kg'))}   [derived]",
        f"Recent average:        {_fmt_kg(fuel.get('recent_mean_consumed_kg'))}   [derived]",
        "",
        "POSITION  (observed)",
        f"Position:              {_fmt_pos(pos.get('end'))}",
        f"Gap ahead:             {_fmt_gap_s(gaps.avg_delta_to_front_ms)}",
        f"Gap to leader:         {_fmt_gap_s(gaps.avg_delta_to_leader_ms)}",
        f"Gap behind:            {NA}",
        "",
        "CONDITIONS  (observed)",
        f"Track temp:            {_fmt_int(conditions.get('track_temperature'))} C",
        f"Air temp:              {_fmt_int(conditions.get('air_temperature'))} C",
        "",
        "PREDICTED  (model estimates, not observed)" + pred_block_note,
        f"Next lap time:         {next_time}",
        f"Next degradation:      {next_wear}",
        f"Next fuel:             {next_fuel}",
        "",
        "RECOMMENDATION",
        f"-> {rec}",
        "",
        "CONFIDENCE",
        conf_line,
        "",
        "==================================================",
    ]
    return "\n".join(lines)


def observed_repair_reasons(car_damage: Optional[dict[str, Any]]) -> list[str]:
    """Observed UDP damage only. Empty if nothing meets the repair cut."""
    cd = car_damage if isinstance(car_damage, dict) else {}
    reasons: list[str] = []

    def _pct(key: str) -> Optional[int]:
        v = cd.get(key)
        if _is_missing(v):
            return None
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    fw = _pct("front_wing_damage")
    if fw is not None and fw >= LIVE_REPAIR_WING_PCT:
        reasons.append(f"Front wing {fw}%")
    rw = _pct("rear_wing_damage")
    if rw is not None and rw >= LIVE_REPAIR_WING_PCT:
        reasons.append(f"Rear wing {rw}%")
    for key, label in (
        ("floor_damage", "Floor"),
        ("diffuser_damage", "Diffuser"),
        ("sidepod_damage", "Sidepod"),
    ):
        v = _pct(key)
        if v is not None and v >= LIVE_REPAIR_BODY_PCT:
            reasons.append(f"{label} {v}%")
    return reasons


def _player_row(telemetry: dict[str, Any], key: str) -> dict[str, Any]:
    try:
        idx = int(telemetry.get("player_car_index") or 0)
    except (TypeError, ValueError):
        idx = 0
    rows = telemetry.get(key)
    if not isinstance(rows, list):
        return {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            if int(row.get("index")) == idx:
                return row
        except (TypeError, ValueError):
            continue
    if 0 <= idx < len(rows) and isinstance(rows[idx], dict):
        return rows[idx]
    return {}


def _valid_position(v: Any) -> Optional[int]:
    if _is_missing(v):
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if n >= 1 else None


def _valid_gap_ms(v: Any) -> Optional[float]:
    """UDP often sends 0 when the delta is missing. Do not print that as 0.000 s."""
    if _is_missing(v):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if x <= 0:
        return None
    return x


def _live_compound_name(telemetry: dict[str, Any], tyres: dict[str, Any]) -> str:
    compound_row = _player_row(telemetry, "cars_compounds")
    for code in (
        compound_row.get("tyre_compound_visual"),
        tyres.get("tyre_compound_visual"),
        tyres.get("tyre_compound_actual"),
    ):
        if _is_missing(code):
            continue
        try:
            name = COMPOUND_NAMES.get(int(code))
        except (TypeError, ValueError):
            continue
        if name:
            return name
    return NA


def format_inlap_race_engineer_message(
    *,
    live_lap: int,
    telemetry: dict[str, Any],
    last_decision: Optional[dict[str, Any]] = None,
) -> str:
    """In-lap update from live UDP snapshot. Does not run ML or Decision Engine."""
    last_decision = last_decision or {}
    lap = telemetry.get("lap") if isinstance(telemetry.get("lap"), dict) else {}
    session = telemetry.get("session") if isinstance(telemetry.get("session"), dict) else {}
    fuel = telemetry.get("fuel") if isinstance(telemetry.get("fuel"), dict) else {}
    tyres = telemetry.get("tyre_data") if isinstance(telemetry.get("tyre_data"), dict) else {}
    rs = telemetry.get("race_state") if isinstance(telemetry.get("race_state"), dict) else {}
    cd = telemetry.get("car_damage") if isinstance(telemetry.get("car_damage"), dict) else {}
    tower = _player_row(telemetry, "cars_progress")

    track = _na(session.get("track_name"))
    pos = _valid_position(tower.get("position"))
    if pos is None:
        pos = _valid_position(rs.get("position"))
    if pos is None:
        pos = _valid_position(lap.get("car_position"))
    gap_ahead = _valid_gap_ms(tower.get("delta_to_car_in_front_ms"))
    if gap_ahead is None:
        gap_ahead = _valid_gap_ms(rs.get("delta_to_car_in_front"))
    gap_lead = _valid_gap_ms(tower.get("delta_to_leader_ms"))
    if gap_lead is None:
        gap_lead = _valid_gap_ms(rs.get("delta_to_leader"))

    compound = _live_compound_name(telemetry, tyres)

    wear_vals = [
        tyres.get("tyre_wear_fl"),
        tyres.get("tyre_wear_fr"),
        tyres.get("tyre_wear_rl"),
        tyres.get("tyre_wear_rr"),
    ]
    wear_nums = []
    for w in wear_vals:
        if not _is_missing(w):
            try:
                wear_nums.append(float(w))
            except (TypeError, ValueError):
                pass
    wear_avg = sum(wear_nums) / len(wear_nums) if wear_nums else None

    repairs = observed_repair_reasons(cd)
    de_action = last_decision.get("action")
    if repairs:
        rec = "BOX"
        rec_note = "Observed damage this lap -- box at the end of THIS lap"
        rec_detail = "; ".join(repairs)
    elif not _is_missing(de_action):
        rec = str(de_action).replace("_", " ")
        rec_note = "From last completed-lap Decision Engine (not this-lap damage)"
        rec_detail = NA
    else:
        rec = NA
        rec_note = "Waiting for a completed lap or observed damage"
        rec_detail = NA

    lines = [
        "==================================================",
        f"RACE ENGINEER -- LAP {live_lap}  (in-lap, every 20s)",
        "==================================================",
        "",
        "Act on this before the lap ends (e.g. new wing this stop).",
        f"Track:                 {track}",
        f"Current lap time:      {_fmt_lap_time(lap.get('current_ms'))}   [observed]",
        "",
        "DAMAGE  (observed now)",
        f"Front wing:            {_fmt_int(cd.get('front_wing_damage'))} %",
        f"Rear wing:             {_fmt_int(cd.get('rear_wing_damage'))} %",
        f"Floor:                 {_fmt_int(cd.get('floor_damage'))} %",
        f"Diffuser:              {_fmt_int(cd.get('diffuser_damage'))} %",
        f"Repair needed:         {_na(rec_detail) if repairs else 'no'}",
        "",
        "TYRES  (observed now)",
        f"Compound:              {_na(compound)}",
        f"Tyre age:              {_fmt_int(tyres.get('tyre_age_laps'))}",
        f"Wear avg:              {_fmt_float(wear_avg, 1)} %",
        "",
        "FUEL  (observed now)",
        f"In tank:               {_fmt_float(fuel.get('in_tank'), 2)} kg",
        f"Laps left:             {_fmt_float(fuel.get('remaining_laps'), 2)}",
        "",
        "POSITION  (observed)",
        f"Position:              {_fmt_pos(pos)}",
        f"Gap ahead:             {_fmt_gap_s(gap_ahead)}",
        f"Gap to leader:         {_fmt_gap_s(gap_lead)}",
        f"Gap behind:            {NA}",
        "",
        "RECOMMENDATION",
        f"-> {rec}",
        rec_note,
        "",
        "==================================================",
    ]
    return "\n".join(lines)
