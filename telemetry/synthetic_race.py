"""
Isolated synthetic F1 26 race generator (Barcelona / Catalunya).

Builds coherent lap-level races from historical telemetry statistics.
Never writes to Postgres. Synthetic session_uids live in a reserved
namespace that must not enter training, ns1 validation, or Phase 4 eval.

CLI is on ``telemetry.synthetic_race_replay``.
"""
from __future__ import annotations

import hashlib
import json
import math
import statistics
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np

from telemetry.feature_validator import COMPOUND_NAMES
from telemetry.lap_builder import find_backend_dir
from telemetry.ml_models import to_jsonable
from telemetry.pit_context import PitContext, TyreSet
from telemetry.race_state import LapSnapshot, is_green_lap, is_start_affected, snapshots_from_db
from telemetry.strategy_model import (
    FUEL_EFFECT_MS_PER_KG,
    MIN_STINT_LAPS_FOR_SLOPE,
    WEAR_CLIFF_PCT,
    clean_stint_laps,
    corrected_time_ms,
    ols_slope,
    softness,
    stint_slope_rows,
)

GENERATOR_VERSION = "synthetic_race_v2"
ARTIFACT_VERSION = "v2"
WING_DAMAGE_ABS_PCT = 40.0
MIN_BARCELONA_CLEAN_LAPS = 10
FUEL_EMPTY_PENALTY_MS = 8_000.0
TRACK_NAME = "Catalunya"
VEHICLE_IDX = 21

# Reserved synthetic namespace. Real F1 26 session_uids are game hashes.
# These values must never be inserted into production session/lap tables.
SYNTHETIC_SESSION_BASE = -7_110_261_100_000_000_000

C4, C3, C2, C5 = 17, 18, 19, 16

SCENARIO_IDS: tuple[str, ...] = (
    "A_normal",
    "B_aggressive",
    "C_smooth",
    "D_unpredictable",
)

SCENARIO_SEEDS: dict[str, int] = {
    "A_normal": 11026,
    "B_aggressive": 21026,
    "C_smooth": 31026,
    "D_unpredictable": 41026,
}

SCENARIO_UIDS: dict[str, int] = {
    name: SYNTHETIC_SESSION_BASE - (i + 1) for i, name in enumerate(SCENARIO_IDS)
}

SCENARIO_SHORT: dict[str, str] = {
    "A_normal": "A",
    "B_aggressive": "B",
    "C_smooth": "C",
    "D_unpredictable": "D",
}


def is_synthetic_session_uid(uid: Any) -> bool:
    try:
        n = int(uid)
    except (TypeError, ValueError):
        return False
    return SYNTHETIC_SESSION_BASE - 100 <= n <= SYNTHETIC_SESSION_BASE


def compound_name(code: Optional[int]) -> Optional[str]:
    if code is None:
        return None
    return COMPOUND_NAMES.get(int(code), f"code_{int(code)}")


@dataclass
class StyleParams:
    """Scenario interventions. wear_scale is ASSUMED, not fitted on Barcelona."""

    label: str
    pace_offset_ms: float
    wear_scale: float
    noise_scale: float
    throttle_shift: float
    heavy_brake_shift: float
    coasting_shift: float
    steering_scale: float
    error_prob: float
    traffic_gap_scale: float


STYLES: dict[str, StyleParams] = {
    "A_normal": StyleParams("normal", 0.0, 1.00, 1.00, 0.0, 0.0, 0.0, 1.00, 0.015, 1.00),
    "B_aggressive": StyleParams("aggressive", -280.0, 1.28, 1.65, 0.12, 0.10, -0.04, 1.35, 0.045, 0.85),
    "C_smooth": StyleParams("smooth", 140.0, 0.78, 0.52, -0.08, -0.09, 0.05, 0.68, 0.004, 1.10),
    "D_unpredictable": StyleParams("unpredictable", 40.0, 1.08, 1.40, 0.04, 0.03, 0.0, 1.15, 0.035, 1.35),
}


@dataclass
class ScenarioSpec:
    scenario_id: str
    title: str
    seed: int
    session_uid: int
    style: StyleParams
    scripted_inlaps: tuple[int, ...]
    compounds_after_stop: tuple[int, ...]
    sc_laps: tuple[int, ...]
    start_compound: int = C4
    start_position: int = 7
    fuel_start_scale: float = 1.0
    notes: tuple[str, ...] = ()
    slope_overrides: dict[str, float] = field(default_factory=dict)
    fuel_burn_scale: float = 1.0
    driver_compliance: float = 1.0


