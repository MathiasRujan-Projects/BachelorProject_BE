"""Read-only views of the race context already built for one question.

These adapters do not call the strategy search, fit a model, or open SQL.
A missing figure is reported as unavailable.
"""
from __future__ import annotations

from typing import Any, Callable, Optional

from telemetry.prerace_strategy import load_snapshot
from telemetry.voice_talkback.context import RaceContext, uid_key
from telemetry.voice_talkback.v2.contract import ToolReport


def _basis(ctx: RaceContext) -> dict[str, Any]:
    return {
        "session_uid": ctx.session_uid,
        "live_lap": ctx.live_lap,
        "completed_lap": ctx.completed_lap,
        "decision_fresh": ctx.decision_fresh,
        "decision_age_s": ctx.decision_age_s,
    }


def _report(
    ctx: RaceContext,
    name: str,
    *,
    available: bool,
    source: str,
    result: Optional[dict[str, Any]] = None,
    error: Optional[str] = None,
) -> ToolReport:
    return ToolReport(
        name=name,
        available=available,
        source=source,
        session_uid=ctx.session_uid,
        basis=_basis(ctx),
        result=result or {},
        error=error,
    )


def current_race_state(ctx: RaceContext) -> ToolReport:
    available = ctx.session_uid not in (None, "", "0") or ctx.live_lap is not None
    return _report(
        ctx,
        "current_race_state",
        available=bool(available) and not ctx.finished,
        source="live_udp" if ctx.position_source == "observed_udp" else ctx.position_source or "missing",
        result={
            "live_lap": ctx.live_lap,
            "completed_lap": ctx.completed_lap,
            "total_laps": ctx.total_laps,
            "position": ctx.position,
            "position_source": ctx.position_source,
            "finished": ctx.finished,
            "track_phase": ctx.track_phase,
        },
        error=None if available and not ctx.finished else "no live race picture",
    )


def operational_strategy(ctx: RaceContext) -> ToolReport:
    strategy = ctx.strategy if isinstance(ctx.strategy, dict) else {}
    available = bool(ctx.decision_fresh and strategy.get("available") and ctx.action)
    return _report(
        ctx,
        "operational_strategy",
        available=available,
        source="phase5" if available else "missing",
        result={
            "action": ctx.action,
            "plan": strategy.get("plan"),
            "target_lap": strategy.get("target_lap"),
            "call_reason": strategy.get("call_reason"),
            "fresh": ctx.decision_fresh,
        },
        error=None if available else "no current strategy call",
    )


def pit_window(ctx: RaceContext) -> ToolReport:
    strategy = ctx.strategy if isinstance(ctx.strategy, dict) else {}
    window = strategy.get("pit_window") if isinstance(strategy.get("pit_window"), dict) else {}
    first = window.get("first_lap")
    available = bool(ctx.decision_fresh and first is not None)
    return _report(
        ctx,
        "pit_window",
        available=available,
        source="phase5" if available else "missing",
        result={"first_lap": first, "last_lap": window.get("last_lap"), "target_lap": strategy.get("target_lap")},
        error=None if available else "no current pit window",
    )


def player_recent_laps(ctx: RaceContext) -> ToolReport:
    available = isinstance(ctx.player_last_lap_ms, int)
    return _report(
        ctx,
        "player_recent_laps",
        available=available,
        source="live_udp" if available else "missing",
        result={"last_lap_time_ms": ctx.player_last_lap_ms, "pace_delta_ms": ctx.pace_delta_ms},
        error=None if available else "no completed player lap in the live snapshot",
    )


def opponent_recent_laps(ctx: RaceContext) -> ToolReport:
    rows = []
    for car in ctx.field_cars or []:
        if not isinstance(car, dict) or car.get("player"):
            continue
        rows.append(
            {
                "name": car.get("name"),
                "position": car.get("position"),
                "vehicle_idx": car.get("vehicle_idx"),
                "last_lap_time_ms": car.get("last_lap_time_ms"),
                "compound_actual": car.get("compound_actual"),
                "tyre_age_laps": car.get("tyre_age_laps"),
            }
        )
    usable = [row for row in rows if isinstance(row.get("last_lap_time_ms"), int)]
    return _report(
        ctx,
        "opponent_recent_laps",
        available=bool(usable),
        source="live_udp" if usable else "missing",
        result={"cars": rows},
        error=None if usable else "no opponent lap time in the live snapshot",
    )


