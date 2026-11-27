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
# Observed bodywork % at/above this is reported. It is not by itself a pit call.
LIVE_REPAIR_WING_PCT = 15
LIVE_REPAIR_BODY_PCT = 20
# A wing or panel at/above this is treated as undriveable and still calls a stop.
SEVERE_REPAIR_PCT = 40
# Same assumed pace cost the strategy simulator uses when the fitted cost is not significant.
ASSUMED_DAMAGE_MS_PER_PCT = 20.0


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
    strategy: Optional[dict[str, Any]] = None,
    forecast: Optional[dict[str, Any]] = None,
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
        conf_line = f"{band} ({float(conf):.2f}; quality indicator, not a probability)"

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
        *_strategy_lines(strategy, forecast),
        *_setup_lines(decision.get("setup") if isinstance(decision.get("setup"), dict) else None),
        "RECOMMENDATION",
        f"-> {rec}",
        "",
        "CONFIDENCE",
        conf_line,
        "",
        "==================================================",
    ]
    return "\n".join(lines)


def _tyre_lines(s: dict[str, Any]) -> list[str]:
    """Which tyres the plan may use, the game's own pit numbers, and where each input comes from."""
    lines: list[str] = []
    sets = s.get("tyre_sets")
    if sets:
        text = ", ".join(
            f"{t['compound_name']} x{t['sets']}"
            + (f" ({'/'.join(f'{w:.0f}' for w in t['wear_pct'])}% worn)" if any(w > 0 for w in t["wear_pct"]) else " new")
            for t in sets
        )
        lines.append(f"Spare sets:            {text}   (game tyre sets)")
    elif s.get("compounds"):
        lines.append(f"Compounds:             {'/'.join(s['compounds'])}   (assumed: current +-1, no tyre-set data)")
    game = s.get("game") or {}
    parts = []
    if game.get("pit_window_ideal_lap") is not None:
        latest = game.get("pit_window_latest_lap")
        parts.append(f"window L{game['pit_window_ideal_lap']}" + (f"-L{latest}" if latest else ""))
    if game.get("rejoin_position") is not None:
        lost = game.get("positions_lost_if_box_now")
        parts.append(f"rejoin P{game['rejoin_position']}" + (f" ({lost:+d})" if lost is not None else ""))
    if parts:
        lines.append(f"Game estimate:         {', '.join(parts)}   (game, not used in the plan)")
    rejoin = s.get("rejoin") if isinstance(s.get("rejoin"), dict) else None
    if rejoin and rejoin.get("rejoin_expected") is not None:
        worst = rejoin.get("rejoin_worst")
        extra = f", worst P{int(worst)}" if worst is not None and int(worst) != int(rejoin["rejoin_expected"]) else ""
        lines.append(
            f"Rejoin if box now:     P{int(rejoin['rejoin_expected'])}{extra}"
            f"   (field gaps, not in plan cost)"
        )
    inputs = s.get("inputs") or {}
    if inputs:
        model, fresh = s.get("next_stint_model"), s.get("fresh_pace_model")
        notes = ([f"next-stint degradation {model}"] if model else []) + (
            [f"fresh-tyre pace {fresh}"] if fresh and fresh != model else []
        )
        tail = f"   ({'; '.join(notes)})" if notes else ""
        lines.append(
            "Basis:                 " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in inputs.items()) + tail
        )
    return lines


def _window_lines(s: dict[str, Any]) -> list[str]:
    """Pit window call and what it rests on."""
    if not s.get("callout"):
        return []
    lines = [f"Pit window:            {s['callout']}"]
    cost, thr = s.get("delay_cost_s"), s.get("box_threshold_s")
    if cost is not None:
        basis = (
            f"box above {float(thr):.2f} s, calibrated on past races"
            if s.get("box_threshold_source") == "calibrated"
            else "uncalibrated: box when cheapest"
        )
        lines.append(f"Staying out costs:     {float(cost):+.1f} s   ({basis})")
    if s.get("mandatory_stop") and s.get("last_feasible_stop_lap") is not None:
        lines.append(f"Mandatory stop:        by lap {s['last_feasible_stop_lap']} (two-compound rule)")
    window = s.get("pit_window") if isinstance(s.get("pit_window"), dict) else None
    if window and window.get("first_lap") is not None and window.get("last_lap") is not None:
        lines.append(
            f"Competitive window:    laps {window['first_lap']}-{window['last_lap']}"
            f", target {_na(s.get('target_lap'))}, {_na(s.get('recommended_tyre') or s.get('recommended_compound'))}"
        )
    return lines