def scenario_specs() -> dict[str, ScenarioSpec]:
    return {
        "A_normal": ScenarioSpec(
            "A_normal",
            "Normal driving",
            SCENARIO_SEEDS["A_normal"],
            SCENARIO_UIDS["A_normal"],
            STYLES["A_normal"],
            scripted_inlaps=(28,),
            compounds_after_stop=(C3,),
            sc_laps=(),
            notes=(
                "One-stop C4→C3. Stop lap is a scenario script for fixed replay, "
                "not copied from the historical Catalunya in-laps (10 wing / 43 SC).",
            ),
        ),
        "B_aggressive": ScenarioSpec(
            "B_aggressive",
            "Aggressive driving",
            SCENARIO_SEEDS["B_aggressive"],
            SCENARIO_UIDS["B_aggressive"],
            STYLES["B_aggressive"],
            scripted_inlaps=(18, 41),
            compounds_after_stop=(C2, C3),
            sc_laps=(),
            notes=(
                "Faster offset and higher wear_scale are scenario assumptions, "
                "not a fitted throttle→wear model (n=1 Barcelona race cannot identify that).",
            ),
        ),
        "C_smooth": ScenarioSpec(
            "C_smooth",
            "Smooth / tyre-preserving",
            SCENARIO_SEEDS["C_smooth"],
            SCENARIO_UIDS["C_smooth"],
            STYLES["C_smooth"],
            scripted_inlaps=(36,),
            compounds_after_stop=(C3,),
            sc_laps=(),
            notes=("Later one-stop to give the engineer a stay-out opportunity under lower assumed wear.",),
        ),
        "D_unpredictable": ScenarioSpec(
            "D_unpredictable",
            "Unpredictable race",
            SCENARIO_SEEDS["D_unpredictable"],
            SCENARIO_UIDS["D_unpredictable"],
            STYLES["D_unpredictable"],
            scripted_inlaps=(24,),
            compounds_after_stop=(C3,),
            sc_laps=(18, 19, 20),
            fuel_start_scale=0.92,
            notes=(
                "SC on laps 18–20 uses had_safety_car so Phase 4 is NOT_AVAILABLE; "
                "SC strategy is invoked from the last green lap (production path).",
            ),
        ),
    }


@dataclass
class HistoricalCalibration:
    source_session_uid: int
    source_session_uid_str: str
    track: str
    total_laps: int
    n_laps: int
    n_green: int
    n_inlap: int
    n_sc_flag: int
    start_fuel_kg: float
    start_compound: int
    track_temperature: float
    air_temperature: float
    fuel_burn_kg: float
    wear_rate_by_compound: dict[str, float]
    slope_ms_by_compound: dict[str, float]
    base_corrected_ms_by_compound: dict[str, float]
    residual_sd_ms: float
    residual_mad_ms: float
    throttle_mean: float
    heavy_brake_mean: float
    coasting_mean: float
    steering_rms_mean: float
    fallbacks: list[str]
    learned: list[str]
    assumed: list[str]
    limitations: list[str]
    slope_source_by_compound: dict[str, str] = field(default_factory=dict)
    slope_p25_by_compound: dict[str, float] = field(default_factory=dict)
    slope_p75_by_compound: dict[str, float] = field(default_factory=dict)
    finish_fuel_kg: Optional[float] = None
    fuel_empty_penalty_ms: float = FUEL_EMPTY_PENALTY_MS
    v1_c4_slope_ms: float = 444.46


def output_dir(root: Optional[Path] = None, version: str = ARTIFACT_VERSION) -> Path:
    base = root or find_backend_dir()
    return base / "models" / "phase6" / "synthetic_race_barcelona" / version


def toy_calibration(*, total_laps: int = 12) -> HistoricalCalibration:
    """Deterministic stand-in for unit tests. Not Barcelona empirical data."""
    wear = {str(C5): 1.4, str(C4): 1.2, str(C3): 1.0, str(C2): 0.85}
    slope = {str(C5): 70.0, str(C4): 55.0, str(C3): 42.0, str(C2): 30.0}
    base = {str(C5): 81_000.0, str(C4): 81_400.0, str(C3): 82_000.0, str(C2): 82_600.0}
    return HistoricalCalibration(
        source_session_uid=0,
        source_session_uid_str="toy",
        track=TRACK_NAME,
        total_laps=total_laps,
        n_laps=0,
        n_green=0,
        n_inlap=0,
        n_sc_flag=0,
        start_fuel_kg=110.0,
        start_compound=C4,
        track_temperature=32.0,
        air_temperature=24.0,
        fuel_burn_kg=1.45,
        wear_rate_by_compound=wear,
        slope_ms_by_compound=slope,
        base_corrected_ms_by_compound=base,
        residual_sd_ms=400.0,
        residual_mad_ms=250.0,
        throttle_mean=0.42,
        heavy_brake_mean=0.18,
        coasting_mean=0.12,
        steering_rms_mean=0.35,
        fallbacks=["toy_calibration: not empirical"],
        learned=[],
        assumed=["entire toy_calibration is a test fixture"],
        limitations=["Do not use toy_calibration for the Barcelona validation report"],
    )


def _median(xs: Sequence[float], default: float) -> float:
    vals = [float(x) for x in xs if x is not None and not (isinstance(x, float) and math.isnan(x))]
    if not vals:
        return default
    return float(statistics.median(vals))


def _mean(xs: Sequence[float], default: float) -> float:
    vals = [float(x) for x in xs if x is not None and not (isinstance(x, float) and math.isnan(x))]
    if not vals:
        return default
    return float(sum(vals) / len(vals))