def tyre_state(ctx: RaceContext) -> ToolReport:
    available = ctx.tyre_wear is not None or ctx.tyre_age is not None or ctx.wear_delta is not None
    return _report(
        ctx,
        "tyre_state",
        available=available,
        source="live_udp" if available else "missing",
        result={
            "tyre_wear": ctx.tyre_wear,
            "tyre_age": ctx.tyre_age,
            "wear_delta": ctx.wear_delta,
            "tyre_life": ctx.tyre_life,
            "tyre_life_source": ctx.tyre_life_source,
        },
        error=None if available else "no tyre figure",
    )


def relevant_telemetry(ctx: RaceContext) -> ToolReport:
    ahead = ctx.gap_ahead.source if ctx.gap_ahead is not None else "missing"
    behind = ctx.gap_behind.source if ctx.gap_behind is not None else "missing"
    return _report(
        ctx,
        "relevant_telemetry",
        available=ahead == "observed_udp" or behind == "observed_udp" or ctx.fuel_source != "missing",
        source="live_udp",
        result={
            "gap_ahead_ms": ctx.gap_ahead.ms,
            "gap_ahead_source": ahead,
            "gap_behind_ms": ctx.gap_behind.ms,
            "gap_behind_source": behind,
            "fuel_surplus_laps": ctx.fuel_surplus_laps,
            "fuel_margin": ctx.fuel_margin,
            "fuel_source": ctx.fuel_source,
            "damage_reported": bool(ctx.damage),
        },
        error=None if ahead == "observed_udp" or behind == "observed_udp" or ctx.fuel_source != "missing" else "no measured gap or fuel figure",
    )


def strategy_alternatives(ctx: RaceContext) -> ToolReport:
    strategy = ctx.strategy if isinstance(ctx.strategy, dict) else {}
    alternative = strategy.get("alternative")
    available = bool(ctx.decision_fresh and alternative)
    return _report(
        ctx,
        "strategy_alternatives",
        available=available,
        source="phase5" if available else "missing",
        result={
            "plan": strategy.get("plan"),
            "alternative": alternative,
            "alternative_loss_s": strategy.get("alternative_loss_s"),
        },
        error=None if available else "no published alternative on the current brief",
    )


def degradation_estimate(ctx: RaceContext) -> ToolReport:
    available = ctx.tyre_life is not None and ctx.tyre_life_source == "phase5_forecast" and ctx.decision_fresh
    return _report(
        ctx,
        "degradation_estimate",
        available=available,
        source="phase5_forecast" if available else "missing",
        result={"tyre_laps_to_cliff": ctx.tyre_life, "wear_delta": ctx.wear_delta},
        error=None if available else "no tyre-life estimate from the model",
    )


def race_conditions(ctx: RaceContext) -> ToolReport:
    available = ctx.weather_code is not None or ctx.safety_car is not None or ctx.track_temperature is not None
    return _report(
        ctx,
        "race_conditions",
        available=available,
        source="live_udp" if available else "missing",
        result={
            "weather_code": ctx.weather_code,
            "rain_percentage": ctx.rain_percentage,
            "track_temperature": ctx.track_temperature,
            "safety_car": ctx.safety_car,
            "track_phase": ctx.track_phase,
        },
        error=None if available else "no weather or race-control figure",
    )


_HIGH_TRAFFIC = frozenset({"close_group", "pit_train", "close_traffic", "slower_traffic"})


def _shadow_traffic_high(shadow: dict[str, Any], rejoin: dict[str, Any]) -> tuple[bool, list[str]]:
    kinds: list[str] = []
    if isinstance(rejoin, dict) and rejoin.get("traffic_risk"):
        kinds.append(str(rejoin.get("traffic_risk")))
    for row in (shadow.get("candidates") or []):
        if isinstance(row, dict) and row.get("traffic_risk"):
            kinds.append(str(row.get("traffic_risk")))
    return any(kind in _HIGH_TRAFFIC for kind in kinds), kinds