def _strategy_lines(strategy: Optional[dict[str, Any]], forecast: Optional[dict[str, Any]]) -> list[str]:
    """PHASE 5 block. Empty when the strategy layer is not loaded."""
    if strategy is None and forecast is None:
        return []
    s = strategy or {}
    lines = ["STRATEGY  (PHASE 5 simulator, model estimates)"]
    if s.get("available"):
        alt_loss = s.get("alternative_loss_s")
        choice = (
            s.get("box_this_lap")
            and s.get("call_reason") == "window_closing"
            and not s.get("mandatory_stop")
        )
        box_text = "driver's choice inside the window" if choice else ("YES" if s.get("box_this_lap") else "no")
        lines += [
            f"Plan:                  {_na(s.get('plan'))}",
            f"Box this lap:          {box_text}"
            f"   (box now vs stay {_na(s.get('box_now_vs_stay_s'), lambda v: f'{float(v):+.1f} s')})",
        ]
        lines += _window_lines(s)
        lines += [
            f"Next best:             {_na(s.get('alternative'))}"
            f"{'' if alt_loss is None else f'   (+{float(alt_loss):.1f} s)'}",
            f"If we box now:         {_na(s.get('if_box_now'))}",
        ]
        pit = s.get("pit_loss") or {}
        if pit.get("pit_loss_ms") is not None:
            basis = (
                "fixed assumption"
                if pit.get("source") == "fixed_default"
                else f"measured, {pit.get('n_stops', 0)} stops, {pit.get('reliability')}"
            )
            lines.append(f"Pit loss:              {float(pit['pit_loss_ms']) / 1000.0:.1f} s   ({basis})")
        lines += _tyre_lines(s)
    else:
        lines.append(f"Plan:                  {NA} ({_na(s.get('reason'))})")
    f = forecast or {}
    if f.get("available"):
        for h in ("3", "10", "20"):
            b = (f.get("horizons") or {}).get(h)
            if not b:
                continue
            flags = f"  [{', '.join(b['flags'])}]" if b.get("flags") else ""
            lines.append(
                f"+{h:<2} laps:              {_fmt_lap_time(b['mean_lap_s'] * 1000)} avg, "
                f"wear {_fmt_float(b.get('wear_end_pct'), 1)} %, fuel {_fmt_float(b.get('fuel_end_kg'), 1)} kg{flags}"
            )
        lines.append(f"Tyre laps to cliff:    {_fmt_int(f.get('tyre_laps_to_cliff'))}")
        lines.append(f"Fuel margin:           {_fmt_float(f.get('fuel_margin_laps'), 1)} laps")
    lines.append("")
    return lines


def _setup_lines(setup: Optional[dict[str, Any]]) -> list[str]:
    """In-race MFD suggestion. Empty when the advisor has no persistent evidence."""
    if not setup or not setup.get("action"):
        return []
    quality = setup.get("evidence_quality") or "uncertain"
    return [
        "SETUP  (observed telemetry; not applied to the car)",
        f"Adjust:                {_na(setup.get('line') or setup.get('action'))}",
        f"Why:                   {_na(setup.get('reason'))}",
        f"Evidence:              {quality}",
        "",
    ]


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


def repair_box_reasons(
    car_damage: Optional[dict[str, Any]],
    *,
    total_laps: Optional[int],
    live_lap: Optional[int],
    pit_loss_s: Optional[float],
    ms_per_pct: float = ASSUMED_DAMAGE_MS_PER_PCT,
) -> list[str]:
    """Repair lines that justify saying box on this lap.

    Severe damage still boxes. Moderate damage boxes only when the assumed
    time loss over the laps still to run exceeds the pit-loss estimate. The
    last lap never gets a repair box. Missing race length or pit loss does
    not become a box.
    """
    reasons = observed_repair_reasons(car_damage)
    if not reasons:
        return []
    if total_laps is not None:
        try:
            total_laps = int(total_laps)
        except (TypeError, ValueError):
            total_laps = None
    if total_laps is not None and total_laps <= 0:
        total_laps = None
    if live_lap is not None and total_laps is not None and int(live_lap) >= total_laps:
        return []
    cd = car_damage if isinstance(car_damage, dict) else {}

    def _pct(key: str) -> Optional[int]:
        v = cd.get(key)
        if _is_missing(v):
            return None
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    parts = [
        _pct(key)
        for key in (
            "front_wing_damage",
            "rear_wing_damage",
            "floor_damage",
            "diffuser_damage",
            "sidepod_damage",
        )
    ]
    worst = max((p for p in parts if p is not None), default=0)
    if worst >= SEVERE_REPAIR_PCT:
        return reasons
    if pit_loss_s is None or total_laps is None or live_lap is None:
        return []
    laps_left = max(0, total_laps - int(live_lap))
    saved_s = worst * float(ms_per_pct) / 1000.0 * laps_left
    if saved_s > float(pit_loss_s):
        return reasons
    return []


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
    from telemetry.driver_tyre_speech import driver_compound_name, learn_from_telemetry

    compound_row = _player_row(telemetry, "cars_compounds")
    row = compound_row if isinstance(compound_row, dict) else tyres
    actual = row.get("tyre_compound_actual") or tyres.get("tyre_compound_actual")
    visual = row.get("tyre_compound_visual") or tyres.get("tyre_compound_visual")
    learn_from_telemetry(telemetry, session_uid=telemetry.get("session_uid"))
    spoken = driver_compound_name(
        int(actual) if actual not in (None, "") else None,
        visual=int(visual) if visual not in (None, "") else None,
        session_uid=telemetry.get("session_uid"),
        style="title",
    )
    if spoken:
        return spoken.upper()
    return NA


def format_inlap_race_engineer_message(
    *,
    live_lap: int,
    telemetry: dict[str, Any],
    last_decision: Optional[dict[str, Any]] = None,
    phase5_action: Optional[str] = None,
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

    session_laps = session.get("total_laps")
    try:
        total_laps = int(session_laps) if session_laps not in (None, "") else None
    except (TypeError, ValueError):
        total_laps = None
    raw_pit = telemetry.get("pit_loss_s")
    try:
        pit_loss_s = float(raw_pit) if raw_pit is not None else None
    except (TypeError, ValueError):
        pit_loss_s = None
    repairs = repair_box_reasons(
        cd,
        total_laps=total_laps,
        live_lap=live_lap,
        pit_loss_s=pit_loss_s,
    )
    de_action = last_decision.get("action")
    if repairs:
        if phase5_action in ("BOX", "STAY_OUT"):
            rec = phase5_action.replace("_", " ")
            rec_note = "Phase 5 optional call (damage repair costed in sim)"
        else:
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
        f"Fuel surplus (laps):   {_fmt_float(fuel.get('fuel_surplus_laps', fuel.get('remaining_laps')), 2)}",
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