def _driver_input_means(session_uid: int) -> dict[str, float]:
    """Read-only lap_feature aggregates. Missing table → fallbacks."""
    from telemetry.lap_builder import connect

    sql = """
    SELECT lf.pct_full_throttle, lf.pct_heavy_brake, lf.pct_coasting, lf.steering_smoothness_rms
    FROM lap l JOIN lap_feature lf ON lf.lap_id = l.lap_id
    WHERE l.session_uid = %s AND l.vehicle_idx = %s
      AND lf.pit_this_lap IS NOT TRUE AND l.is_inlap IS NOT TRUE AND l.is_outlap IS NOT TRUE
    """
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, (int(session_uid), VEHICLE_IDX))
            rows = cur.fetchall()
    finally:
        conn.close()
    if not rows:
        return {"throttle": 0.42, "heavy_brake": 0.18, "coasting": 0.12, "steering": 0.35}
    cols = list(zip(*rows))
    return {
        "throttle": _mean(cols[0], 0.42),
        "heavy_brake": _mean(cols[1], 0.18),
        "coasting": _mean(cols[2], 0.12),
        "steering": _mean(cols[3], 0.35),
    }


def _session_total_laps(session_uid: int) -> Optional[int]:
    from telemetry.lap_builder import connect

    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT total_laps_configured FROM session WHERE session_uid = %s",
                (int(session_uid),),
            )
            row = cur.fetchone()
    finally:
        conn.close()
    if not row or row[0] is None:
        return None
    return int(row[0])


def _percentile(xs: Sequence[float], q: float) -> Optional[float]:
    vals = sorted(float(x) for x in xs)
    if not vals:
        return None
    i = min(len(vals) - 1, max(0, int(round(q * (len(vals) - 1)))))
    return vals[i]


def _stint_has_wing_event(laps: Sequence[LapSnapshot]) -> bool:
    return any(
        s.total_damage_delta is not None and abs(float(s.total_damage_delta)) >= WING_DAMAGE_ABS_PCT
        for s in laps
    )


def _compound_slope_choice(
    code: int,
    barcelona: Sequence[LapSnapshot],
    all_snaps: Sequence[LapSnapshot],
) -> tuple[float, str, Optional[float], Optional[float], list[str]]:
    """Hierarchy: clean undamaged Barcelona stint → cross-race median → assumed 45."""
    notes: list[str] = []
    key = str(code)
    last_by_stint: dict[int, LapSnapshot] = {}
    members: dict[int, list[LapSnapshot]] = {}
    for s in barcelona:
        if s.stint_id is None or s.compound_at_start != code:
            continue
        last_by_stint[s.stint_id] = s
        members.setdefault(s.stint_id, []).append(s)
    barca_slopes: list[float] = []
    for sid, last in last_by_stint.items():
        clean = clean_stint_laps(barcelona, last)
        damaged = _stint_has_wing_event(members.get(sid) or [])
        naive = None
        if len(clean) >= 2:
            naive = ols_slope(
                [float(s.tyre_age_at_start) for s in clean],  # type: ignore[misc]
                [corrected_time_ms(s) for s in clean],  # type: ignore[misc]
            )
        notes.append(
            f"Barcelona compound {key} stint {sid}: clean={len(clean)} damaged={damaged} "
            f"naive_ols={None if naive is None else round(float(naive), 1)}"
        )
        if damaged:
            continue
        if len(clean) < max(MIN_STINT_LAPS_FOR_SLOPE, MIN_BARCELONA_CLEAN_LAPS):
            continue
        if naive is None:
            continue
        barca_slopes.append(float(max(0.0, naive)))
    cross = [
        r.slope_ms_per_lap
        for r in stint_slope_rows(all_snaps)
        if softness(code) is not None and abs(r.softness - float(softness(code) or 0)) < 1e-9
    ]
    p25 = _percentile(cross, 0.25)
    p75 = _percentile(cross, 0.75)
    if barca_slopes:
        slope = float(statistics.median(barca_slopes))
        return slope, "barcelona_clean_undamaged", p25, p75, notes
    if cross:
        slope = float(max(0.0, statistics.median(cross)))
        notes.append(
            f"compound {key}: no uncontaminated Barcelona stint with "
            f">={MIN_BARCELONA_CLEAN_LAPS} clean laps; using cross-race median "
            f"{slope:.1f} ms/lap (n={len(cross)}, p25={p25:.1f}, p75={p75:.1f})"
        )
        return slope, "cross_race_median", p25, p75, notes
    notes.append(f"compound {key}: no cross-race stints; assumed 45 ms/lap")
    return 45.0, "assumed_45", None, None, notes