def shadow_strategy_evidence(ctx: RaceContext) -> ToolReport:
    """Phase 8 shadow strategy evidence: undercut/overcut/pit-rejoin shadow evaluations.
    
    This is read-only evidence from the shadow file, labeled as NOT a pit call.
    Missing, stale, or other-session files => unavailable.
    """
    if ctx.shadow_state in ("missing", "other_session", "stale"):
        return _report(
            ctx,
            "shadow_strategy_evidence",
            available=False,
            source=ctx.shadow_state,
            error=f"shadow file is {ctx.shadow_state}",
        )
    
    shadow = ctx.shadow_strategy if isinstance(ctx.shadow_strategy, dict) else {}
    rejoin = ctx.shadow_rejoin if isinstance(ctx.shadow_rejoin, dict) else {}

    available = bool(shadow or rejoin)
    traffic_high, traffic_kinds = _shadow_traffic_high(shadow, rejoin)

    return _report(
        ctx,
        "shadow_strategy_evidence",
        available=available,
        source="phase8_shadow" if available else "missing",
        result={
            "shadow_label": "NOT_A_PIT_CALL",
            "shadow_state": ctx.shadow_state,
            "recommendation": shadow.get("recommendation"),
            "undercut_overcut": {
                "feasible": shadow.get("feasible"),
                "recommendation": shadow.get("recommendation"),
                "traffic_high": traffic_high,
                "candidate_traffic_risks": traffic_kinds,
            }
            if shadow
            else None,
            "rejoin": {
                "status": rejoin.get("status"),
                "predicted_rejoin_position": rejoin.get("predicted_rejoin_position"),
                "evidence_quality": rejoin.get("evidence_quality"),
                "pit_loss_reliability": rejoin.get("pit_loss_reliability"),
                "traffic_risk": rejoin.get("traffic_risk"),
            }
            if rejoin
            else None,
        },
        error=None if available else "no shadow strategy evidence available",
    )


