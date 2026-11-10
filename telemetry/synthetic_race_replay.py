"""
Isolated Race Engineer adapter for synthetic Barcelona races.

Mode 1: fixed-telemetry causal replay (engineer cannot change the race).
Mode 2: limited closed-loop (BOX after lap L executes as an in-lap at L+1).

Never writes Postgres. Never touches active.json or ns1 freeze files for
promotion. Isolated radio briefs stay in memory.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np

from telemetry.decision_engine import (
    ENGINE_VERSION,
    EngineConfig,
    GapContext,
    Predictions,
    decide,
    pit_entry_before_finish,
)
from telemetry.feature_validator import COMPOUND_NAMES
from telemetry.lap_builder import find_backend_dir
from telemetry.ml_models import (
    ENGINE_MODEL,
    MLSample,
    build_samples,
    extract_features,
    fit_bundle,
    predict_bundle,
    to_jsonable,
)
from telemetry.next_stint import NextStintModel
from telemetry.pit_context import PitContext
from telemetry.pit_loss import load_active_stops, pit_loss_for, profile_as_of, read_active as read_pit_loss_active
from telemetry.pit_window import Calibration, load_for_model, models_dir as pit_window_models_dir
from telemetry.race_brief import empty_brief, plan_radio, plan_track_decision
from telemetry.race_engineer_message import format_race_engineer_message
from telemetry.race_state import LapSnapshot, build_race_state, is_green_lap, snapshots_from_db
from telemetry.sc_strategy import decide_under_track_status
from telemetry.strategy_model import fit_prior, forecast
from telemetry.strategy_sim import (
    assumed_damage_cost,
    brief_forecast,
    brief_strategy,
    engineer_model_name,
    simulate,
)
from telemetry.synthetic_race import (
    C3,
    C4,
    GENERATOR_VERSION,
    SCENARIO_IDS,
    SCENARIO_SHORT,
    TRACK_NAME,
    VEHICLE_IDX,
    HistoricalCalibration,
    ScenarioSpec,
    attach_derived,
    calibrate_barcelona,
    default_tyre_sets,
    dump_json,
    dump_jsonl,
    file_sha256,
    generate_fixed_race,
    initial_world,
    is_synthetic_session_uid,
    output_dir,
    pack_race,
    pick_pit_compound,
    pit_context_for,
    scenario_specs,
    snapshots_only,
    step_lap,
    tyre_sets_from_records,
)

logger = logging.getLogger("telemetry.synthetic_race_replay")

ADAPTER_LIMITS = (
    "No UDP, no live tyre_set packets (synthetic PitContext), no ElevenLabs voice.",
    "Radio uses plan_radio / plan_track_decision in memory; does not write models/phase4/race_brief.json.",
    "Damage cost is assumed_damage_cost(), not a per-session wing fit.",
    "Closed-loop driver_compliance=1.0 is deterministic full compliance for this evaluation; "
    "values below 1.0 skip optional Phase 5 BOX only (SC BOX still executes if legal).",
    "SC onset calls decide_under_track_status then plan_track_decision (live orchestration path).",
    "Synthetic PitContext depletes fitted sets after each executed stop; it never invents a set.",
    "previous_call hysteresis is passed into simulate, matching live_race_engineer.",
    "BOX after completed lap L executes as an in-lap at the end of L+1 only if L+1 < total_laps.",
)


@dataclass
class EngineerContext:
    bundle: Any
    prior: Any
    pit_loss: dict[str, Any]
    pit_window: Optional[Calibration]
    damage: Any
    next_stint: Optional[NextStintModel] = None
    ns1_window: Optional[Calibration] = None
    train_session_uids: list[str] = field(default_factory=list)
    pit_window_version: Optional[str] = None
    pit_loss_version: Optional[str] = None


def _sample(current: LapSnapshot, prefix: Sequence[LapSnapshot]) -> MLSample:
    feats = extract_features(current, prefix)
    return MLSample(
        session_uid=current.session_uid,
        vehicle_idx=current.vehicle_idx,
        lap_number=current.lap_number,
        track=current.track,
        compound_at_start=current.compound_at_start,
        features=feats,
    )


def load_frozen_ns1() -> NextStintModel:
    path = find_backend_dir() / "models" / "phase6" / "next_stint" / "ns1" / "model.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    return NextStintModel(
        coef=list(raw["coef"]),
        ranges=[list(r) for r in raw["ranges"]],
        n0_laps=raw.get("n0_laps"),
        n_stints=int(raw.get("n_stints") or 0),
        train_session_uids=list(raw.get("train_session_uids") or []),
        version=str(raw.get("version") or "ns1"),
    )


def load_ns1_locked_calibration() -> Calibration:
    path = (
        find_backend_dir()
        / "models"
        / "phase6"
        / "ns1_validation_2026-11-10"
        / "dev_calibration"
        / "ns1.json"
    )
    cal = Calibration.from_json(json.loads(path.read_text(encoding="utf-8")))
    if cal.engineer_model != "ns1":
        raise AssertionError("refusing non-ns1 locked calibration")
    return cal


def _pit_window_active_name() -> Optional[str]:
    active = pit_window_models_dir() / "active.json"
    if not active.exists():
        return None
    raw = json.loads(active.read_text(encoding="utf-8"))
    return raw.get("active")


def build_engineer_context(real_snaps: Sequence[LapSnapshot]) -> EngineerContext:
    """Fit Phase 4/5 on real races only. Synthetic UIDs must not be present."""
    if any(is_synthetic_session_uid(s.session_uid) for s in real_snaps):
        raise AssertionError("real snapshot corpus contains a synthetic session_uid")
    samples = build_samples(real_snaps)
    bundle = fit_bundle(samples)
    prior = fit_prior(real_snaps)
    stops = load_active_stops()
    profile = profile_as_of(stops) if stops else None
    pit = pit_loss_for(profile, TRACK_NAME)
    window = load_for_model(engineer_model_name(None, None))
    ns1 = load_frozen_ns1()
    ns1_cal = load_ns1_locked_calibration()
    return EngineerContext(
        bundle=bundle,
        prior=prior,
        pit_loss=pit,
        pit_window=window,
        damage=assumed_damage_cost(),
        next_stint=ns1,
        ns1_window=ns1_cal,
        train_session_uids=[str(u) for u in bundle.train_session_uids],
        pit_window_version=_pit_window_active_name(),
        pit_loss_version=(read_pit_loss_active() or {}).get("active"),
    )


def _tyre_ctx(current: LapSnapshot, total: int, extra: Optional[dict[str, Any]] = None) -> PitContext:
    rows = (extra or {}).get("tyre_sets") if extra else None
    if rows:
        return pit_context_for(tyre_sets_from_records(rows), total)
    return pit_context_for(
        default_tyre_sets(int(current.compound_at_start or 17), float(current.wear_avg_end or 0)),
        total,
    )


def run_engineer_lap(
    ctx: EngineerContext,
    current: LapSnapshot,
    prefix: Sequence[LapSnapshot],
    extra: dict[str, Any],
    *,
    total_laps: int,
    use_ns1: bool = False,
    brief: Optional[dict[str, Any]] = None,
    previous_call: Optional[str] = None,
) -> dict[str, Any]:
    """Causal: prefix and current are laps <= L. No L+1 snapshot is passed."""
    if any(s.lap_number > current.lap_number for s in prefix):
        raise AssertionError("future lap leaked into engineer prefix")
    hist = [s for s in prefix if s.lap_number <= current.lap_number]
    state = build_race_state(current, hist)
    sample = _sample(current, hist)
    pred_payload = predict_bundle(ctx.bundle, sample, ENGINE_MODEL)
    predictions = Predictions.from_bundle_output(pred_payload)
    gaps = GapContext(
        avg_delta_to_front_ms=extra.get("gap_ahead_ms"),
        avg_delta_to_leader_ms=extra.get("gap_leader_ms"),
    )
    ns = ctx.next_stint if use_ns1 else None
    window = ctx.ns1_window if use_ns1 else ctx.pit_window
    fc_raw = forecast(current, hist, ctx.prior, total_laps=total_laps)
    fc = brief_forecast(fc_raw, total_laps)
    sim = simulate(
        current,
        hist,
        ctx.prior,
        total_laps=total_laps,
        damage=None,
        pit_loss=ctx.pit_loss,
        pit_context=_tyre_ctx(current, total_laps, extra),
        window_calibration=window,
        next_stint=ns,
        fresh_pace=None,
        previous_call=previous_call,
    )
    strategy = brief_strategy(sim)
    remaining_ms = None
    if isinstance(sim, dict) and sim.get("available") and isinstance(sim.get("best"), dict):
        remaining_ms = sim["best"].get("total_ms")
    decision = decide(
        state=state,
        current=current,
        features=sample.features,
        predictions=predictions,
        gaps=gaps,
        config=EngineConfig(),
        strategy=strategy,
        forecast=fc,
        total_laps=total_laps,
        history=hist,
    )
    message = format_race_engineer_message(
        processed_lap=current.lap_number,
        state=state,
        decision=decision,
        gaps=gaps,
        strategy=strategy,
        forecast=fc,
    )
    radio = None
    nxt_brief = brief if brief is not None else empty_brief()
    try:
        nxt_brief = plan_radio(
            nxt_brief,
            lap=current.lap_number,
            live_lap=current.lap_number + 1,
            session_uid=str(current.session_uid),
            vehicle_idx=current.vehicle_idx,
            action=decision.get("action"),
            decision_reason=decision.get("reason"),
            confidence=decision.get("confidence"),
            delta_previous_ms=current.delta_previous_lap_ms,
            pace_delta_ms=current.pace_delta_from_stint_baseline_ms,
            wear_delta=current.wear_delta_avg,
            tyre_age=current.tyre_age_at_start,
            gap_ahead_ms=extra.get("gap_ahead_ms"),
            gap_behind_ms=extra.get("gap_behind_ms"),
            gap_leader_ms=extra.get("gap_leader_ms"),
            pace=state.get("pace") if isinstance(state.get("pace"), dict) else {},
            tyres=state.get("tyres") if isinstance(state.get("tyres"), dict) else {},
            fuel=state.get("fuel") if isinstance(state.get("fuel"), dict) else {},
            predictions=decision.get("predictions") if isinstance(decision.get("predictions"), dict) else {},
            strategy=strategy,
            forecast=fc,
            pitted=bool(current.pit_this_lap),
            position=current.end_position,
            window_tick=True,
        )
        radio = {
            "importance": nxt_brief.get("importance"),
            "radio_code": nxt_brief.get("radio_code"),
            "radio_line": nxt_brief.get("radio_line"),
            "speak": bool(nxt_brief.get("radio_line")),
        }
    except Exception as exc:
        radio = {"error": str(exc)}
    nxt_call = previous_call
    if strategy.get("available") and strategy.get("call"):
        nxt_call = strategy.get("call")
    return {
        "lap_number": current.lap_number,
        "decision": decision,
        "strategy": strategy,
        "forecast": fc,
        "radio": radio,
        "message": message,
        "sc_decision": None,
        "brief": nxt_brief,
        "predictions_payload": pred_payload,
        "engineer_model": engineer_model_name(ns, None),
        "predicted_remaining_ms": remaining_ms,
        "previous_call": previous_call,
        "next_call": nxt_call,
    }


def maybe_sc_decision(
    ctx: EngineerContext,
    last_green: LapSnapshot,
    hist: Sequence[LapSnapshot],
    box_lap: int,
    total_laps: int,
    use_ns1: bool,
    extra: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    ns = ctx.next_stint if use_ns1 else None
    extra = extra or {}
    return decide_under_track_status(
        last_green,
        hist,
        ctx.prior,
        period="sc",
        box_lap=box_lap,
        total_laps=total_laps,
        pit_loss=ctx.pit_loss,
        pit_context=_tyre_ctx(last_green, total_laps, extra),
        next_stint=ns,
        fresh_pace=None,
    )


def compact_decision(
    row: dict[str, Any],
    current: LapSnapshot,
    extra: dict[str, Any],
    *,
    total_laps: Optional[int] = None,
) -> dict[str, Any]:
    d = row["decision"]
    st = row.get("strategy") or {}
    fc = row.get("forecast") or {}
    radio = row.get("radio") or {}
    sc_radio = row.get("sc_radio") or {}
    preds = (d.get("predictions") or {}) if isinstance(d, dict) else {}
    pit_entry = (int(current.lap_number) + 1) if d.get("action") == "BOX" else None
    illegal_entry = bool(total_laps and pit_entry is not None and pit_entry >= int(total_laps))
    sets = extra.get("tyre_sets") or []
    n_spare = sum(1 for s in sets if s.get("available") and not s.get("fitted"))
    return {
        "lap_number": current.lap_number,
        "stint_id": current.stint_id,
        "compound": current.compound_at_start,
        "compound_name": extra.get("compound_name"),
        "tyre_age": current.tyre_age_at_start,
        "wear_end": current.wear_avg_end,
        "fuel_end_kg": current.fuel_at_end_kg,
        "lap_time_ms": current.lap_time_ms,
        "pct_full_throttle": extra.get("pct_full_throttle"),
        "pct_heavy_brake": extra.get("pct_heavy_brake"),
        "steering_smoothness_rms": extra.get("steering_smoothness_rms"),
        "had_safety_car": current.had_safety_car,
        "pit_this_lap": current.pit_this_lap,
        "action": d.get("action"),
        "box_source": d.get("box_source"),
        "confidence": d.get("confidence"),
        "confidence_kind": d.get("confidence_kind"),
        "degraded_mode": d.get("degraded_mode"),
        "reason": d.get("reason"),
        "pred_next_lap_time_ms": preds.get("naive_next_lap_time_ms"),
        "pred_next_wear_delta": preds.get("naive_next_wear_delta"),
        "pred_next_fuel_kg": preds.get("naive_rolling_next_fuel_kg"),
        "ridge_next_lap_time_ms": preds.get("next_lap_time_ms"),
        "strategy_available": st.get("available"),
        "box_this_lap": st.get("box_this_lap"),
        "call": st.get("call"),
        "plan": st.get("plan"),
        "target_lap": st.get("target_lap"),
        "pit_window": st.get("pit_window"),
        "recommended_compound": st.get("recommended_compound"),
        "mandatory_stop": st.get("mandatory_stop"),
        "box_now_vs_stay_s": st.get("box_now_vs_stay_s"),
        "predicted_remaining_ms": row.get("predicted_remaining_ms"),
        "fuel_margin_laps": fc.get("fuel_margin_laps") if isinstance(fc, dict) else None,
        "tyre_laps_to_cliff": fc.get("tyre_laps_to_cliff") if isinstance(fc, dict) else None,
        "radio_code": radio.get("radio_code"),
        "radio_line": radio.get("radio_line"),
        "radio_importance": radio.get("importance"),
        "radio_speak": radio.get("speak"),
        "sc_action": (row.get("sc_decision") or {}).get("action") if row.get("sc_decision") else None,
        "sc_radio_code": sc_radio.get("radio_code"),
        "sc_radio_line": sc_radio.get("radio_line"),
        "sc_radio_speak": sc_radio.get("speak"),
        "sc_radio_importance": sc_radio.get("importance"),
        "pit_entry_lap": pit_entry,
        "pit_entry_illegal": illegal_entry,
        "fuel_exhausted": extra.get("fuel_exhausted"),
        "fuel_deficit_kg": extra.get("fuel_deficit_kg"),
        "n_spare_sets": n_spare,
        "pit_fit_error": extra.get("pit_fit_error"),
        "engineer_model": row.get("engineer_model"),
        "engine_version": d.get("engine_version"),
        "quality_parts": d.get("confidence_parts"),
    }


def replay_fixed(
    race: dict[str, Any],
    ctx: EngineerContext,
    *,
    use_ns1: bool = False,
    until_lap: Optional[int] = None,
) -> list[dict[str, Any]]:
    snaps = snapshots_only(race)
    extras = race["extras"]
    total = int(race["total_laps"])
    spec = scenario_specs()[race["scenario_id"]]
    sc_laps = tuple(race.get("sc_laps") or spec.sc_laps)
    brief = empty_brief()
    rows: list[dict[str, Any]] = []
    previous_call = None
    for i, current in enumerate(snaps):
        if until_lap is not None and current.lap_number > until_lap:
            break
        prefix = snaps[: i + 1]
        extra = extras[i]
        if current.lap_number == 1 or current.lap_number % 15 == 0:
            logger.info("replay lap %s/%s uid=%s", current.lap_number, total, current.session_uid)
        out = run_engineer_lap(
            ctx,
            current,
            prefix,
            extra,
            total_laps=total,
            use_ns1=use_ns1,
            brief=brief,
            previous_call=previous_call,
        )
        brief = out.get("brief") or brief
        previous_call = out.get("next_call")
        onset = current.lap_number + 1
        if onset in sc_laps and current.lap_number not in sc_laps:
            try:
                sc = maybe_sc_decision(ctx, current, prefix, onset, total, use_ns1, extra)
                out["sc_decision"] = sc
                brief = plan_track_decision(
                    brief,
                    sc,
                    session_uid=str(current.session_uid),
                    vehicle_idx=current.vehicle_idx,
                )
                out["brief"] = brief
                out["sc_radio"] = {
                    "importance": brief.get("importance"),
                    "radio_code": brief.get("radio_code"),
                    "radio_line": brief.get("radio_line"),
                    "speak": bool(brief.get("speak")),
                }
            except Exception as exc:
                out["sc_decision"] = {"available": False, "action": "STAND_BY", "error": str(exc)}
        rows.append(compact_decision(out, current, extra, total_laps=total))
    return rows


def _next_legal_compound(current: int) -> int:
    for c in (C3, 19, 16, 17, 18):
        if c != current:
            return c
    return C3


def replay_closed_loop(
    cal: HistoricalCalibration,
    spec: ScenarioSpec,
    ctx: EngineerContext,
    *,
    policy: str,
    use_ns1: bool = False,
) -> dict[str, Any]:
    """Engineer BOX after lap L → in-lap at L+1. Exogenous events use spec.seed; tyre noise seed+91."""
    rng_exog = np.random.default_rng(spec.seed)
    rng_tyre = np.random.default_rng(spec.seed + 91)
    world = initial_world(cal, spec)
    raw: list[LapSnapshot] = []
    extras: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    brief = empty_brief()
    pending_inlap = False
    pending_compound = C3
    previous_call = None
    last_action = None
    inv_compounds = {v: k for k, v in COMPOUND_NAMES.items()}
    for n in range(1, cal.total_laps + 1):
        world.lap_number = n
        force = pending_inlap
        nxt_c = pending_compound if force else None
        if n == 1 or n % 15 == 0:
            logger.info("closed-loop %s lap %s/%s policy=%s", spec.scenario_id, n, cal.total_laps, policy)
        snap, extra, world = step_lap(
            world, cal, spec, rng_exog, rng_tyre, force_inlap=force, next_compound=nxt_c
        )
        raw.append(snap)
        extras.append(extra)
        derived = attach_derived(raw)
        current = derived[-1]
        prefix = derived
        out = run_engineer_lap(
            ctx,
            current,
            prefix,
            extra,
            total_laps=cal.total_laps,
            use_ns1=use_ns1,
            brief=brief,
            previous_call=previous_call,
        )
        brief = out.get("brief") or brief
        previous_call = out.get("next_call")
        sc = None
        if (n + 1) in spec.sc_laps and n not in spec.sc_laps:
            try:
                sc = maybe_sc_decision(ctx, current, prefix, n + 1, cal.total_laps, use_ns1, extra)
                out["sc_decision"] = sc
                brief = plan_track_decision(
                    brief,
                    sc,
                    session_uid=str(current.session_uid),
                    vehicle_idx=current.vehicle_idx,
                )
                out["brief"] = brief
                out["sc_radio"] = {
                    "importance": brief.get("importance"),
                    "radio_code": brief.get("radio_code"),
                    "radio_line": brief.get("radio_line"),
                    "speak": bool(brief.get("speak")),
                }
            except Exception as exc:
                sc = {"available": False, "action": "STAND_BY", "error": str(exc)}
                out["sc_decision"] = sc
        action = str(out["decision"].get("action"))
        last_action = action
        execute = False
        rec_name = (out.get("strategy") or {}).get("recommended_compound")
        requested = None
        if rec_name in inv_compounds:
            requested = int(inv_compounds[rec_name])
        compound_choice = pick_pit_compound(world.tyre_sets, world.compound, requested)
        if compound_choice is None:
            compound_choice = _next_legal_compound(world.compound)
        sc_box = bool(sc and sc.get("action") == "BOX")
        comply_optional = float(spec.driver_compliance) >= 1.0
        if policy in ("phase5_v2", "ns1"):
            if (
                action == "BOX"
                and comply_optional
                and not current.pit_this_lap
                and (current.lap_in_stint or 0) >= 3
            ):
                execute = True
            if sc_box:
                execute = True
        elif policy == "fixed_laps":
            execute = (n + 1) in spec.scripted_inlaps
            if execute and spec.compounds_after_stop:
                idx = list(spec.scripted_inlaps).index(n + 1)
                compound_choice = spec.compounds_after_stop[min(idx, len(spec.compounds_after_stop) - 1)]
        elif policy == "wear_heuristic":
            wear = float(current.wear_avg_end or 0)
            age = int(current.tyre_age_at_start or 0)
            execute = (
                (wear >= 40.0 or age >= 24)
                and (current.lap_in_stint or 0) >= 3
                and not current.pit_this_lap
            )
        else:
            raise ValueError(f"unknown closed-loop policy {policy}")
        legal = pit_entry_before_finish(current, cal.total_laps)
        if not legal:
            execute = False
        if execute:
            fitted_choice = pick_pit_compound(world.tyre_sets, world.compound, compound_choice)
            if fitted_choice is None:
                execute = False
                extra["pit_fit_error"] = extra.get("pit_fit_error") or "no_spare_set"
            else:
                compound_choice = fitted_choice
        pending_inlap = execute
        pending_compound = compound_choice
        compact = compact_decision(out, current, extra, total_laps=cal.total_laps)
        compact["closed_loop_execute_inlap_next"] = execute
        compact["policy"] = policy
        compact["driver_compliance"] = spec.driver_compliance
        decisions.append(compact)
    snaps = attach_derived(raw)
    race = pack_race(cal, spec, snaps, extras, mode=f"closed_loop:{policy}")
    race["decisions"] = decisions
    race["executed_pits"] = [s.lap_number for s in snaps if s.pit_this_lap]
    race["final_time_ms"] = int(sum(int(s.lap_time_ms or 0) for s in snaps))
    race["last_action"] = last_action
    race["compounds_used"] = sorted({int(s.compound_at_start) for s in snaps if s.compound_at_start is not None})
    return race


def evaluate_forecasts(race: dict[str, Any], decisions: Sequence[dict[str, Any]]) -> dict[str, Any]:
    snaps = snapshots_only(race)
    by = {s.lap_number: s for s in snaps}

    def mae(pairs: list[tuple[float, float]]) -> Optional[float]:
        if not pairs:
            return None
        return float(sum(abs(a - b) for a, b in pairs) / len(pairs))

    def bias(pairs: list[tuple[float, float]]) -> Optional[float]:
        if not pairs:
            return None
        return float(sum(a - b for a, b in pairs) / len(pairs))

    lap_p, wear_p, fuel_p = [], [], []
    for row, s in zip(decisions, snaps):
        nxt = by.get(s.lap_number + 1)
        if nxt is None or not is_green_lap(s) or not is_green_lap(nxt):
            continue
        if row.get("pred_next_lap_time_ms") is not None and nxt.lap_time_ms:
            lap_p.append((float(row["pred_next_lap_time_ms"]), float(nxt.lap_time_ms)))
        if row.get("pred_next_wear_delta") is not None and nxt.wear_delta_avg is not None:
            wear_p.append((float(row["pred_next_wear_delta"]), float(nxt.wear_delta_avg)))
        if row.get("pred_next_fuel_kg") is not None and nxt.fuel_consumed_kg is not None:
            fuel_p.append((float(row["pred_next_fuel_kg"]), float(nxt.fuel_consumed_kg)))
    return {
        "next_lap_mae_ms": mae(lap_p),
        "next_lap_bias_ms": bias(lap_p),
        "n_lap": len(lap_p),
        "wear_mae": mae(wear_p),
        "wear_bias": bias(wear_p),
        "n_wear": len(wear_p),
        "fuel_mae_kg": mae(fuel_p),
        "fuel_bias_kg": bias(fuel_p),
        "n_fuel": len(fuel_p),
    }


def summarise_decisions(decisions: Sequence[dict[str, Any]]) -> dict[str, Any]:
    acts = Counter(str(r.get("action")) for r in decisions)
    box_src = Counter(str(r.get("box_source")) for r in decisions)
    confs = [float(r["confidence"]) for r in decisions if r.get("confidence") is not None]
    flicker = 0
    prev = None
    for r in decisions:
        a = r.get("action")
        if prev == "BOX" and a != "BOX":
            flicker += 1
        prev = a
    rec_pits = [
        int(r["pit_entry_lap"]) if r.get("pit_entry_lap") is not None else int(r["lap_number"]) + 1
        for r in decisions
        if r.get("action") == "BOX"
    ]
    degraded = 0
    for r in decisions:
        dm = r.get("degraded_mode")
        if isinstance(dm, dict) and dm.get("active"):
            degraded += 1
    radio_n = sum(1 for r in decisions if r.get("radio_line") and r.get("radio_speak") is not False)
    codes = Counter(str(r.get("radio_code")) for r in decisions if r.get("radio_code"))
    sc_codes = Counter(str(r.get("sc_radio_code")) for r in decisions if r.get("sc_radio_code"))
    illegal: list[str] = []
    for r in decisions:
        if r.get("wear_end") is not None and float(r["wear_end"]) > 100:
            illegal.append("wear>100")
        if r.get("fuel_end_kg") is not None and float(r["fuel_end_kg"]) < 0:
            illegal.append("fuel<0")
        if r.get("lap_time_ms") is not None and int(r["lap_time_ms"]) <= 0:
            illegal.append("nonpositive_lap_time")
        if r.get("pit_entry_illegal"):
            illegal.append("pit_entry_after_finish")
        if r.get("pit_fit_error"):
            illegal.append(str(r["pit_fit_error"]))
    remaining = [float(r["predicted_remaining_ms"]) for r in decisions if r.get("predicted_remaining_ms") is not None]
    return {
        "n_laps": len(decisions),
        "actions": dict(acts),
        "box_sources": dict(box_src),
        "box_recommend_entry_laps": rec_pits,
        "mean_quality": float(sum(confs) / len(confs)) if confs else None,
        "n_degraded_mode": degraded,
        "box_to_nonbox_transitions": flicker,
        "radio_messages": radio_n,
        "radio_codes": dict(codes),
        "sc_radio_codes": dict(sc_codes),
        "illegality_flags": sorted(set(illegal)),
        "n_sc_box": sum(1 for r in decisions if r.get("sc_action") == "BOX"),
        "n_sc_radio": sum(1 for r in decisions if r.get("sc_radio_speak")),
        "n_fuel_exhausted": sum(1 for r in decisions if r.get("fuel_exhausted")),
        "predicted_remaining_ms_last": remaining[-1] if remaining else None,
        "n_mandatory_flag": sum(1 for r in decisions if r.get("mandatory_stop")),
    }


def _race_physics(race: dict[str, Any]) -> dict[str, Any]:
    snaps = snapshots_only(race)
    extras = race.get("extras") or []
    first_stint = [s for s in snaps if s.stint_id == 1]
    wear20 = next((s.wear_avg_end for s in snaps if s.lap_number == 20), None)
    return {
        "fuel_start_kg": None if not snaps else snaps[0].fuel_at_start_kg,
        "fuel_finish_kg": None if not snaps else snaps[-1].fuel_at_end_kg,
        "n_fuel_exhausted": sum(1 for e in extras if e.get("fuel_exhausted")),
        "fuel_deficit_kg": extras[-1].get("fuel_deficit_kg") if extras else None,
        "first_stint_laps": len(first_stint),
        "first_stint_wear_end": None if not first_stint else first_stint[-1].wear_avg_end,
        "wear_at_lap_20": wear20,
        "n_laps": len(snaps),
        "executed_pits": [s.lap_number for s in snaps if s.pit_this_lap],
        "compounds_used": sorted({int(s.compound_at_start) for s in snaps if s.compound_at_start is not None}),
    }


def _cal_variant(
    cal: HistoricalCalibration,
    *,
    slope_c4: Optional[float] = None,
    fuel_burn_scale: Optional[float] = None,
    base_offset_ms: Optional[float] = None,
) -> HistoricalCalibration:
    slope = dict(cal.slope_ms_by_compound)
    if slope_c4 is not None:
        slope[str(C4)] = float(slope_c4)
    burn = float(cal.fuel_burn_kg)
    if fuel_burn_scale is not None:
        burn *= float(fuel_burn_scale)
    base = dict(cal.base_corrected_ms_by_compound)
    if base_offset_ms:
        base = {k: float(v) + float(base_offset_ms) for k, v in base.items()}
    return replace(cal, slope_ms_by_compound=slope, fuel_burn_kg=burn, base_corrected_ms_by_compound=base)


def _ctx_pit_loss_scale(ctx: EngineerContext, scale: float) -> EngineerContext:
    pit = dict(ctx.pit_loss)
    pit["pit_loss_ms"] = float(pit.get("pit_loss_ms") or 20_855.0) * float(scale)
    pit["sensitivity_scale"] = float(scale)
    return replace(ctx, pit_loss=pit)


SENSITIVITY_CASES: tuple[dict[str, Any], ...] = (
    {"id": "c4_slope_60", "slope_c4": 60.0},
    {"id": "c4_slope_120", "slope_c4": 120.0},
    {"id": "c4_slope_180", "slope_c4": 180.0},
    {"id": "fuel_burn_0p95", "fuel_burn_scale": 0.95},
    {"id": "fuel_burn_1p05", "fuel_burn_scale": 1.05},
    {"id": "fresh_pace_m200", "base_offset_ms": -200.0},
    {"id": "fresh_pace_p200", "base_offset_ms": 200.0},
    {"id": "pit_loss_0p85", "pit_loss_scale": 0.85},
    {"id": "pit_loss_1p15", "pit_loss_scale": 1.15},
)


def run_sensitivity(
    cal: HistoricalCalibration,
    spec: ScenarioSpec,
    ctx: EngineerContext,
    out_dir: Path,
) -> dict[str, Any]:
    """Deterministic closed-loop Race A variants. Does not write production models."""
    rows: dict[str, Any] = {}
    for case in SENSITIVITY_CASES:
        logger.info("sensitivity %s", case["id"])
        cal_i = _cal_variant(
            cal,
            slope_c4=case.get("slope_c4"),
            fuel_burn_scale=case.get("fuel_burn_scale"),
            base_offset_ms=case.get("base_offset_ms"),
        )
        ctx_i = ctx
        if case.get("pit_loss_scale") is not None:
            ctx_i = _ctx_pit_loss_scale(ctx, float(case["pit_loss_scale"]))
        cl = replay_closed_loop(cal_i, spec, ctx_i, policy="phase5_v2", use_ns1=False)
        dump_jsonl(out_dir / f"decisions_{case['id']}.jsonl", cl["decisions"])
        de = summarise_decisions(cl["decisions"])
        phys = _race_physics(cl)
        rows[str(case["id"])] = {
            "case": {k: v for k, v in case.items() if k != "id"},
            "executed_pits": cl["executed_pits"],
            "final_time_ms": cl["final_time_ms"],
            "compounds_used": cl["compounds_used"],
            "box_recommend_entry_laps": de.get("box_recommend_entry_laps"),
            "physics": phys,
        }
    return rows


def config_hash(cal: HistoricalCalibration) -> str:
    payload = {
        "generator": GENERATOR_VERSION,
        "engine": ENGINE_VERSION,
        "total_laps": cal.total_laps,
        "seeds": {k: scenario_specs()[k].seed for k in SCENARIO_IDS},
        "wear": cal.wear_rate_by_compound,
        "slope": cal.slope_ms_by_compound,
        "base": cal.base_corrected_ms_by_compound,
        "fuel_burn": cal.fuel_burn_kg,
        "residual_sd": cal.residual_sd_ms,
    }
    blob = json.dumps(to_jsonable(payload), sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _git_meta() -> dict[str, Any]:
    import subprocess

    root = find_backend_dir()

    def _run(args: list[str]) -> str:
        try:
            return subprocess.check_output(args, cwd=root, text=True, stderr=subprocess.DEVNULL).strip()
        except Exception:
            return "unknown"

    return {
        "branch": _run(["git", "rev-parse", "--abbrev-ref", "HEAD"]),
        "commit": _run(["git", "rev-parse", "HEAD"]),
    }


def run_all(
    output: Optional[Path] = None,
    *,
    snapshots: Optional[Sequence[LapSnapshot]] = None,
    run_closed_loop: bool = True,
    scenario_ids: Optional[Sequence[str]] = None,
    run_sensitivity_study: bool = True,
) -> dict[str, Any]:
    from telemetry.synthetic_race_evaluation import write_run_artifacts

    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    out_dir = output or output_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    cl_dir = out_dir / "closed_loop"
    if run_closed_loop:
        cl_dir.mkdir(parents=True, exist_ok=True)
    real = list(snapshots) if snapshots is not None else snapshots_from_db()
    if any(is_synthetic_session_uid(s.session_uid) for s in real):
        raise AssertionError("refusing to train on synthetic session_uids")
    cal = calibrate_barcelona(real)
    ctx = build_engineer_context(real)
    specs = scenario_specs()
    wanted = list(scenario_ids or SCENARIO_IDS)
    comparison: dict[str, Any] = {"fixed": {}, "closed_loop": {}}
    git = _git_meta()
    races: dict[str, dict[str, Any]] = {}
    for sid in wanted:
        spec = specs[sid]
        short = SCENARIO_SHORT[sid]
        logger.info("generating %s", sid)
        race = generate_fixed_race(cal, spec)
        races[sid] = race
        dump_jsonl(out_dir / f"scenario_{sid}.jsonl", race["laps"])
        logger.info("fixed replay %s (%s laps)", sid, race["n_laps"])
        decisions = replay_fixed(race, ctx, use_ns1=False)
        logger.info("fixed replay %s done BOX entries=%s", sid, summarise_decisions(decisions).get("box_recommend_entry_laps"))
        dump_jsonl(out_dir / f"decisions_{short}.jsonl", decisions)
        forecast_m = evaluate_forecasts(race, decisions)
        de_m = summarise_decisions(decisions)
        comparison["fixed"][sid] = {
            "forecast": forecast_m,
            "decisions": de_m,
            "scripted_pits": race["pit_laps"],
            "compounds": race["compounds"],
            "sc_laps": race["sc_laps"],
            "n_laps": race["n_laps"],
            "session_uid": race["session_uid"],
            "physics": _race_physics(race),
        }
        if run_closed_loop:
            logger.info("closed-loop phase5_v2 %s", sid)
            cl = replay_closed_loop(cal, spec, ctx, policy="phase5_v2", use_ns1=False)
            dump_jsonl(cl_dir / f"decisions_{short}.jsonl", cl["decisions"])
            dump_jsonl(cl_dir / f"scenario_{sid}.jsonl", cl["laps"])
            comparison["closed_loop"][sid] = {
                "policy": "phase5_v2",
                "executed_pits": cl["executed_pits"],
                "final_time_ms": cl["final_time_ms"],
                "compounds_used": cl["compounds_used"],
                "decisions": summarise_decisions(cl["decisions"]),
                "forecast": evaluate_forecasts(cl, cl["decisions"]),
                "physics": _race_physics(cl),
            }
    if run_closed_loop and "A_normal" in wanted:
        spec_a = specs["A_normal"]
        for policy, ns1 in (("fixed_laps", False), ("wear_heuristic", False), ("ns1", True)):
            logger.info("closed-loop policy %s on A_normal", policy)
            cl = replay_closed_loop(cal, spec_a, ctx, policy=policy, use_ns1=ns1)
            dump_jsonl(cl_dir / f"decisions_A_{policy}.jsonl", cl["decisions"])
            comparison.setdefault("policies_A", {})[policy] = {
                "executed_pits": cl["executed_pits"],
                "final_time_ms": cl["final_time_ms"],
                "compounds_used": cl["compounds_used"],
                "decisions": summarise_decisions(cl["decisions"]),
                "engineer_model": "ns1" if ns1 else "phase5_v2",
                "note": (
                    "ns1 uses frozen model.json + locked ns1 calibration, not pit-window v1"
                    if ns1
                    else None
                ),
            }
        comparison["policies_A"]["phase5_v2"] = comparison["closed_loop"]["A_normal"]
        comparison["circularity"] = (
            "The generator uses the same 30 ms/kg fuel effect and a linear age-slope "
            "as Phase 5. Winning inside this world is not evidence on real F1 26 races. "
            "Generator C4 slope is a synthetic-world prior (cross-race median or clean "
            "Barcelona stint), not a copy of the live Phase 5 blend."
        )
        if run_sensitivity_study:
            sens_dir = out_dir / "sensitivity"
            sens_dir.mkdir(parents=True, exist_ok=True)
            comparison["sensitivity"] = run_sensitivity(cal, spec_a, ctx, sens_dir)
    v1_cal_path = out_dir.parent / "v1" / "historical_calibration.json"
    if v1_cal_path.exists():
        v1_cal = json.loads(v1_cal_path.read_text(encoding="utf-8"))
        comparison["calibration_vs_v1"] = {
            "v1_slope_ms_by_compound": v1_cal.get("slope_ms_by_compound"),
            "v2_slope_ms_by_compound": cal.slope_ms_by_compound,
            "v2_slope_source_by_compound": cal.slope_source_by_compound,
            "v2_slope_p25": cal.slope_p25_by_compound,
            "v2_slope_p75": cal.slope_p75_by_compound,
            "v1_fuel_start_kg": v1_cal.get("start_fuel_kg"),
            "v2_fuel_start_kg": cal.start_fuel_kg,
            "v1_fuel_burn_kg": v1_cal.get("fuel_burn_kg"),
            "v2_fuel_burn_kg": cal.fuel_burn_kg,
            "v1_c4_slope_ms": v1_cal.get("slope_ms_by_compound", {}).get("17"),
            "note": (
                "v1 C4 slope 444 ms/lap was naive OLS on a wing-damaged 8-clean-lap stint; "
                "v2 does not use that stint as circuit ground truth."
            ),
        }
    manifest = {
        "generator_version": GENERATOR_VERSION,
        "engine_version": ENGINE_VERSION,
        "git": git,
        "track": TRACK_NAME,
        "total_laps": cal.total_laps,
        "source_session_uid": cal.source_session_uid_str,
        "train_session_uids": ctx.train_session_uids,
        "synthetic_uids_in_train": [
            u for u in ctx.train_session_uids if is_synthetic_session_uid(u)
        ],
        "pit_window_active": ctx.pit_window_version,
        "pit_loss_active": ctx.pit_loss_version,
        "pit_loss": ctx.pit_loss,
        "config_hash": config_hash(cal),
        "ns1_promoted": False,
        "fp1_promoted": False,
        "adapter_limits": list(ADAPTER_LIMITS),
        "scenario_seeds": {k: specs[k].seed for k in wanted},
        "scenario_uids": {k: str(specs[k].session_uid) for k in wanted},
        "output_dir": str(out_dir),
    }
    dump_json(out_dir / "historical_calibration.json", asdict(cal))
    dump_json(out_dir / "comparison.json", comparison)
    hashes = write_run_artifacts(out_dir, cal, manifest, comparison)
    manifest["output_sha256"] = {k: v for k, v in hashes.items() if k != "run_manifest.json"}
    dump_json(out_dir / "run_manifest.json", manifest)
    return {
        "calibration": cal,
        "context": ctx,
        "comparison": comparison,
        "manifest": manifest,
        "output_dir": out_dir,
        "races": {k: {kk: vv for kk, vv in v.items() if kk != "snapshots"} for k, v in races.items()},
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Synthetic Barcelona race validation (isolated).")
    p.add_argument("--output-dir", type=Path, default=None)
    p.add_argument("--no-closed-loop", action="store_true")
    p.add_argument("--no-sensitivity", action="store_true")
    p.add_argument("--scenarios", nargs="*", default=None)
    args = p.parse_args(argv)
    run_all(
        args.output_dir,
        run_closed_loop=not args.no_closed_loop,
        scenario_ids=args.scenarios,
        run_sensitivity_study=not args.no_sensitivity,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
