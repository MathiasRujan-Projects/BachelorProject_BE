"""Latest race brief for radio questions. Written every lap, including quiet ones."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from telemetry.battle_radio import update_battle
from telemetry.lap_builder import find_backend_dir
from telemetry.pit_window_radio import advance_window_radio
from telemetry.radio_importance import (
    _call_is_new,
    confirmed_close_ms,
    copy_radio_memory,
    observed_driver_controls,
    push_gap_sample,
    score_importance,
    select_call,
    track_importance,
)
from telemetry.radio_repeat import (
    adjust_fuel_critical_hits,
    adjust_tyres_limit_hits,
    enrich_box_hit,
    pit_window_context_reminder,
    sync_fuel_armed_state,
    window_fingerprint,
)
NOTE_LIMIT = 8
logger = logging.getLogger(__name__)


def brief_path() -> Path:
    return find_backend_dir() / "models" / "phase4" / "race_brief.json"


def empty_brief() -> dict[str, Any]:
    return {
        "updated_utc": None,
        "session_uid": None,
        "vehicle_idx": None,
        "lap": None,
        "live_lap": None,
        "action": None,
        "decision_reason": None,
        "confidence": None,
        "importance": 0,
        "radio_code": "quiet",
        "radio_line": "",
        "speak": False,
        "reasons": [],
        "pace": {},
        "tyres": {},
        "fuel": {},
        "gaps": {},
        "repairs": [],
        "driver_controls": observed_driver_controls(None),
        "predictions": {},
        "strategy": {},
        "forecast": {},
        "track": {},
        "gap_history": [],
        "driver_notes": [],
        "last_spoken": None,
        "window_radio": {},
        "radio_memory": {"topics": {}},
        "position": None,
        "lead_since": None,
        "battle": None,
        "track_id": None,
    }


def _brief_track_id(
    explicit: Any,
    previous: dict[str, Any],
    telemetry: Optional[dict[str, Any]],
) -> Optional[int]:
    from telemetry.strategy_prior_live import normalize_track_key

    for candidate in (explicit, previous.get("track_id")):
        key = normalize_track_key(candidate)
        if key is not None:
            return int(key)
    if isinstance(telemetry, dict):
        session = telemetry.get("session") if isinstance(telemetry.get("session"), dict) else {}
        key = normalize_track_key(session.get("track_id"))
        if key is not None:
            return int(key)
    return None


def read_brief(path: Optional[Path] = None, *, session_uid: Any = None) -> dict[str, Any]:
    target = path or brief_path()
    base = empty_brief()
    if not target.exists():
        return base
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return base
    if not isinstance(data, dict):
        return base
    base.update(data)
    if not isinstance(base.get("driver_notes"), list):
        base["driver_notes"] = []
    if not isinstance(base.get("gap_history"), list):
        base["gap_history"] = []
    uid = session_uid if session_uid is not None else base.get("session_uid")
    try:
        from telemetry.radio_talk_controls import sync_talk_controls_for_session

        base = sync_talk_controls_for_session(base, session_uid=uid)
    except Exception:
        pass
    try:
        from telemetry.voice_talkback.driver_plan import apply_plan_overlay

        base = apply_plan_overlay(base, uid)
    except Exception:
        pass
    return base


def write_brief(payload: dict[str, Any], path: Optional[Path] = None) -> Path:
    target = path or brief_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    previous = read_brief(path, session_uid=payload.get("session_uid"))
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=True), encoding="utf-8")
    tmp.replace(target)
    try:
        from telemetry.userdb.strategy_record import record_strategy_brief_update

        record_strategy_brief_update(payload, previous=previous)
    except Exception:
        logger.debug("userdb strategy brief hook skipped", exc_info=True)
    return target


def clear_brief(path: Optional[Path] = None) -> Path:
    return write_brief(empty_brief(), path)


def rewind_brief(lap: int, path: Optional[Path] = None) -> dict[str, Any]:
    """After a flashback to the lap after ``lap``: forget every later lap, keep the driver's notes."""
    brief = read_brief(path)
    history = [h for h in brief["gap_history"] if isinstance(h, dict) and int(h.get("lap", 0)) <= lap]
    spoken = brief.get("last_spoken")
    if isinstance(spoken, dict) and int(spoken.get("lap") or 0) > lap:
        spoken = None
    memory = copy_radio_memory(brief.get("radio_memory"))
    topics = {
        code: row
        for code, row in memory["topics"].items()
        if not isinstance(row, dict) or int(row.get("lap") or 0) <= lap
    }
    lead_since = brief.get("lead_since")
    if lead_since is not None and int(lead_since) > lap:
        lead_since = None
    if brief.get("lap") is not None and int(brief["lap"]) > lap:
        from telemetry.radio_talk_controls import clear_talk_control_stamps

        controls = brief.get("driver_controls") if isinstance(brief.get("driver_controls"), dict) else {}
        kept = {
            "session_uid": brief.get("session_uid"),
            "vehicle_idx": brief.get("vehicle_idx"),
            "driver_notes": brief.get("driver_notes"),
            "driver_controls": clear_talk_control_stamps(controls),
        }
        brief = {**empty_brief(), **kept}
        topics = {}
        lead_since = None
    from telemetry.radio_talk_controls import clear_talk_control_stamps

    controls = brief.get("driver_controls") if isinstance(brief.get("driver_controls"), dict) else {}
    brief["gap_history"] = history
    brief["last_spoken"] = spoken
    brief["radio_memory"] = {"topics": topics}
    brief["lead_since"] = lead_since
    brief["driver_controls"] = clear_talk_control_stamps(controls)
    brief["updated_utc"] = _now()
    write_brief(brief, path)
    return brief