def _track_id(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _prerace_identity(ctx: RaceContext, session: dict[str, Any]) -> tuple[bool, str, Optional[str], dict[str, Any]]:
    """Decide whether a saved pre-race plan belongs to this context.

    A provisional circuit match is allowed only while the lifecycle is
    ``pre_race_provisional`` and both sides name the same track id. It is not a
    session binding. Once the live session is confirmed, the plan is returned
    only when the session uid matches or a verified binding says this track was
    bound to that uid. ``operational_promoted`` stays false on every path.
    """
    snapshot_uid = uid_key(session.get("session_uid"))
    context_uid = uid_key(ctx.session_uid)
    snap_track = _track_id(session.get("track_id"))
    phase = getattr(ctx, "lifecycle_phase", None) or "idle"
    uids_known = snapshot_uid not in (None, "0") and context_uid not in (None, "0")
    uids_match = uids_known and snapshot_uid == context_uid
    uids_differ = uids_known and snapshot_uid != context_uid
    flags = {"operational_promoted": False, "bound_to_session": False}

    if (
        phase == "pre_race_provisional"
        and snap_track is not None
        and getattr(ctx, "provisional_track_id", None) is not None
        and snap_track == ctx.provisional_track_id
    ):
        if uids_differ:
            return (
                False,
                "other_session",
                f"snapshot is for session {snapshot_uid}, context is {context_uid}",
                flags,
            )
        return (
            True,
            "phase10_prerace",
            None,
            {
                **flags,
                "identity": "provisional_track_match",
                "bound_to_session": False,
            },
        )

    if phase == "live_confirmed" and getattr(ctx, "bound_to_session", False):
        bound_uid = uid_key(getattr(ctx, "bound_session_uid", None))
        bound_track = getattr(ctx, "bound_track_id", None)
        prior = {
            uid_key(item)
            for item in getattr(ctx, "bound_prior_session_uids", ()) or ()
        }
        prior.discard(None)
        prior.discard("0")
        track_ok = snap_track is not None and bound_track is not None and snap_track == bound_track
        uid_ok = context_uid not in (None, "0") and bound_uid == context_uid
        if track_ok and uid_ok and (
            snapshot_uid in (None, "0") or snapshot_uid == context_uid or snapshot_uid in prior
        ):
            identity = "session_match" if snapshot_uid == context_uid else "verified_binding"
            return (
                True,
                "phase10_prerace",
                None,
                {**flags, "identity": identity, "bound_to_session": True},
            )

    if phase == "mismatch" and not uids_match:
        return (
            False,
            "mismatch",
            "provisional plan does not match the live session",
            flags,
        )

    if context_uid in (None, "0"):
        return (
            False,
            "identity_unverified",
            "context session_uid missing; cannot verify snapshot identity",
            flags,
        )
    if snapshot_uid in (None, "0"):
        return (
            False,
            "identity_unverified",
            "snapshot session_uid missing; cannot verify identity",
            flags,
        )
    if snapshot_uid != context_uid:
        return (
            False,
            "other_session",
            f"snapshot is for session {snapshot_uid}, context is {context_uid}",
            flags,
        )
    return (
        True,
        "phase10_prerace",
        None,
        {**flags, "identity": "session_match", "bound_to_session": False},
    )


def prerace_strategy_snapshot(ctx: RaceContext) -> ToolReport:
    """Phase 10 pre-race strategy snapshot.
    
    This is read-only evidence from the saved snapshot file, never promoted to operational.
    Missing file => unavailable. Identity mismatch => unavailable.
    """
    try:
        data = load_snapshot()
    except Exception as exc:
        return _report(
            ctx,
            "prerace_strategy_snapshot",
            available=False,
            source="error",
            error=f"snapshot load failed: {type(exc).__name__}",
        )
    
    if not isinstance(data, dict) or not data:
        return _report(
            ctx,
            "prerace_strategy_snapshot",
            available=False,
            source="missing",
            error="prerace snapshot file does not exist or is empty",
        )
    
    current = data.get("current") if isinstance(data.get("current"), dict) else {}
    recommended = current.get("recommended") if isinstance(current.get("recommended"), dict) else {}
    session = current.get("session") if isinstance(current.get("session"), dict) else {}
    
    if not current or not recommended:
        return _report(
            ctx,
            "prerace_strategy_snapshot",
            available=False,
            source="missing",
            error="no prerace plan in snapshot",
        )
    
    available, source, error, identity = _prerace_identity(ctx, session)
    if not available:
        return _report(
            ctx,
            "prerace_strategy_snapshot",
            available=False,
            source=source,
            error=error,
            result={
                "operational_promoted": False,
                "bound_to_session": False,
                "identity": identity.get("identity") or source,
            },
        )

    return _report(
        ctx,
        "prerace_strategy_snapshot",
        available=True,
        source=source,
        result={
            "operational_promoted": False,
            "bound_to_session": bool(identity.get("bound_to_session")),
            "identity": identity.get("identity"),
            "status": current.get("status"),
            "version": current.get("version"),
            "session_uid": session.get("session_uid"),
            "track_id": session.get("track_id"),
            "recommended_stops": recommended.get("stops"),
            "recommended_pit_laps": recommended.get("pit_laps"),
            "recommended_compounds": recommended.get("compounds"),
            "margin_to_next_ms": current.get("margin_to_next_ms"),
            "tied": current.get("tied"),
            "time_basis": current.get("time_basis"),
        },
        error=None,
    )


_TOOLS: tuple[Callable[[RaceContext], ToolReport], ...] = (
    current_race_state,
    operational_strategy,
    pit_window,
    player_recent_laps,
    opponent_recent_laps,
    tyre_state,
    relevant_telemetry,
    strategy_alternatives,
    degradation_estimate,
    race_conditions,
    shadow_strategy_evidence,
    prerace_strategy_snapshot,
)


def collect_tools(ctx: RaceContext) -> list[ToolReport]:
    reports: list[ToolReport] = []
    for tool in _TOOLS:
        try:
            reports.append(tool(ctx))
        except Exception as exc:
            reports.append(
                _report(
                    ctx,
                    getattr(tool, "__name__", "tool"),
                    available=False,
                    source="error",
                    error=type(exc).__name__,
                )
            )
    return reports