def calibrate_barcelona(snapshots: Optional[Sequence[LapSnapshot]] = None) -> HistoricalCalibration:
    """Read-only calibration. Generator slopes are NOT a copy of Phase 5 live blending."""
    snaps = list(snapshots) if snapshots is not None else snapshots_from_db()
    cat = [s for s in snaps if s.track == TRACK_NAME]
    if not cat:
        raise RuntimeError("no Catalunya snapshots in the loaded corpus")
    uid = cat[0].session_uid
    cat = [s for s in cat if s.session_uid == uid and s.vehicle_idx == VEHICLE_IDX]
    cat = sorted(cat, key=lambda s: s.lap_number)
    configured = _session_total_laps(uid)
    recorded_max = max(s.lap_number for s in cat)
    if configured is None:
        raise RuntimeError("Catalunya session has no total_laps_configured; refusing to invent a lap count")
    total_laps = int(configured)
    green = [s for s in cat if is_green_lap(s) and s.lap_time_ms]
    fallbacks: list[str] = []
    learned: list[str] = []
    wear_by: dict[str, float] = {}
    slope_by: dict[str, float] = {}
    source_by: dict[str, str] = {}
    p25_by: dict[str, float] = {}
    p75_by: dict[str, float] = {}
    base_by: dict[str, float] = {}
    residuals: list[float] = []
    for code in (C5, C4, C3, C2):
        st = [s for s in green if s.compound_at_start == code and s.tyre_age_at_start is not None]
        wear_obs = [
            float(s.wear_delta_avg)
            for s in st
            if s.wear_delta_avg is not None and s.wear_delta_avg > -1 and not is_start_affected(s, cat)
        ]
        wear_by[str(code)] = _median(wear_obs, 1.15)
        slope, source, p25, p75, notes = _compound_slope_choice(code, cat, snaps)
        slope_by[str(code)] = slope
        source_by[str(code)] = source
        if p25 is not None:
            p25_by[str(code)] = p25
        if p75 is not None:
            p75_by[str(code)] = p75
        fallbacks.extend(notes)
        clean_for_base = [s for s in st if not is_start_affected(s, cat)]
        ys = [corrected_time_ms(s) for s in clean_for_base]
        ys_ok = [y for y in ys if y is not None]
        if ys_ok:
            intercepts = [
                y - slope * float(s.tyre_age_at_start or 0)
                for s, y in zip(clean_for_base, ys)
                if y is not None
            ]
            base_by[str(code)] = _median(intercepts, _median(ys_ok, 82_000.0))
            for s, y in zip(clean_for_base, ys):
                if y is None:
                    continue
                pred = base_by[str(code)] + slope * float(s.tyre_age_at_start or 0)
                residuals.append(float(y) - pred)
        else:
            base_by[str(code)] = 82_000.0
            fallbacks.append(f"base pace for compound {code} used 82s (no fuel-corrected green laps)")

    first = cat[0]
    last = cat[-1]
    start_fuel = first.fuel_at_start_kg or 110.0
    finish_fuel = last.fuel_at_end_kg
    fuel_burns = [
        float(s.fuel_consumed_kg)
        for s in green
        if s.fuel_consumed_kg
        and s.fuel_consumed_kg > 0
        and not is_start_affected(s, cat)
        and s.lap_number != 1
        and not s.standing_start
    ]
    di = _driver_input_means(uid)
    res_sd = float(np.std(residuals)) if len(residuals) >= 8 else 650.0
    res_mad = float(np.median(np.abs(np.asarray(residuals) - np.median(residuals)))) if residuals else 400.0
    temps = [float(s.track_temperature) for s in cat if s.track_temperature is not None]
    airs = [float(s.air_temperature) for s in cat if s.air_temperature is not None]
    start_comp = int(first.compound_at_start or C4)
    learned = [
        f"start fuel {start_fuel:.1f} kg from Barcelona lap 1 (standing_start={first.standing_start}); "
        f"this race finished with {finish_fuel} kg remaining",
        "median green fuel_consumed_kg excluding start-affected laps",
        "median per-lap wear_delta by compound on green non-start laps",
        "driver-input means from lap_feature on non-pit laps",
        "total_laps_configured=66 from session metadata (full GP)",
        "C4 generator slope is NOT the v1 444 ms/lap naive OLS on the damaged short stint",
    ]
    assumed = [
        "FUEL_EFFECT_MS_PER_KG=30 is a production Phase 5 assumption used only to fuel-correct "
        "historical lap times for slope estimation; generator pace still adds the same term "
        "(circular with Phase 5 on fuel, not on the C4 slope)",
        "style wear_scale and pace_offset for B/C/D (not identified from throttle vs wear)",
        "SC lap-time ×1.38 and wear ×0.45",
        "in-lap + pit-loss and out-lap +1800 ms",
        f"empty-tank pace penalty {FUEL_EMPTY_PENALTY_MS:.0f} ms/lap (not fitted)",
    ]
    return HistoricalCalibration(
        source_session_uid=int(uid),
        source_session_uid_str=str(uid),
        track=TRACK_NAME,
        total_laps=total_laps,
        n_laps=len(cat),
        n_green=len(green),
        n_inlap=sum(1 for s in cat if s.is_inlap or s.pit_this_lap),
        n_sc_flag=sum(1 for s in cat if s.had_safety_car),
        start_fuel_kg=float(start_fuel),
        start_compound=start_comp,
        track_temperature=_mean(temps, 32.0),
        air_temperature=_mean(airs, 24.0),
        fuel_burn_kg=_median(fuel_burns, 1.45),
        wear_rate_by_compound=wear_by,
        slope_ms_by_compound=slope_by,
        base_corrected_ms_by_compound=base_by,
        residual_sd_ms=res_sd,
        residual_mad_ms=res_mad,
        throttle_mean=di["throttle"],
        heavy_brake_mean=di["heavy_brake"],
        coasting_mean=di["coasting"],
        steering_rms_mean=di["steering"],
        fallbacks=fallbacks,
        learned=learned,
        assumed=assumed,
        limitations=[
            "Single Barcelona race; C4 stint (laps 1–10) has standing start + wing damage and only "
            "8 clean laps, so it is not used as circuit ground truth",
            f"Recorded {recorded_max} laps vs configured {total_laps}",
            "Historical pits (wing lap 10, SC lap 43) are not cloned",
            "Generator slopes are a synthetic world, distinct from Phase 5's live prior+stint blend",
        ],
        slope_source_by_compound=source_by,
        slope_p25_by_compound=p25_by,
        slope_p75_by_compound=p75_by,
        finish_fuel_kg=None if finish_fuel is None else float(finish_fuel),
    )