def _position(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        pos = int(value)
    except (TypeError, ValueError):
        return None
    return pos if pos >= 1 else None


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def append_note(text: str, path: Optional[Path] = None) -> dict[str, Any]:
    clean = " ".join(str(text or "").split())
    if not clean:
        raise ValueError("text required")
    brief = read_brief(path)
    notes = [n for n in (brief.get("driver_notes") or []) if isinstance(n, dict)]
    notes.append({"utc": _now(), "text": clean[:500]})
    brief["driver_notes"] = notes[-NOTE_LIMIT:]
    brief["updated_utc"] = _now()
    write_brief(brief, path)
    return brief


def plan_radio(
    previous: dict[str, Any],
    *,
    lap: int,
    live_lap: int,
    session_uid: Any = None,
    vehicle_idx: Any = None,
    action: Optional[str] = None,
    decision_reason: Optional[str] = None,
    confidence: Optional[float] = None,
    delta_previous_ms: Optional[float] = None,
    pace_delta_ms: Optional[float] = None,
    wear_delta: Optional[float] = None,
    tyre_age: Optional[float] = None,
    gap_ahead_ms: Optional[float] = None,
    gap_behind_ms: Optional[float] = None,
    gap_leader_ms: Optional[float] = None,
    repair_reasons: Optional[list[str]] = None,
    driver_controls: Optional[dict[str, Any]] = None,
    pace: Optional[dict[str, Any]] = None,
    tyres: Optional[dict[str, Any]] = None,
    fuel: Optional[dict[str, Any]] = None,
    predictions: Optional[dict[str, Any]] = None,
    strategy: Optional[dict[str, Any]] = None,
    forecast: Optional[dict[str, Any]] = None,
    pitted: bool = False,
    window_tick: bool = True,
    position: Optional[int] = None,
    drs_ahead: bool = False,
    track_id: Optional[int] = None,
    telemetry: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Merge this lap into a brief. Does not write the file."""
    history = push_gap_sample(
        previous.get("gap_history") or [],
        lap,
        gap_ahead_ms,
        gap_behind_ms,
    )
    repairs = list(repair_reasons or [])
    call_reason = (
        str(strategy.get("call_reason") or "") if isinstance(strategy, dict) else ""
    )
    urgent_stop = bool(
        isinstance(strategy, dict)
        and (
            call_reason in ("mandatory", "only_option")
            or (strategy.get("mandatory_stop") and call_reason == "window_closing")
        )
    )
    # A green-flag window is the driver's choice. The threshold must not turn it
    # into a priority-5 "box this lap" and drown the window call.
    # Safety BOX (cliff / Phase 5 unavailable) must still speak "Box, box".
    # box_now_cheaper and mandatory reasons keep radio_action BOX (episode dedup in radio_repeat).
    radio_action = action
    strategy_usable = isinstance(strategy, dict) and bool(strategy.get("available"))
    cheaper_now = (
        strategy_usable
        and call_reason == "box_now_cheaper"
        and strategy.get("call") == "BOX"
    )
    wet_crossover_now = (
        strategy_usable
        and call_reason == "wet_crossover"
        and str(strategy.get("call") or "").upper() == "BOX"
    )
    if action == "BOX" and strategy_usable and not urgent_stop and not repairs and not cheaper_now and not wet_crossover_now:
        radio_action = "STAY_OUT"
    end_position = _position(position)
    prev_position = _position(previous.get("position"))
    if end_position == 1 and prev_position not in (None, 1) and not pitted:
        lead_since: Optional[int] = int(lap)
    elif end_position == 1 and previous.get("lead_since") is not None:
        try:
            lead_since = int(previous["lead_since"])
        except (TypeError, ValueError):
            lead_since = None
    else:
        lead_since = None
    margin = None
    if isinstance(forecast, dict) and forecast.get("available"):
        try:
            margin = float(forecast["fuel_margin_laps"])
        except (KeyError, TypeError, ValueError):
            margin = None
    battle = update_battle(
        previous.get("battle"),
        lap=int(lap),
        position=end_position,
        gap_ahead_ms=gap_ahead_ms,
        gap_behind_ms=gap_behind_ms,
        drs_ahead=bool(drs_ahead),
    )
    ahead_closed = confirmed_close_ms(history, "ahead_ms")
    behind_gained = confirmed_close_ms(history, "behind_ms")
    from telemetry.phase5_damage import damage_information_line

    phase5_call = str(strategy.get("call") or action or "").upper() if isinstance(strategy, dict) else (action or "")
    brief_action = (action or "").upper()
    damage_line = (
        damage_information_line(
            repairs, strategy, live_lap=int(lap) if lap is not None else None
        )
        if repairs
        and phase5_call == "STAY_OUT"
        and brief_action != "BOX"
        and isinstance(strategy, dict)
        else None
    )
    phase5_call = None
    if isinstance(strategy, dict) and strategy_usable:
        phase5_call = str(strategy.get("call") or "").upper() or None
    scored = score_importance(
        action=radio_action,
        delta_previous_ms=delta_previous_ms,
        pace_delta_ms=pace_delta_ms,
        wear_delta=wear_delta,
        tyre_age=tyre_age,
        gap_ahead_ms=gap_ahead_ms,
        gap_ahead_closed_ms=ahead_closed,
        gap_behind_ms=gap_behind_ms,
        gap_behind_gained_ms=behind_gained,
        repair_reasons=() if damage_line else repairs,
        damage_info_line=damage_line,
        position=end_position,
        lead_since=lead_since,
        lap=int(lap),
        pitted=bool(pitted),
        fuel_margin_laps=margin,
        battle=battle,
        phase5_call=phase5_call,
    )
    hits = [hit for hit in (scored.get("reasons") or []) if isinstance(hit, dict)]
    critical = any(
        int(hit.get("score") or 0) >= 5
        for hit in hits
        if str(hit.get("code") or "") != "box"
    )
    window_radio = previous.get("window_radio") if isinstance(previous.get("window_radio"), dict) else {}
    window_event = None
    window_next = window_radio
    wet_box_feed = bool(
        isinstance(strategy, dict)
        and strategy.get("call_reason") == "wet_crossover"
        and str(strategy.get("call") or "").upper() == "BOX"
    )
    if window_tick and not critical and not wet_box_feed:
        window_event, window_next = advance_window_radio(
            window_radio,
            strategy=strategy,
            live_lap=int(live_lap),
            pitted=bool(pitted),
        )
        if window_event:
            phase = str(window_event.get("phase") or "")
            window = window_event.get("window") if isinstance(window_event.get("window"), dict) else None
            far = False
            if phase == "approaching" and isinstance(window, dict):
                try:
                    far = int(window["first"]) >= int(live_lap) + 3
                except (KeyError, TypeError, ValueError):
                    far = False
            hits.append(
                {
                    "score": 4,
                    "code": f"pit_window:{phase}",
                    "priority_code": "pit_window_far" if far else "pit_window_now",
                    "line": window_event.get("line") or "",
                    "token": phase,
                    "window_fp": window_fingerprint(window, phase, strategy=strategy),
                }
            )
        elif window_next:
            reminder = pit_window_context_reminder(
                window_radio=window_next,
                strategy=strategy,
                live_lap=int(live_lap),
                wear_delta=wear_delta,
                tyre_age=tyre_age,
            )
            if reminder is not None:
                hits.append(reminder)
    memory = copy_radio_memory(previous.get("radio_memory"))
    from telemetry.weather_snapshot import snapshot_from_telemetry as weather_snap_from_tel
    from telemetry.wet_weather_radio import (
        append_wet_weather_hits,
        commit_wet_weather_memory,
        filter_hits_for_wet_box,
        merge_fuel_critical_hits,
    )

    weather_snap = weather_snap_from_tel(telemetry) if isinstance(telemetry, dict) else None
    crossover = strategy.get("wet_crossover") if isinstance(strategy, dict) else None
    player_idx = vehicle_idx
    try:
        player_idx = int(player_idx) if player_idx is not None else None
    except (TypeError, ValueError):
        player_idx = None
    field_tyres = None
    if isinstance(telemetry, dict):
        from telemetry.opponent_field import snapshot_from_telemetry as field_snap

        snap = field_snap(telemetry)
        field_tyres = {}
        for car in snap.get("cars") or []:
            if not isinstance(car, dict):
                continue
            code = car.get("compound_actual")
            if code is None:
                continue
            idx = car.get("vehicle_idx")
            if idx is None:
                idx = car.get("index")
            if idx is None:
                logger.warning("field car missing vehicle_idx/index in weather radio path")
                continue
            try:
                age = car.get("tyre_age_laps")
                if age is None:
                    age = car.get("tyre_age") or 0
                field_tyres[int(idx)] = (int(code), int(age))
            except (TypeError, ValueError) as exc:
                logger.warning("field tyre parse failed for idx=%s: %s", idx, exc)
                continue
    session_weather = None
    if isinstance(telemetry, dict):
        sess = telemetry.get("session") if isinstance(telemetry.get("session"), dict) else {}
        try:
            session_weather = int(sess.get("weather")) if sess.get("weather") is not None else None
        except (TypeError, ValueError):
            session_weather = None
    current_compound = None
    if isinstance(tyres, dict):
        try:
            current_compound = int(tyres.get("compound_actual") or tyres.get("compound"))
        except (TypeError, ValueError):
            current_compound = None
    hits = append_wet_weather_hits(
        hits,
        memory,
        weather_snapshot=weather_snap,
        crossover_trace=crossover,
        field_tyres=field_tyres,
        player_index=player_idx,
        live_lap=int(live_lap),
        schedule_lap=int(lap),
        pitted=bool(pitted),
        strategy=strategy if isinstance(strategy, dict) else None,
        session_weather=session_weather,
        current_compound=current_compound,
        box_call_lap=not bool(pitted) and str(action or "").upper() == "BOX",
    )
    total_laps = None
    if isinstance(strategy, dict):
        try:
            total_laps = int(strategy.get("total_laps"))
        except (TypeError, ValueError):
            total_laps = None
    hits = adjust_tyres_limit_hits(
        hits,
        strategy=strategy if isinstance(strategy, dict) else None,
        live_lap=int(live_lap),
        total_laps=total_laps,
        pitted=bool(pitted),
    )
    hits = adjust_fuel_critical_hits(hits, margin_laps=margin, pitted=bool(pitted), memory=memory)
    hits = filter_hits_for_wet_box(hits, strategy=strategy if isinstance(strategy, dict) else None)
    hits = merge_fuel_critical_hits(hits)
    sync_fuel_armed_state(memory, margin_laps=margin, pitted=bool(pitted))
    if pitted:
        pit_topic = memory.setdefault("topics", {}).get("pit_window")
        if isinstance(pit_topic, dict):
            pit_topic["armed"] = False
    topics = memory.setdefault("topics", {})
    for hit in hits:
        if hit.get("code") == "box":
            enrich_box_hit(
                hit,
                strategy=strategy,
                live_lap=int(live_lap),
                repair_reasons=repairs,
                prev_topic=topics.get("box") if isinstance(topics.get("box"), dict) else None,
                lap=int(lap),
            )
    controls = driver_controls if driver_controls is not None else previous.get("driver_controls")
    if not isinstance(controls, dict):
        controls = observed_driver_controls(None)
    chosen, speak = select_call(hits, memory, int(lap))
    commit_wet_weather_memory(
        memory,
        chosen_code=str(chosen.get("code") or ""),
        hits=hits,
        spoke=bool(speak),
    )
    pit_spoke = speak and str(chosen.get("code") or "").startswith("pit_window:")
    if window_event and not pit_spoke:
        # The window line lost to another call. Keep the previous state so it can be said next lap.
        window_radio_out = window_radio
    elif window_tick and not critical:
        window_radio_out = window_next
    else:
        window_radio_out = window_radio
    importance = {
        "score": int(chosen.get("score") or 0),
        "code": str(chosen.get("code") or "quiet"),
        "line": str(chosen.get("line") or ""),
        "reasons": hits,
    }
    last_spoken = previous.get("last_spoken")
    if speak:
        last_spoken = {"code": importance["code"], "score": importance["score"], "lap": int(lap)}
    notes = [n for n in (previous.get("driver_notes") or []) if isinstance(n, dict)]
    mute_identical_pit_window_feed = False
    if speak and importance["code"] == "pit_window:strategy_update":
        chosen_hit = next((h for h in hits if h.get("code") == importance["code"]), None)
        if isinstance(chosen_hit, dict):
            probe = copy_radio_memory(previous.get("radio_memory"))
            if not _call_is_new(chosen_hit, probe, int(lap)):
                mute_identical_pit_window_feed = True
    return {
        "updated_utc": _now(),
        "session_uid": None if session_uid is None else str(session_uid),
        "track_id": _brief_track_id(track_id, previous, telemetry),
        "vehicle_idx": vehicle_idx,
        "lap": int(lap),
        "live_lap": int(live_lap),
        "action": action,
        "decision_reason": decision_reason,
        "confidence": confidence,
        "importance": importance["score"],
        "radio_code": importance["code"],
        "radio_line": importance["line"],
        "speak": speak,
        "reasons": importance["reasons"],
        "pace": pace or {},
        "tyres": tyres or {},
        "fuel": fuel or {},
        "gaps": {
            "ahead_ms": gap_ahead_ms,
            "behind_ms": gap_behind_ms,
            "leader_ms": gap_leader_ms,
            "ahead_closed_ms": ahead_closed,
            "behind_gained_ms": behind_gained,
        },
        "repairs": list(repair_reasons or []),
        "driver_controls": controls,
        "predictions": predictions or {},
        "strategy": strategy or {},
        "forecast": forecast or {},
        # Track status is set by plan_track_radio, never by a lap: carry it over.
        "track": previous.get("track") if isinstance(previous.get("track"), dict) else {},
        "gap_history": history,
        "driver_notes": notes,
        "last_spoken": last_spoken,
        "window_radio": window_radio_out,
        "mute_identical_pit_window_feed": mute_identical_pit_window_feed,
        "radio_memory": memory,
        "position": end_position,
        "lead_since": lead_since,
        "battle": battle,
    }


def plan_track_radio(
    previous: dict[str, Any],
    event: Any,
    *,
    session_uid: Any = None,
    vehicle_idx: Any = None,
) -> Optional[dict[str, Any]]:
    """Merge a track status event (``track_status.TrackEvent``) into a brief. Does not write the file.

    Always speaks: the score is fixed and ``speak_allowed`` is not consulted. No call is made
    here. ``action`` is cleared because the last call was made on a green lap and is stale;
    the next completed lap (or a later strategy step) sets it again.
    """
    importance = track_importance(getattr(event, "kind", ""))
    if importance is None:
        return None
    brief = {**empty_brief(), **previous}
    prev_track = previous.get("track") if isinstance(previous.get("track"), dict) else {}
    live_lap = getattr(event, "lap", None)
    since = prev_track.get("since_lap")
    if event.kind in ("sc_deployed", "vsc_deployed", "red_flag"):
        since = live_lap
    elif event.kind == "restart":
        since = None
    track = {
        "phase": event.phase,
        "kind": event.kind,
        "lap": live_lap,
        "since_lap": since,
        "session_time": getattr(event, "session_time", None),
        "updated_utc": _now(),
    }
    done = brief.get("lap")
    if done is None:
        done = max(0, int(live_lap) - 1) if live_lap else 0
    brief.update(
        {
            "updated_utc": _now(),
            "session_uid": brief.get("session_uid") if session_uid is None else str(session_uid),
            "vehicle_idx": brief.get("vehicle_idx") if vehicle_idx is None else vehicle_idx,
            "lap": int(done),
            "live_lap": int(live_lap) if live_lap else brief.get("live_lap") or int(done) + 1,
            "action": None,
            "decision_reason": f"Track status: {event.phase}",
            "confidence": None,
            "importance": importance["score"],
            "radio_code": importance["code"],
            "radio_line": importance["line"],
            "speak": True,
            "reasons": importance["reasons"],
            # The green-lap plan says "box this lap" or not; under a track status that is stale.
            # Repairs, forecast, gaps and driver notes stay: they are still true.
            "strategy": {},
            "track": track,
            "last_spoken": {"code": importance["code"], "score": importance["score"], "lap": int(done)},
        }
    )
    return brief


def plan_track_decision(
    previous: dict[str, Any],
    decision: dict[str, Any],
    *,
    session_uid: Any = None,
    vehicle_idx: Any = None,
) -> dict[str, Any]:
    """Merge a safety car / VSC strategy decision (``sc_strategy``) into a brief. Does not write the file.

    BOX and STAY_OUT become the brief action. STAND_BY and "unavailable" speak but leave the
    action empty: there is no call to repeat when the driver asks. ``track`` is not touched.
    """
    from telemetry.sc_strategy import BOX, STAY_OUT, brief_decision, decision_line

    brief = {**empty_brief(), **previous}
    action = decision.get("action") if decision.get("available") else None
    action = action if action in (BOX, STAY_OUT) else None
    line = decision_line(decision)
    reason = decision.get("reason")
    code = f"track:decision:{action or 'stand_by'}"
    done = brief.get("lap") or 0
    brief.update(
        {
            "updated_utc": _now(),
            "session_uid": brief.get("session_uid") if session_uid is None else str(session_uid),
            "vehicle_idx": brief.get("vehicle_idx") if vehicle_idx is None else vehicle_idx,
            "action": action,
            "decision_reason": f"Track status: {reason}" if reason else "Track status",
            "confidence": None,
            "importance": 5,
            "radio_code": code,
            "radio_line": line,
            "speak": True,
            "reasons": [{"score": 5, "code": code, "line": line}],
            "strategy": brief_decision(decision),
            "last_spoken": {"code": code, "score": 5, "lap": int(done)},
        }
    )
    return brief


def commit_radio(brief: dict[str, Any], path: Optional[Path] = None) -> dict[str, Any]:
    payload = brief
    if str(brief.get("radio_code") or "") == "strategy:new_plan" and not isinstance(brief.get("strategy"), dict):
        payload = {**read_brief(path, session_uid=brief.get("session_uid")), **brief}
    write_brief(payload, path)
    return payload