def default_tyre_sets(fitted: int, wear_pct: float) -> list[TyreSet]:
    """Legal dry allocation for the synthetic race. Not copied from a live packet."""
    sets = [
        TyreSet(0, C5, C5, 0.0, True, False, 25, 22, 0),
        TyreSet(1, fitted, fitted, float(wear_pct), True, True, 28, 25, 0),
        TyreSet(2, C3, C3, 0.0, True, False, 32, 28, 200),
        TyreSet(3, C2, C2, 0.0, True, False, 36, 32, 450),
        TyreSet(4, C4, C4, 0.0, True, False, 28, 25, 0),
    ]
    return sets


def pit_context_for(sets: list[TyreSet], total_laps: int) -> PitContext:
    return PitContext(
        tyre_sets=list(sets),
        tyre_sets_time=0.0,
        pit_window_ideal_lap=None,
        pit_window_latest_lap=max(3, total_laps - 3),
        rejoin_position=None,
        pit_speed_limit_kph=80,
    )


def _clip(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


@dataclass
class WorldState:
    lap_number: int
    fuel_kg: float
    wear_pct: float
    tyre_age: int
    compound: int
    stint_id: int
    lap_in_stint: int
    position: int
    fitted_wear: float
    pending_box: bool = False
    pending_compound: Optional[int] = None
    last_inlap: Optional[int] = None
    used_compounds: list[int] = field(default_factory=list)
    tyre_sets: list[TyreSet] = field(default_factory=list)
    fuel_exhausted: bool = False
    fuel_deficit_kg: float = 0.0


def tyre_set_record(s: TyreSet) -> dict[str, Any]:
    return {
        "set_idx": s.set_idx,
        "compound": s.compound,
        "visual_compound": s.visual_compound,
        "wear_pct": s.wear_pct,
        "available": s.available,
        "fitted": s.fitted,
        "life_span_laps": s.life_span_laps,
        "usable_life_laps": s.usable_life_laps,
        "lap_delta_ms": s.lap_delta_ms,
    }


def tyre_sets_from_records(rows: Sequence[dict[str, Any]]) -> list[TyreSet]:
    return [
        TyreSet(
            set_idx=int(r["set_idx"]),
            compound=int(r["compound"]),
            visual_compound=int(r["visual_compound"]),
            wear_pct=float(r["wear_pct"]),
            available=bool(r["available"]),
            fitted=bool(r["fitted"]),
            life_span_laps=r.get("life_span_laps"),
            usable_life_laps=r.get("usable_life_laps"),
            lap_delta_ms=r.get("lap_delta_ms"),
        )
        for r in rows
    ]


def with_fitted_wear(sets: Sequence[TyreSet], wear_pct: float) -> list[TyreSet]:
    out: list[TyreSet] = []
    for s in sets:
        if s.fitted:
            out.append(
                TyreSet(
                    s.set_idx,
                    s.compound,
                    s.visual_compound,
                    float(wear_pct),
                    s.available,
                    True,
                    s.life_span_laps,
                    s.usable_life_laps,
                    s.lap_delta_ms,
                )
            )
        else:
            out.append(s)
    return out


def spare_dry_sets(sets: Sequence[TyreSet]) -> list[TyreSet]:
    dry = {C5, C4, C3, C2}
    return [s for s in sets if s.available and not s.fitted and s.compound in dry]


def pick_pit_compound(
    sets: Sequence[TyreSet],
    current_compound: int,
    requested: Optional[int],
) -> Optional[int]:
    """Return a compound that still has a spare set, or None if the pit is impossible."""
    spare = spare_dry_sets(sets)
    if requested is not None and any(s.compound == requested for s in spare):
        return int(requested)
    for code in (C3, C2, C4, C5):
        if code != current_compound and any(s.compound == code for s in spare):
            return int(code)
    if any(s.compound == current_compound for s in spare):
        return int(current_compound)
    return None


def apply_pit_fit(sets: Sequence[TyreSet], requested: int) -> tuple[list[TyreSet], int, Optional[str]]:
    """Unfit the current set and fit a spare. Never invents a tyre set that is not in ``sets``."""
    current = next((s for s in sets if s.fitted), None)
    chosen_compound = pick_pit_compound(sets, current.compound if current else requested, requested)
    if chosen_compound is None:
        return list(sets), requested, "no_spare_set"
    candidates = [s for s in spare_dry_sets(sets) if s.compound == chosen_compound]
    if not candidates:
        return list(sets), requested, "no_spare_set"
    pick = min(candidates, key=lambda s: (s.wear_pct, s.set_idx))
    new: list[TyreSet] = []
    for s in sets:
        if current is not None and s.set_idx == current.set_idx:
            new.append(
                TyreSet(
                    s.set_idx,
                    s.compound,
                    s.visual_compound,
                    s.wear_pct,
                    False,
                    False,
                    s.life_span_laps,
                    s.usable_life_laps,
                    s.lap_delta_ms,
                )
            )
        elif s.set_idx == pick.set_idx:
            new.append(
                TyreSet(
                    s.set_idx,
                    s.compound,
                    s.visual_compound,
                    2.2,
                    True,
                    True,
                    s.life_span_laps,
                    s.usable_life_laps,
                    s.lap_delta_ms,
                )
            )
        else:
            new.append(s)
    return new, int(pick.compound), None


def initial_world(cal: HistoricalCalibration, spec: ScenarioSpec) -> WorldState:
    return WorldState(
        lap_number=1,
        fuel_kg=cal.start_fuel_kg * spec.fuel_start_scale,
        wear_pct=2.4,
        tyre_age=0,
        compound=spec.start_compound,
        stint_id=1,
        lap_in_stint=1,
        position=spec.start_position,
        fitted_wear=2.4,
        used_compounds=[spec.start_compound],
        tyre_sets=default_tyre_sets(spec.start_compound, 2.4),
    )


def _compound_slope(cal: HistoricalCalibration, spec: ScenarioSpec, compound: int) -> float:
    if spec.slope_overrides and str(compound) in spec.slope_overrides:
        return float(spec.slope_overrides[str(compound)])
    return float(cal.slope_ms_by_compound.get(str(compound), 45.0))


def _pace_ms(
    cal: HistoricalCalibration,
    compound: int,
    age: int,
    fuel_kg: float,
    style: StyleParams,
    spec: Optional[ScenarioSpec] = None,
) -> float:
    base = cal.base_corrected_ms_by_compound.get(str(compound), 82_000.0)
    slope = _compound_slope(cal, spec, compound) if spec is not None else cal.slope_ms_by_compound.get(str(compound), 45.0)
    fuel_term = FUEL_EFFECT_MS_PER_KG * max(0.0, float(fuel_kg))
    return base + slope * float(age) + fuel_term + style.pace_offset_ms


def _wear_delta(cal: HistoricalCalibration, compound: int, style: StyleParams, rng: np.random.Generator) -> float:
    rate = cal.wear_rate_by_compound.get(str(compound), 1.15) * style.wear_scale
    return float(_clip(rate + rng.normal(0.0, 0.08), 0.15, 8.0))


def step_lap(
    world: WorldState,
    cal: HistoricalCalibration,
    spec: ScenarioSpec,
    rng_exog: np.random.Generator,
    rng_tyre: np.random.Generator,
    *,
    force_inlap: bool,
    next_compound: Optional[int],
) -> tuple[LapSnapshot, dict[str, Any], WorldState]:
    n = world.lap_number
    is_sc = n in spec.sc_laps
    is_out = world.last_inlap is not None and n == int(world.last_inlap) + 1
    is_in = bool(force_inlap)
    pit_fit_error: Optional[str] = None
    if is_out:
        new_compound = int(world.pending_compound or world.compound)
        new_sets = list(world.tyre_sets)
        if world.tyre_sets:
            new_sets, new_compound, pit_fit_error = apply_pit_fit(world.tyre_sets, new_compound)
        world = replace(
            world,
            compound=new_compound,
            tyre_age=0,
            wear_pct=2.2,
            stint_id=world.stint_id + 1,
            lap_in_stint=1,
            pending_compound=None,
            pending_box=False,
            tyre_sets=new_sets,
        )
        world.used_compounds.append(world.compound)

    fuel_start = max(0.0, float(world.fuel_kg))
    requested = float(cal.fuel_burn_kg) * float(spec.fuel_burn_scale)
    if is_sc:
        requested *= 0.70
    if spec.style.label == "aggressive":
        requested *= 1.04
    elif spec.style.label == "smooth":
        requested *= 0.97
    requested = _clip(requested + float(rng_exog.normal(0.0, 0.03)), 0.6, 2.4)
    ran_out_this_lap = fuel_start > 0.0 and requested > fuel_start
    exhausted_at_start = fuel_start <= 0.0
    consumed = 0.0 if exhausted_at_start else min(requested, fuel_start)
    fuel_end = 0.0 if exhausted_at_start else fuel_start - consumed
    deficit = requested - consumed
    fuel_exhausted = bool(world.fuel_exhausted or exhausted_at_start or fuel_end <= 0.0 and requested > 0.0)

    wear_start = float(world.wear_pct)
    if is_in:
        wdelta = 0.4
    elif is_sc:
        wdelta = _wear_delta(cal, world.compound, spec.style, rng_tyre) * 0.45
    else:
        wdelta = _wear_delta(cal, world.compound, spec.style, rng_tyre)
    wear_end = _clip(wear_start + wdelta, 0.5, 99.0)

    fuel_mid = (fuel_start + fuel_end) / 2.0
    base = _pace_ms(cal, world.compound, world.tyre_age, fuel_mid, spec.style, spec)
    if exhausted_at_start:
        base += float(cal.fuel_empty_penalty_ms)
    noise = float(rng_exog.normal(0.0, cal.residual_sd_ms * spec.style.noise_scale * 0.55))
    error = 0.0
    if (not is_sc) and (not is_in) and rng_exog.random() < spec.style.error_prob:
        error = float(rng_exog.uniform(900.0, 2800.0))
    traffic = 0.0
    if spec.style.traffic_gap_scale > 1.05 and 12 <= n <= 16:
        traffic = float(rng_exog.uniform(200.0, 900.0))
    if is_sc:
        lap_ms = int(base * 1.38 + noise * 0.3)
    elif is_in:
        lap_ms = int(base + 18_000 + noise)
    elif is_out:
        lap_ms = int(base + 1_800 + noise)
    else:
        lap_ms = int(base + noise + error + traffic)
    lap_ms = int(_clip(float(lap_ms), 70_000.0, 160_000.0))

    pos = int(_clip(world.position + int(rng_exog.integers(-1, 2)), 1, 20))
    if is_in:
        pos = int(_clip(pos + 2, 1, 20))
    gap_ahead = float(max(80.0, rng_exog.normal(900.0, 400.0) * spec.style.traffic_gap_scale))
    gap_behind = float(max(80.0, rng_exog.normal(1100.0, 450.0)))
    if pos == 1:
        gap_ahead = 0.0
    gap_leader = 0.0 if pos == 1 else gap_ahead + 400.0 * (pos - 2)

    throttle = _clip(cal.throttle_mean + spec.style.throttle_shift + float(rng_exog.normal(0, 0.03)), 0.05, 0.95)
    brake = _clip(cal.heavy_brake_mean + spec.style.heavy_brake_shift + float(rng_exog.normal(0, 0.02)), 0.02, 0.7)
    coast = _clip(cal.coasting_mean + spec.style.coasting_shift + float(rng_exog.normal(0, 0.02)), 0.01, 0.5)
    steer = _clip(cal.steering_rms_mean * spec.style.steering_scale * (1.0 + float(rng_exog.normal(0, 0.05))), 0.05, 2.5)

    snap = LapSnapshot(
        session_uid=spec.session_uid,
        vehicle_idx=VEHICLE_IDX,
        lap_number=n,
        track=TRACK_NAME,
        lap_time_ms=lap_ms,
        is_outlap=is_out,
        is_inlap=is_in,
        compound_at_start=world.compound,
        tyre_age_at_start=world.tyre_age,
        fuel_at_start_kg=fuel_start,
        fuel_at_end_kg=fuel_end,
        fuel_consumed_kg=consumed,
        stint_id=world.stint_id,
        lap_in_stint=world.lap_in_stint,
        wear_avg_start=wear_start,
        wear_avg_end=wear_end,
        wear_delta_avg=wear_end - wear_start,
        pit_this_lap=is_in,
        had_safety_car=is_sc,
        start_position=world.position,
        end_position=pos,
        positions_gained=world.position - pos,
        weather=0,
        track_temperature=int(round(cal.track_temperature)),
        air_temperature=int(round(cal.air_temperature)),
        total_damage_delta=0.0,
        any_tyre_damage_increase=False,
        max_g_force_lat=2.8 + spec.style.steering_scale * 0.4,
        min_g_force_long=-2.4 - spec.style.heavy_brake_shift * 2.0,
    )
    extras = {
        "pct_full_throttle": throttle,
        "pct_heavy_brake": brake,
        "pct_coasting": coast,
        "steering_smoothness_rms": steer,
        "gap_ahead_ms": gap_ahead,
        "gap_behind_ms": gap_behind,
        "gap_leader_ms": gap_leader,
        "sector1_ms": int(lap_ms * 0.33),
        "sector2_ms": int(lap_ms * 0.35),
        "sector3_ms": int(lap_ms) - int(lap_ms * 0.33) - int(lap_ms * 0.35),
        "is_sc": is_sc,
        "error_ms": error,
        "compound_name": compound_name(world.compound),
        "fuel_requested_kg": requested,
        "fuel_deficit_kg": deficit,
        "fuel_exhausted": fuel_exhausted,
        "fuel_ran_out_this_lap": ran_out_this_lap,
        "tyre_sets": [tyre_set_record(s) for s in (with_fitted_wear(world.tyre_sets, wear_end) if world.tyre_sets else [])],
        "pit_fit_error": pit_fit_error,
    }
    nxt_sets = with_fitted_wear(world.tyre_sets, wear_end) if world.tyre_sets else list(world.tyre_sets)
    nxt = replace(
        world,
        lap_number=n + 1,
        fuel_kg=fuel_end,
        wear_pct=wear_end,
        tyre_age=0 if is_in else world.tyre_age + 1,
        lap_in_stint=1 if is_in else world.lap_in_stint + 1,
        position=pos,
        last_inlap=n if is_in else world.last_inlap,
        pending_compound=next_compound if is_in else world.pending_compound,
        pending_box=False if is_in else world.pending_box,
        fitted_wear=2.2 if is_in else wear_end,
        tyre_sets=nxt_sets,
        fuel_exhausted=fuel_exhausted,
        fuel_deficit_kg=world.fuel_deficit_kg + deficit,
    )
    return snap, extras, nxt


def attach_derived(snaps: Sequence[LapSnapshot]) -> list[LapSnapshot]:
    """Fill rolling pace fields from generated history only (no future laps)."""
    out: list[LapSnapshot] = []
    stint_times: dict[int, list[float]] = {}
    for i, s in enumerate(snaps):
        prev = out[-1] if out else None
        delta = None
        if prev and prev.lap_time_ms and s.lap_time_ms:
            delta = int(s.lap_time_ms - prev.lap_time_ms)
        window = [x.lap_time_ms for x in out[-4:] + [s] if x.lap_time_ms]
        r3 = float(sum(window[-3:]) / len(window[-3:])) if len(window) >= 3 else None
        r5 = float(sum(window[-5:]) / len(window[-5:])) if len(window) >= 5 else None
        r3med = float(statistics.median(window[-3:])) if len(window) >= 3 else None
        sid = int(s.stint_id or 0)
        prior = list(stint_times.get(sid) or [])
        baseline = float(sum(prior) / len(prior)) if prior else None
        pace_delta = None if baseline is None or s.lap_time_ms is None else float(s.lap_time_ms) - baseline
        filled = replace(
            s,
            delta_previous_lap_ms=delta,
            rolling_mean_3_lap_ms=r3,
            rolling_median_3_lap_ms=r3med,
            rolling_mean_5_lap_ms=r5,
            pace_delta_from_stint_baseline_ms=pace_delta,
        )
        out.append(filled)
        if filled.lap_time_ms and is_green_lap(filled):
            stint_times.setdefault(sid, []).append(float(filled.lap_time_ms))
    return out


def generate_fixed_race(cal: HistoricalCalibration, spec: ScenarioSpec) -> dict[str, Any]:
    """Complete synthetic race for Mode 1. Scripted pits; exogenous RNG only."""
    rng_exog = np.random.default_rng(spec.seed)
    rng_tyre = np.random.default_rng(spec.seed + 91)
    world = initial_world(cal, spec)
    raw: list[LapSnapshot] = []
    extras: list[dict[str, Any]] = []
    stop_idx = 0
    for n in range(1, cal.total_laps + 1):
        world.lap_number = n
        force = n in spec.scripted_inlaps
        nxt_c = None
        if force:
            nxt_c = spec.compounds_after_stop[min(stop_idx, len(spec.compounds_after_stop) - 1)]
            stop_idx += 1
        snap, extra, world = step_lap(world, cal, spec, rng_exog, rng_tyre, force_inlap=force, next_compound=nxt_c)
        raw.append(snap)
        extras.append(extra)
    snaps = attach_derived(raw)
    return pack_race(cal, spec, snaps, extras, mode="fixed_telemetry")


def pack_race(
    cal: HistoricalCalibration,
    spec: ScenarioSpec,
    snaps: Sequence[LapSnapshot],
    extras: Sequence[dict[str, Any]],
    *,
    mode: str,
) -> dict[str, Any]:
    pits = [s.lap_number for s in snaps if s.pit_this_lap]
    compounds = []
    seen = set()
    for s in snaps:
        key = (s.stint_id, s.compound_at_start)
        if key not in seen:
            seen.add(key)
            compounds.append({"stint_id": s.stint_id, "compound": s.compound_at_start, "name": compound_name(s.compound_at_start)})
    return {
        "generator_version": GENERATOR_VERSION,
        "mode": mode,
        "scenario_id": spec.scenario_id,
        "title": spec.title,
        "seed": spec.seed,
        "session_uid": str(spec.session_uid),
        "session_uid_int": spec.session_uid,
        "synthetic": True,
        "track": TRACK_NAME,
        "total_laps": cal.total_laps,
        "n_laps": len(snaps),
        "vehicle_idx": VEHICLE_IDX,
        "scripted_inlaps": list(spec.scripted_inlaps),
        "sc_laps": list(spec.sc_laps),
        "style": asdict(spec.style),
        "notes": list(spec.notes),
        "pit_laps": pits,
        "compounds": compounds,
        "n_fuel_exhausted": sum(1 for e in extras if e.get("fuel_exhausted")),
        "fuel_finish_kg": None if not snaps else snaps[-1].fuel_at_end_kg,
        "fuel_start_kg": None if not snaps else snaps[0].fuel_at_start_kg,
        "laps": [snapshot_record(s, e) for s, e in zip(snaps, extras)],
        "snapshots": list(snaps),
        "extras": list(extras),
    }


def snapshot_record(s: LapSnapshot, extra: dict[str, Any]) -> dict[str, Any]:
    row = asdict(s)
    row["session_uid"] = str(s.session_uid)
    row.update(extra)
    return to_jsonable(row)


def snapshots_only(race: dict[str, Any]) -> list[LapSnapshot]:
    snaps = race.get("snapshots")
    if snaps and isinstance(snaps[0], LapSnapshot):
        return list(snaps)
    raise AssertionError("race payload missing in-memory LapSnapshot objects")


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def dump_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(to_jsonable(payload), indent=2), encoding="utf-8")


def dump_jsonl(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(to_jsonable(row), ensure_ascii=True) + "\n")

