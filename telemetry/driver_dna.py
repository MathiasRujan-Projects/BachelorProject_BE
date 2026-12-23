"""
Driver DNA v1 — descriptive profile of one human F1 26 driver.

Read-only on telemetry tables. Writes JSON under models/phase7/driver_dna_v1/
and models/phase7/engineer_preferences.json. Does not train models, does not
change Phase 4/5, pit-window, ns1, or live BOX decisions.

Scores are measurements of this driver on the selected races, mapped through
documented anchors. They are not population percentiles and not probabilities.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import threading
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from telemetry.feature_validator import COMPOUND_NAMES
from telemetry.lap_builder import connect, find_backend_dir
from telemetry.parser import TRACK_ID_TO_NAME, session_uid_to_api_str, session_uid_to_pg

def is_synthetic_session_uid(session_uid: Any) -> bool:
    """Defer the synthetic-race import. It pulls scikit-learn, which a live turn does not need."""
    from telemetry.synthetic_race import is_synthetic_session_uid as synthetic_uid

    return bool(synthetic_uid(session_uid))


SCHEMA_VERSION = "driver_dna_v1"
METHODOLOGY_VERSION = "driver_dna_v1"
PREFERENCES_SCHEMA = "engineer_preferences_v1"
PLAYER_VEHICLE_FALLBACK = 21
MIN_RACES = 5
MAX_RACES = 7
MIN_GREEN_LAPS_SESSION = 20
MIN_GREEN_FOR_DIMENSION = 8
MIN_STINT_LAPS_CONSISTENCY = 5
MIN_SESSIONS_FOR_SCORE = 3
DAMAGE_SKIP_PCT = 40.0
# Same a-priori constant as Phase 5. Not refitted here.
FUEL_EFFECT_MS_PER_KG = 30.0
WEAR_RESET_THRESHOLD = -1.0
CLOSE_GAP_MS = 1_200.0
ARCHETYPE_SEPARATION = 8.0
ARCHETYPE_MIN_PRIMARY = 52.0
DEFAULT_DRIVER_NAME = "Player"
_PHASE7_IO_LOCK = threading.Lock()

# Default seven races: circuit variety, green-lap coverage, compound mix,
# Singapore opponent tables. All are real development-corpus races.
DEFAULT_SESSION_UIDS: tuple[int, ...] = (
    -4_715_357_987_510_556_745,  # Melbourne
    -4_673_527_392_356_552_328,  # Monaco
    2_370_231_410_238_204_587,  # Suzuka
    5_640_539_975_200_582_069,  # Silverstone
    6_954_570_820_955_283_546,  # Sakhir (Bahrain)
    1_188_892_817_753_959_727,  # Spa
    -4_194_572_955_582_415_123,  # Singapore
)

DIMENSIONS: tuple[str, ...] = (
    "aggressiveness",
    "smoothness",
    "consistency",
    "tyre_management",
    "racecraft",
    "adaptability",
)

ARCHETYPE_AGGRESSIVE = "Aggressive Driver"
ARCHETYPE_SMOOTH = "Smooth Driver"
ARCHETYPE_RACECRAFT = "Racecraft Driver"
ARCHETYPE_ADAPTIVE = "Adaptive Driver"
ARCHETYPE_MIXED = "Mixed Driver"
ARCHETYPE_INSUFFICIENT = "Insufficient Data"

# Documented 0–100 anchors. Not fitted on the seven races after seeing labels.
SCORE_SCALES: dict[str, str] = {
    "aggressiveness": (
        "100 = every green lap is 100% full-throttle and at least 20% heavy braking. "
        "0 = no full-throttle and no heavy braking. Circuit layout still affects the mix."
    ),
    "smoothness": (
        "100 = steering-rate RMS at 0.15 rad/s (very progressive). "
        "0 = RMS at 0.70 rad/s. Coasting is reported raw and is not treated as smoothness."
    ),
    "consistency": (
        "100 = 0 ms MAD of fuel-and-age-detrended green-lap residuals. "
        "0 = 1200 ms MAD. Pit, SC, out/in and damaged laps are excluded."
    ),
    "tyre_management": (
        "Wear %/lap divided by driving intensity (full-throttle/heavy-brake mix). "
        "100 = 1.0 wear-unit per intensity; 0 = 4.0. Slow laps are not rewarded."
    ),
    "racecraft": (
        "Share of green laps with 0 < gap-ahead ≤ 1.2 s, plus net position change "
        "from first to last green lap. Gap 0 is treated as no car ahead, not a battle. "
        "Position change is not counted as an overtake."
    ),
    "adaptability": (
        "Structured intensity change across dry compounds in the same race, plus "
        "optional SC restart response. Variation without a condition change is not adaptability."
    ),
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _round(value: Optional[float], n: int = 3) -> Optional[float]:
    if value is None or not math.isfinite(float(value)):
        return None
    return round(float(value), n)


def _median(values: Sequence[float]) -> Optional[float]:
    clean = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    if not clean:
        return None
    return float(statistics.median(clean))


def _mad(values: Sequence[float]) -> Optional[float]:
    med = _median(values)
    if med is None:
        return None
    dev = [abs(v - med) for v in values]
    return float(statistics.median(dev))


def _clip01(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


def _atomic_write_text(path: Path, text: str) -> None:
    """Write UTF-8 text via a same-directory temp file, then replace. Prevents torn JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _score_linear(value: Optional[float], lo: float, hi: float, *, invert: bool = False) -> Optional[float]:
    if value is None or not math.isfinite(value):
        return None
    if hi == lo:
        return None
    t = _clip01((float(value) - lo) / (hi - lo))
    if invert:
        t = 1.0 - t
    return 100.0 * t


def output_dir(backend: Optional[Path] = None) -> Path:
    root = backend or find_backend_dir()
    return root / "models" / "phase7" / "driver_dna_v1"


def preferences_path(backend: Optional[Path] = None) -> Path:
    root = backend or find_backend_dir()
    return root / "models" / "phase7" / "engineer_preferences.json"


def uid_str(uid: int) -> str:
    return session_uid_to_api_str(int(uid))


def parse_uid(raw: Any) -> int:
    return session_uid_to_pg(int(str(raw).strip(), 10))


def compound_name(code: Optional[int]) -> Optional[str]:
    if code is None:
        return None
    return COMPOUND_NAMES.get(int(code), f"code_{int(code)}")


def is_green_row(row: dict[str, Any]) -> bool:
    if row.get("lap_time_ms") is None:
        return False
    if row.get("is_outlap") or row.get("is_inlap") or row.get("pit_this_lap"):
        return False
    if row.get("had_safety_car"):
        return False
    dmg = row.get("total_damage_delta")
    if dmg is not None and float(dmg) >= DAMAGE_SKIP_PCT:
        return False
    wear = row.get("tyre_wear_delta_avg")
    if wear is not None and float(wear) < WEAR_RESET_THRESHOLD:
        return False
    return True


def intensity(row: dict[str, Any]) -> Optional[float]:
    thr = row.get("pct_full_throttle")
    brk = row.get("pct_heavy_brake")
    if thr is None or brk is None:
        return None
    return 0.55 * _clip01(float(thr)) + 0.45 * _clip01(float(brk) / 0.20)


def theil_sen_slope(xs: Sequence[float], ys: Sequence[float]) -> Optional[float]:
    slopes: list[float] = []
    n = min(len(xs), len(ys))
    for i in range(n):
        for j in range(i + 1, n):
            dx = xs[j] - xs[i]
            if abs(dx) < 1e-9:
                continue
            slopes.append((ys[j] - ys[i]) / dx)
    if not slopes:
        return None
    return float(statistics.median(slopes))


def _player_vehicle(cur, session_uid: int) -> int:
    cur.execute(
        """
        SELECT vehicle_idx, COUNT(*) AS n
        FROM lap
        WHERE session_uid = %s
        GROUP BY vehicle_idx
        ORDER BY n DESC, vehicle_idx ASC
        LIMIT 1
        """,
        (int(session_uid),),
    )
    row = cur.fetchone()
    if not row:
        return PLAYER_VEHICLE_FALLBACK
    return int(row[0])


def load_session_laps(session_uid: int, *, conn=None) -> list[dict[str, Any]]:
    own = conn is None
    if own:
        conn = connect()
    try:
        with conn.cursor() as cur:
            veh = _player_vehicle(cur, session_uid)
            cur.execute(
                """
                SELECT
                    l.session_uid, l.vehicle_idx, l.lap_number, l.lap_id,
                    COALESCE(t.name, '') AS track_name, s.track_id,
                    s.first_seen_at, s.session_type, s.total_laps_configured, s.game_version,
                    l.lap_time_ms, l.is_outlap, l.is_inlap, l.compound_at_start,
                    l.tyre_age_at_start, l.fuel_at_start_kg,
                    lf.stint_id, lf.lap_in_stint, lf.pit_this_lap, lf.had_safety_car,
                    lf.pct_full_throttle, lf.pct_heavy_brake, lf.pct_coasting,
                    lf.steering_smoothness_rms, lf.tyre_wear_delta_avg,
                    lf.tyre_wear_delta_fl, lf.tyre_wear_delta_fr,
                    lf.tyre_wear_delta_rl, lf.tyre_wear_delta_rr,
                    lf.fuel_consumed_kg, lf.start_position, lf.end_position,
                    lf.positions_gained, lf.avg_delta_to_front_ms, lf.avg_delta_to_leader_ms,
                    lf.total_damage_delta, lf.rolling_mean_3_lap_ms, lf.rolling_median_3_lap_ms,
                    lf.rolling_mean_5_lap_ms, lf.pace_delta_from_stint_baseline_ms
                FROM lap l
                JOIN session s ON s.session_uid = l.session_uid
                LEFT JOIN track t ON t.track_id = s.track_id
                LEFT JOIN lap_feature lf ON lf.lap_id = l.lap_id
                WHERE l.session_uid = %s AND l.vehicle_idx = %s
                ORDER BY l.lap_number
                """,
                (int(session_uid), int(veh)),
            )
            cols = [d.name for d in cur.description]
            out = []
            for raw in cur.fetchall():
                row = dict(zip(cols, raw))
                row["track"] = row.get("track_name") or TRACK_ID_TO_NAME.get(int(row["track_id"] or -1), "Unknown")
                out.append(row)
            return out
    finally:
        if own:
            conn.close()


def session_inventory_row(session_uid: int, laps: Sequence[dict[str, Any]]) -> dict[str, Any]:
    green = [r for r in laps if is_green_row(r)]
    timed = [r for r in laps if r.get("lap_time_ms") is not None]
    pits = [r for r in laps if r.get("pit_this_lap") or r.get("is_inlap")]
    compounds = sorted({int(r["compound_at_start"]) for r in green if r.get("compound_at_start") is not None})
    stints = {r.get("stint_id") for r in green if r.get("stint_id") is not None}
    thr = sum(1 for r in green if r.get("pct_full_throttle") is not None)
    steer = sum(1 for r in green if r.get("steering_smoothness_rms") is not None)
    wear = sum(1 for r in green if r.get("tyre_wear_delta_avg") is not None)
    gap = sum(1 for r in green if r.get("avg_delta_to_front_ms") is not None)
    sc = sum(1 for r in laps if r.get("had_safety_car"))
    head = laps[0] if laps else {}
    synthetic = is_synthetic_session_uid(session_uid)
    session_type = head.get("session_type")
    reasons: list[str] = []
    eligible = True
    if synthetic:
        eligible = False
        reasons.append("synthetic_session")
    if session_type not in (15, 16, 17):
        eligible = False
        reasons.append("not_a_race")
    if len(green) < MIN_GREEN_LAPS_SESSION:
        eligible = False
        reasons.append("too_few_green_laps")
    if thr < MIN_GREEN_LAPS_SESSION or steer < MIN_GREEN_LAPS_SESSION:
        eligible = False
        reasons.append("missing_driver_inputs")
    if wear < max(8, len(green) // 4):
        eligible = False
        reasons.append("sparse_tyre_wear")
    quality = "pass" if eligible and len(green) >= 40 else ("warn" if eligible else "fail")
    return {
        "session_uid": uid_str(session_uid),
        "track": head.get("track") or "Unknown",
        "track_id": int(head["track_id"]) if head.get("track_id") is not None else None,
        "first_seen_at": head["first_seen_at"].isoformat() if head.get("first_seen_at") else None,
        "session_type": int(session_type) if session_type is not None else None,
        "total_laps_configured": int(head["total_laps_configured"]) if head.get("total_laps_configured") else None,
        "n_laps": len(laps),
        "n_timed_laps": len(timed),
        "n_green_laps": len(green),
        "n_pit_laps": len(pits),
        "n_stints": len(stints),
        "compounds": [compound_name(c) or str(c) for c in compounds],
        "compound_codes": compounds,
        "input_coverage": thr,
        "steer_coverage": steer,
        "wear_coverage": wear,
        "gap_coverage": gap,
        "sc_laps": sc,
        "synthetic": synthetic,
        "eligible": eligible,
        "eligibility_reasons": reasons,
        "quality": quality,
        "vehicle_idx": int(head["vehicle_idx"]) if head.get("vehicle_idx") is not None else None,
    }


def list_race_session_uids(*, conn=None) -> list[int]:
    own = conn is None
    if own:
        conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT session_uid
                FROM session
                WHERE session_type IN (15, 16, 17)
                ORDER BY first_seen_at NULLS LAST
                """
            )
            return [int(r[0]) for r in cur.fetchall()]
    finally:
        if own:
            conn.close()


def list_eligible_races(*, conn=None) -> list[dict[str, Any]]:
    own = conn is None
    if own:
        conn = connect()
    try:
        rows = []
        for uid in list_race_session_uids(conn=conn):
            if is_synthetic_session_uid(uid):
                continue
            laps = load_session_laps(uid, conn=conn)
            rows.append(session_inventory_row(uid, laps))
        return rows
    finally:
        if own:
            conn.close()


def _session_metrics(laps: Sequence[dict[str, Any]]) -> dict[str, Any]:
    green = [r for r in laps if is_green_row(r)]
    ints = [intensity(r) for r in green]
    ints = [x for x in ints if x is not None]
    thr = [float(r["pct_full_throttle"]) for r in green if r.get("pct_full_throttle") is not None]
    brk = [float(r["pct_heavy_brake"]) for r in green if r.get("pct_heavy_brake") is not None]
    coast = [float(r["pct_coasting"]) for r in green if r.get("pct_coasting") is not None]
    steer = [float(r["steering_smoothness_rms"]) for r in green if r.get("steering_smoothness_rms") is not None]
    wear = [float(r["tyre_wear_delta_avg"]) for r in green if r.get("tyre_wear_delta_avg") is not None]
    imb = []
    for r in green:
        corners = [r.get("tyre_wear_delta_fl"), r.get("tyre_wear_delta_fr"), r.get("tyre_wear_delta_rl"), r.get("tyre_wear_delta_rr")]
        if any(c is None for c in corners):
            continue
        left = (float(corners[0]) + float(corners[2])) / 2.0
        right = (float(corners[1]) + float(corners[3])) / 2.0
        imb.append(abs(left - right))

    residuals: list[float] = []
    by_stint: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for r in green:
        by_stint[r.get("stint_id")].append(r)
    for _sid, members in by_stint.items():
        usable = [m for m in members if m.get("lap_time_ms") is not None and m.get("tyre_age_at_start") is not None]
        if len(usable) < MIN_STINT_LAPS_CONSISTENCY:
            continue
        xs = [float(m["tyre_age_at_start"]) for m in usable]
        fuel = [float(m["fuel_at_start_kg"]) if m.get("fuel_at_start_kg") is not None else 0.0 for m in usable]
        ys = [float(m["lap_time_ms"]) - FUEL_EFFECT_MS_PER_KG * f for m, f in zip(usable, fuel)]
        slope = theil_sen_slope(xs, ys) or 0.0
        intercepts = [y - slope * x for x, y in zip(xs, ys)]
        intercept = float(statistics.median(intercepts))
        residuals.extend(y - (intercept + slope * x) for x, y in zip(xs, ys))

    close = 0
    gap_n = 0
    for r in green:
        g = r.get("avg_delta_to_front_ms")
        if g is None:
            continue
        gap_n += 1
        gv = float(g)
        if 0 < gv <= CLOSE_GAP_MS:
            close += 1
    first_pos = next((int(r["end_position"]) for r in green if r.get("end_position") is not None), None)
    last_pos = None
    for r in reversed(green):
        if r.get("end_position") is not None:
            last_pos = int(r["end_position"])
            break
    net_pos = None
    if first_pos is not None and last_pos is not None:
        net_pos = first_pos - last_pos  # positive = gained places

    by_compound: dict[int, list[float]] = defaultdict(list)
    for r, inten in zip(green, [intensity(r) for r in green]):
        if r.get("compound_at_start") is None or inten is None:
            continue
        if int(r["compound_at_start"]) in COMPOUND_NAMES and int(r["compound_at_start"]) >= 16:
            by_compound[int(r["compound_at_start"])].append(inten)
    compound_shift = None
    dry_keys = [k for k, v in by_compound.items() if len(v) >= MIN_GREEN_FOR_DIMENSION]
    if len(dry_keys) >= 2:
        meds = [_median(by_compound[k]) for k in dry_keys]
        meds_f = [m for m in meds if m is not None]
        if len(meds_f) >= 2:
            compound_shift = max(meds_f) - min(meds_f)

    sc_response = None
    sc_idx = [i for i, r in enumerate(laps) if r.get("had_safety_car")]
    if sc_idx:
        after = sc_idx[-1]
        before = [intensity(r) for r in laps[max(0, after - 6) : after] if is_green_row(r)]
        after_g = []
        for r in laps[after + 1 : after + 6]:
            if is_green_row(r):
                after_g.append(intensity(r))
        b = [x for x in before if x is not None]
        a = [x for x in after_g if x is not None]
        if len(b) >= 2 and len(a) >= 2:
            sc_response = float(_median(a) or 0) - float(_median(b) or 0)

    wear_med = _median(wear)
    inten_med = _median(ints)
    wear_per_intensity = None
    if wear_med is not None and inten_med is not None and inten_med >= 0.25:
        wear_per_intensity = wear_med / inten_med

    return {
        "n_green": len(green),
        "n_stints": len({r.get("stint_id") for r in green if r.get("stint_id") is not None}),
        "pct_full_throttle": _median(thr),
        "pct_heavy_brake": _median(brk),
        "pct_coasting": _median(coast),
        "intensity": inten_med,
        "steering_rms": _median(steer),
        "wear_delta_pct": wear_med,
        "wear_imbalance_pct": _median(imb),
        "wear_per_intensity": wear_per_intensity,
        "pace_residual_mad_ms": _mad(residuals) if len(residuals) >= MIN_STINT_LAPS_CONSISTENCY else None,
        "n_consistency_laps": len(residuals),
        "close_frac": (close / gap_n) if gap_n >= MIN_GREEN_FOR_DIMENSION else None,
        "gap_n": gap_n,
        "net_positions_gained": net_pos,
        "compound_intensity_shift": compound_shift,
        "n_dry_compounds": len(dry_keys),
        "sc_intensity_delta": sc_response,
        "rolling3_mad_ms": _mad(
            [float(r["rolling_mean_3_lap_ms"]) - float(r["lap_time_ms"]) for r in green if r.get("rolling_mean_3_lap_ms") and r.get("lap_time_ms")]
        ),
    }


def extract_session_features(session_uid: int, laps: Sequence[dict[str, Any]]) -> dict[str, Any]:
    inv = session_inventory_row(session_uid, laps)
    metrics = _session_metrics(laps)
    return {**inv, "metrics": metrics}


def _equal_race_median(session_features: Sequence[dict[str, Any]], key: str) -> Optional[float]:
    vals = []
    for s in session_features:
        v = (s.get("metrics") or {}).get(key)
        if v is not None and math.isfinite(float(v)):
            vals.append(float(v))
    if len(vals) < MIN_SESSIONS_FOR_SCORE:
        return None
    return _median(vals)


def _dim(
    *,
    key: str,
    available: bool,
    score: Optional[float],
    raw: dict[str, Any],
    quality: str,
    n_sessions: int,
    explanation: str,
    warning: Optional[str] = None,
) -> dict[str, Any]:
    return {
        "id": key,
        "available": bool(available and score is not None),
        "presentation_score": _round(score, 1) if available else None,
        "score_scale": SCORE_SCALES[key],
        "raw": raw,
        "quality": quality if available else "unavailable",
        "n_sessions": n_sessions,
        "explanation": explanation,
        "warning": warning,
    }


def score_dimensions(session_features: Sequence[dict[str, Any]]) -> dict[str, Any]:
    usable = [s for s in session_features if s.get("eligible") or s.get("n_green_laps", 0) >= MIN_GREEN_LAPS_SESSION]
    n = len(usable)

    thr = _equal_race_median(usable, "pct_full_throttle")
    brk = _equal_race_median(usable, "pct_heavy_brake")
    inten = _equal_race_median(usable, "intensity")
    agg_score = None
    if inten is not None:
        agg_score = 100.0 * _clip01(inten)
    agg = _dim(
        key="aggressiveness",
        available=inten is not None,
        score=agg_score,
        raw={
            "median_pct_full_throttle": _round(thr, 4),
            "median_pct_heavy_brake": _round(brk, 4),
            "median_intensity": _round(inten, 4),
            "units": {"pct_full_throttle": "fraction of lap", "pct_heavy_brake": "fraction of lap", "intensity": "0-1 mix"},
        },
        quality="high" if n >= 5 else "medium",
        n_sessions=n,
        explanation=(
            f"Equal-race median intensity is {_round(inten, 3)}. "
            "Intensity mixes full-throttle share with heavy-braking share. "
            "A fast lap is not automatically aggressive."
        ),
    )

    rms = _equal_race_median(usable, "steering_rms")
    coast = _equal_race_median(usable, "pct_coasting")
    sm_score = _score_linear(rms, 0.15, 0.70, invert=True)
    smooth = _dim(
        key="smoothness",
        available=rms is not None,
        score=sm_score,
        raw={
            "median_steering_smoothness_rms": _round(rms, 4),
            "median_pct_coasting": _round(coast, 4),
            "units": {"steering_smoothness_rms": "rad/s", "pct_coasting": "fraction of lap"},
        },
        quality="high" if n >= 5 else "medium",
        n_sessions=n,
        explanation=(
            f"Equal-race median steering-rate RMS is {_round(rms, 3)} rad/s. "
            "Lower is smoother. Coasting is listed but not scored as smoothness, "
            "and street circuits inflate RMS independently of style."
        ),
        warning="Steering RMS is circuit-dependent; Monaco is not compared with Spa as if they were the same layout.",
    )

    mad = _equal_race_median(usable, "pace_residual_mad_ms")
    cons_score = _score_linear(mad, 0.0, 1200.0, invert=True)
    cons = _dim(
        key="consistency",
        available=mad is not None,
        score=cons_score,
        raw={
            "median_pace_residual_mad_ms": _round(mad, 1),
            "fuel_effect_ms_per_kg": FUEL_EFFECT_MS_PER_KG,
            "units": {"pace_residual_mad_ms": "ms"},
        },
        quality="high" if mad is not None else "unavailable",
        n_sessions=sum(1 for s in usable if (s.get("metrics") or {}).get("pace_residual_mad_ms") is not None),
        explanation=(
            f"Equal-race median MAD of fuel-and-age-detrended green-lap residuals is {_round(mad, 1)} ms. "
            "The 30 ms/kg fuel term is the same a-priori constant as Phase 5, not a DNA fit."
        ),
    )

    wpi = _equal_race_median(usable, "wear_per_intensity")
    wear = _equal_race_median(usable, "wear_delta_pct")
    imb = _equal_race_median(usable, "wear_imbalance_pct")
    tyre_score = _score_linear(wpi, 1.0, 4.0, invert=True)
    tyre = _dim(
        key="tyre_management",
        available=wpi is not None,
        score=tyre_score,
        raw={
            "median_wear_delta_pct_per_lap": _round(wear, 3),
            "median_wear_per_intensity": _round(wpi, 3),
            "median_left_right_imbalance_pct": _round(imb, 3),
            "units": {"wear_delta_pct_per_lap": "%/lap", "wear_per_intensity": "%/lap per intensity unit"},
        },
        quality="medium",
        n_sessions=sum(1 for s in usable if (s.get("metrics") or {}).get("wear_per_intensity") is not None),
        explanation=(
            f"Wear per intensity unit is {_round(wpi, 3)}. Dividing by intensity avoids treating "
            "slow, low-load laps as superior tyre management."
        ),
    )

    close = _equal_race_median(usable, "close_frac")
    net = _equal_race_median(usable, "net_positions_gained")
    gap_sessions = sum(1 for s in usable if (s.get("metrics") or {}).get("close_frac") is not None)
    race_score = None
    race_avail = gap_sessions >= MIN_SESSIONS_FOR_SCORE and close is not None
    if race_avail:
        close_part = _clip01(close / 0.35)
        net_part = _clip01(((net or 0.0) + 6.0) / 16.0)
        race_score = 100.0 * (0.65 * close_part + 0.35 * net_part)
    race = _dim(
        key="racecraft",
        available=race_avail,
        score=race_score,
        raw={
            "median_close_gap_fraction": _round(close, 4),
            "median_net_positions_gained": _round(net, 2),
            "close_gap_ms": CLOSE_GAP_MS,
            "n_sessions_with_gaps": gap_sessions,
        },
        quality="medium" if race_avail else "unavailable",
        n_sessions=gap_sessions,
        explanation=(
            "Close-proximity laps use player gap-ahead telemetry, not invented overtakes. "
            "Net positions gained includes pit-cycle effects and is not an overtake count."
        ),
        warning=None if race_avail else "Gap coverage is too sparse to score racecraft.",
    )

    shift = _equal_race_median(usable, "compound_intensity_shift")
    sc_delta = _equal_race_median(usable, "sc_intensity_delta")
    n_comp = sum(1 for s in usable if (s.get("metrics") or {}).get("n_dry_compounds", 0) >= 2)
    adapt_avail = n_comp >= MIN_SESSIONS_FOR_SCORE and shift is not None
    adapt_score = None
    if adapt_avail:
        # Structured compound shift around 0.04–0.12 intensity is informative;
        # huge noisy shifts are not automatically better.
        structured = _clip01(1.0 - abs((shift or 0.0) - 0.07) / 0.12)
        adapt_score = 100.0 * structured
        if sc_delta is not None:
            adapt_score = 0.8 * adapt_score + 0.2 * (100.0 * _clip01(abs(sc_delta) / 0.08))
    adapt = _dim(
        key="adaptability",
        available=adapt_avail,
        score=adapt_score,
        raw={
            "median_compound_intensity_shift": _round(shift, 4),
            "median_sc_intensity_delta": _round(sc_delta, 4),
            "n_races_with_two_dry_compounds": n_comp,
        },
        quality="low" if adapt_avail and sc_delta is None else ("medium" if adapt_avail else "unavailable"),
        n_sessions=n_comp,
        explanation=(
            "Adaptability uses intensity change across dry compounds, not residual noise. "
            "Safety-car response is included only when SC laps exist in the selected set."
        ),
        warning=None if adapt_avail else "Fewer than three races have two dry compounds with enough green laps.",
    )

    return {
        "aggressiveness": agg,
        "smoothness": smooth,
        "consistency": cons,
        "tyre_management": tyre,
        "racecraft": race,
        "adaptability": adapt,
    }


def determine_archetype(dimensions: dict[str, Any]) -> dict[str, Any]:
    evidence = {
        ARCHETYPE_AGGRESSIVE: dimensions["aggressiveness"].get("presentation_score"),
        ARCHETYPE_SMOOTH: dimensions["smoothness"].get("presentation_score"),
        ARCHETYPE_RACECRAFT: dimensions["racecraft"].get("presentation_score") if dimensions["racecraft"].get("available") else None,
        ARCHETYPE_ADAPTIVE: dimensions["adaptability"].get("presentation_score") if dimensions["adaptability"].get("available") else None,
    }
    # Smooth evidence also uses consistency when available.
    if dimensions["consistency"].get("available") and evidence[ARCHETYPE_SMOOTH] is not None:
        c = dimensions["consistency"]["presentation_score"]
        evidence[ARCHETYPE_SMOOTH] = 0.65 * evidence[ARCHETYPE_SMOOTH] + 0.35 * float(c)

    available_scores = {k: float(v) for k, v in evidence.items() if v is not None}
    n_dims = sum(1 for d in dimensions.values() if d.get("available"))
    if n_dims < 3 or len(available_scores) < 2:
        return {
            "primary": ARCHETYPE_INSUFFICIENT,
            "secondary": [],
            "evidence": {k: _round(v, 1) for k, v in evidence.items()},
            "separation": None,
            "explanation": "Fewer than three scored dimensions, so no primary archetype is assigned.",
        }

    ranked = sorted(available_scores.items(), key=lambda kv: kv[1], reverse=True)
    top, top_s = ranked[0]
    second, second_s = ranked[1]
    sep = top_s - second_s
    if top_s < ARCHETYPE_MIN_PRIMARY or sep < ARCHETYPE_SEPARATION:
        primary = ARCHETYPE_MIXED
        explanation = (
            f"Top evidence is {top} at {top_s:.1f} versus {second} at {second_s:.1f} "
            f"(separation {sep:.1f} < {ARCHETYPE_SEPARATION:.0f} or below the {ARCHETYPE_MIN_PRIMARY:.0f} bar). "
            "Mixed is used instead of forcing a class."
        )
    else:
        primary = top
        explanation = (
            f"{top} leads with evidence {top_s:.1f}, {sep:.1f} above {second}. "
            "Labels are descriptive of this corpus, not learned classes."
        )
        if primary == ARCHETYPE_ADAPTIVE and not dimensions["adaptability"].get("available"):
            primary = ARCHETYPE_MIXED
            explanation = "Adaptive is not assigned from missing adaptability evidence."
    secondary = [k for k, v in ranked[1:3] if v >= ARCHETYPE_MIN_PRIMARY - 8]
    return {
        "primary": primary,
        "secondary": secondary,
        "evidence": {k: _round(v, 1) for k, v in evidence.items()},
        "separation": _round(sep, 1),
        "explanation": explanation,
    }


def _stability_run(session_features: Sequence[dict[str, Any]], skip_uid: Optional[str] = None) -> dict[str, Any]:
    subset = [s for s in session_features if skip_uid is None or s["session_uid"] != skip_uid]
    dims = score_dimensions(subset)
    arch = determine_archetype(dims)
    return {
        "excluded_session_uid": skip_uid,
        "n_races": len(subset),
        "scores": {k: dims[k].get("presentation_score") for k in DIMENSIONS},
        "available": {k: dims[k].get("available") for k in DIMENSIONS},
        "primary": arch["primary"],
    }


def leave_one_race_out(session_features: Sequence[dict[str, Any]]) -> dict[str, Any]:
    full = _stability_run(session_features, None)
    folds = [_stability_run(session_features, s["session_uid"]) for s in session_features]
    score_ranges: dict[str, Any] = {}
    unstable: list[str] = []
    for key in DIMENSIONS:
        vals = [f["scores"][key] for f in folds if f["scores"][key] is not None]
        if len(vals) < 3:
            score_ranges[key] = {"min": None, "max": None, "range": None}
            unstable.append(key)
            continue
        lo, hi = min(vals), max(vals)
        score_ranges[key] = {"min": _round(lo, 1), "max": _round(hi, 1), "range": _round(hi - lo, 1)}
        if hi - lo >= 12.0:
            unstable.append(key)
    primaries = [f["primary"] for f in folds]
    changed = any(p != full["primary"] for p in primaries)
    influential = []
    for f in folds:
        if f["primary"] != full["primary"]:
            influential.append(f["excluded_session_uid"])
    return {
        "protocol": "leave_one_race_out",
        "full": full,
        "folds": folds,
        "score_ranges": score_ranges,
        "unstable_dimensions": unstable,
        "archetype_changed": changed,
        "influential_races": influential,
        "note": "Descriptive stability on these races only. Not validation against other human drivers.",
    }


def _statistics_block(session_features: Sequence[dict[str, Any]]) -> dict[str, Any]:
    circuits = sorted({s["track"] for s in session_features})
    compounds = sorted({c for s in session_features for c in (s.get("compounds") or [])})
    return {
        "n_races": len(session_features),
        "n_valid_laps": int(sum(s.get("n_green_laps") or 0 for s in session_features)),
        "n_recorded_laps": int(sum(s.get("n_laps") or 0 for s in session_features)),
        "n_valid_stints": int(sum(s.get("n_stints") or 0 for s in session_features)),
        "circuits": circuits,
        "n_circuits": len(circuits),
        "compounds": compounds,
        "typical_pace_residual_mad_ms": _round(_equal_race_median(session_features, "pace_residual_mad_ms"), 1),
    }


def build_profile(
    session_features: Sequence[dict[str, Any]],
    *,
    driver_display_name: str = DEFAULT_DRIVER_NAME,
    profile_id: Optional[str] = None,
) -> dict[str, Any]:
    dims = score_dimensions(session_features)
    arch = determine_archetype(dims)
    stability = leave_one_race_out(session_features)
    stats = _statistics_block(session_features)
    warnings = []
    for key, dim in dims.items():
        if not dim.get("available"):
            warnings.append(f"{key} unavailable: {dim.get('warning') or dim.get('quality')}")
        elif dim.get("warning"):
            warnings.append(f"{key}: {dim['warning']}")
    if stability["archetype_changed"]:
        warnings.append("Primary archetype changes in at least one leave-one-race-out fold.")
    if stability["unstable_dimensions"]:
        warnings.append("Unstable dimensions (LORO range ≥ 12): " + ", ".join(stability["unstable_dimensions"]))
    missing = [k for k, d in dims.items() if not d.get("available")]
    quality = "high"
    if missing or stability["archetype_changed"] or stability["unstable_dimensions"]:
        quality = "medium"
    if arch["primary"] == ARCHETYPE_INSUFFICIENT:
        quality = "low"
    created = _now()
    return {
        "available": True,
        "schema_version": SCHEMA_VERSION,
        "methodology_version": METHODOLOGY_VERSION,
        "profile_id": profile_id or f"dna_{uuid.uuid4().hex[:12]}",
        "driver_display_name": driver_display_name,
        "created_utc": created,
        "updated_utc": created,
        "session_uids": [s["session_uid"] for s in session_features],
        "races": [
            {
                "session_uid": s["session_uid"],
                "track": s["track"],
                "first_seen_at": s.get("first_seen_at"),
                "n_green_laps": s.get("n_green_laps"),
                "n_stints": s.get("n_stints"),
                "compounds": s.get("compounds"),
            }
            for s in session_features
        ],
        "n_races": stats["n_races"],
        "n_valid_laps": stats["n_valid_laps"],
        "n_valid_stints": stats["n_valid_stints"],
        "circuit_coverage": stats["circuits"],
        "dimensions": dims,
        "archetype": arch,
        "quality": {
            "overall": quality,
            "missing_dimensions": missing,
            "stability_archetype_changed": stability["archetype_changed"],
            "unstable_dimensions": stability["unstable_dimensions"],
        },
        "warnings": warnings,
        "stability": {
            "archetype_changed": stability["archetype_changed"],
            "influential_races": stability["influential_races"],
            "unstable_dimensions": stability["unstable_dimensions"],
            "score_ranges": stability["score_ranges"],
        },
        "statistics": stats,
        "live_strategy_affected": False,
        "note": (
            "Descriptive profile of this driver's selected F1 26 races. "
            "It does not change live BOX, tyre or fuel calls."
        ),
    }


def validate_session_uids(raw: Sequence[Any]) -> list[int]:
    if raw is None:
        raise ValueError("session_uids required")
    uids: list[int] = []
    seen: set[int] = set()
    for item in raw:
        uid = parse_uid(item)
        if uid in seen:
            raise ValueError(f"duplicate session_uid {uid_str(uid)}")
        if is_synthetic_session_uid(uid):
            raise ValueError(f"synthetic session is not eligible: {uid_str(uid)}")
        seen.add(uid)
        uids.append(uid)
    if not (MIN_RACES <= len(uids) <= MAX_RACES):
        raise ValueError(f"select {MIN_RACES} to {MAX_RACES} real races, got {len(uids)}")
    return uids


def generate_profile(
    session_uids: Sequence[Any],
    *,
    driver_display_name: str = DEFAULT_DRIVER_NAME,
    conn=None,
) -> dict[str, Any]:
    uids = validate_session_uids(session_uids)
    own = conn is None
    if own:
        conn = connect()
    try:
        features = []
        for uid in uids:
            laps = load_session_laps(uid, conn=conn)
            if not laps:
                raise ValueError(f"no player laps for session {uid_str(uid)}")
            feat = extract_session_features(uid, laps)
            if not feat["eligible"]:
                raise ValueError(
                    f"session {uid_str(uid)} is not eligible: {', '.join(feat['eligibility_reasons']) or 'quality'}"
                )
            features.append(feat)
        return build_profile(features, driver_display_name=driver_display_name)
    finally:
        if own:
            conn.close()


def methodology_markdown(profile: dict[str, Any]) -> str:
    lines = [
        "# Driver DNA v1 methodology",
        "",
        "Descriptive measurements of one human F1 26 driver on selected real races.",
        "Not a classifier trained on multiple drivers. Not a population percentile.",
        "Not a probability. Live strategy is unchanged.",
        "",
        f"- Schema: `{SCHEMA_VERSION}`",
        f"- Methodology: `{METHODOLOGY_VERSION}`",
        f"- Fuel correction: `{FUEL_EFFECT_MS_PER_KG} ms/kg` (same a-priori constant as Phase 5)",
        "- Green laps: timed, not in/out/pit, not SC, damage delta < 40, not a wear reset",
        "- Pooling: equal-race median of session medians (one long race cannot dominate)",
        "- Player car: the vehicle with stored `lap` rows (corpus vehicle_idx 21)",
        "- Synthetic Barcelona UIDs are never eligible",
        "",
        "## Score scales",
    ]
    for key in DIMENSIONS:
        lines.append(f"- **{key}:** {SCORE_SCALES[key]}")
    lines.extend(
        [
            "",
            "## Archetypes",
            "Assigned only when the leading evidence score is at least "
            f"{ARCHETYPE_MIN_PRIMARY:.0f} and leads the runner-up by {ARCHETYPE_SEPARATION:.0f}. "
            "Otherwise Mixed. Adaptive is never inferred from the other three being similar.",
            "",
            "## Stability",
            "Leave-one-race-out on the selected set. A dimension is flagged unstable if the "
            "presentation score moves by 12 or more when any one race is dropped.",
        ]
    )
    if profile:
        lines.extend(["", f"Generated profile `{profile.get('profile_id')}` uses {profile.get('n_races')} races."])
    return "\n".join(lines) + "\n"


def write_artifacts(profile: dict[str, Any], session_features: Sequence[dict[str, Any]], stability: dict[str, Any], *, backend: Optional[Path] = None) -> Path:
    d = output_dir(backend)
    d.mkdir(parents=True, exist_ok=True)
    selected = {
        "schema_version": SCHEMA_VERSION,
        "selection_rule": (
            "Seven real F1 26 races with ≥20 green laps, full driver-input and wear coverage, "
            "distinct circuits matching the preferred calendar where quality allowed, "
            "and Singapore for opponent-table coverage. Synthetic UIDs excluded. "
            "All sessions are in the frozen ns1 development corpus; none are post-cutoff ns1 holdouts."
        ),
        "session_uids": profile["session_uids"],
        "races": session_features,
    }
    feature_summary = {
        "sessions": [{k: s[k] for k in s if k != "metrics"} | {"metrics": s.get("metrics")} for s in session_features]
    }
    dims = profile["dimensions"]
    summary = [
        "# Driver DNA v1 summary",
        "",
        f"- Driver: {profile['driver_display_name']}",
        f"- Archetype: **{profile['archetype']['primary']}**",
        f"- Races: {profile['n_races']}",
        f"- Green laps: {profile['n_valid_laps']}",
        f"- Circuits: {', '.join(profile['circuit_coverage'])}",
        f"- Quality: {profile['quality']['overall']}",
        "",
        "| Dimension | Score | Available | Quality |",
        "|---|---:|:---:|---|",
    ]
    for key in DIMENSIONS:
        drow = dims[key]
        score = drow["presentation_score"] if drow["available"] else "N/A"
        summary.append(f"| {key} | {score} | {drow['available']} | {drow['quality']} |")
    summary.extend(["", profile["archetype"]["explanation"], "", "Live strategy is not affected.", ""])
    if profile.get("warnings"):
        summary.append("## Warnings")
        summary.extend(f"- {w}" for w in profile["warnings"])
        summary.append("")
    with _PHASE7_IO_LOCK:
        _atomic_write_text(d / "driver_profile.json", json.dumps(profile, indent=2, default=str) + "\n")
        _atomic_write_text(d / "selected_races.json", json.dumps(selected, indent=2, default=str) + "\n")
        _atomic_write_text(d / "feature_summary.json", json.dumps(feature_summary, indent=2, default=str) + "\n")
        _atomic_write_text(d / "stability_analysis.json", json.dumps(stability, indent=2, default=str) + "\n")
        _atomic_write_text(d / "methodology.md", methodology_markdown(profile))
        _atomic_write_text(d / "SUMMARY.md", "\n".join(summary) + "\n")
    return d


def load_profile(backend: Optional[Path] = None) -> dict[str, Any]:
    path = output_dir(backend) / "driver_profile.json"
    if not path.exists():
        return {"available": False, "reason": "not_generated", "schema_version": SCHEMA_VERSION}
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != SCHEMA_VERSION:
        return {"available": False, "reason": "stale_schema", "schema_version": data.get("schema_version"), "expected": SCHEMA_VERSION}
    data["available"] = True
    return data


def _default_radio_ptt() -> dict[str, Any]:
    from telemetry.voice_talkback.profile_radio import default_radio_ptt

    return default_radio_ptt()


def _default_conversation_version() -> dict[str, Any]:
    return {
        "value": "v1",
        "allowed": ["v1", "v2"],
        "status": "persisted",
        "detail": "Selects the conversational answer path for typed and spoken questions. The Phase 5 pit call is unchanged.",
    }


def default_preferences() -> dict[str, Any]:
    return {
        "schema_version": PREFERENCES_SCHEMA,
        "updated_utc": _now(),
        "driver_display_name": DEFAULT_DRIVER_NAME,
        "voice": {
            "value": "male",
            "allowed": ["male", "female"],
            "status": "unavailable",
            "detail": "Recorded ElevenLabs clips are a single assembled voice. This choice is stored only and does not retarget clips.",
        },
        "radio_style": {
            "value": "balanced",
            "allowed": ["minimal", "balanced", "detailed"],
            "status": "persisted",
            "detail": "Not applied to live radio. The engineer still speaks importance ≥ 4 (SPEAK_AT).",
        },
        "push_to_talk": {
            "enabled": False,
            "status": "persisted",
            "detail": "Stored with the profile. Live push-to-talk follows Radio settings when that block is configured.",
        },
        "radio_ptt": _default_radio_ptt(),
        "race_engineer_conversation_version": _default_conversation_version(),
        "live_engineer_affected": False,
    }


def load_preferences(backend: Optional[Path] = None) -> dict[str, Any]:
    path = preferences_path(backend)
    if not path.exists():
        return default_preferences()
    data = json.loads(path.read_text(encoding="utf-8"))
    base = default_preferences()
    if not isinstance(data, dict):
        return base
    if data.get("driver_display_name"):
        base["driver_display_name"] = str(data["driver_display_name"])[:40]
    voice = data.get("voice") if isinstance(data.get("voice"), dict) else {}
    if voice.get("value") in ("male", "female"):
        base["voice"]["value"] = voice["value"]
    style = data.get("radio_style") if isinstance(data.get("radio_style"), dict) else {}
    if style.get("value") in ("minimal", "balanced", "detailed"):
        base["radio_style"]["value"] = style["value"]
    ptt = data.get("push_to_talk") if isinstance(data.get("push_to_talk"), dict) else {}
    if "enabled" in ptt:
        base["push_to_talk"]["enabled"] = bool(ptt["enabled"])
    radio = data.get("radio_ptt") if isinstance(data.get("radio_ptt"), dict) else None
    if radio:
        try:
            from telemetry.voice_talkback.profile_radio import normalize_radio_ptt

            base["radio_ptt"] = normalize_radio_ptt(radio, base["radio_ptt"])
            base["radio_ptt"]["configured"] = bool(radio.get("configured"))
        except ValueError:
            pass
    from telemetry.voice_talkback.versioning import normalize_version

    block = data.get("race_engineer_conversation_version")
    if isinstance(block, str):
        base["race_engineer_conversation_version"]["value"] = normalize_version(block)
    elif isinstance(block, dict) and "value" in block:
        base["race_engineer_conversation_version"]["value"] = normalize_version(block.get("value"))
    base["updated_utc"] = data.get("updated_utc") or base["updated_utc"]
    return base


def save_preferences(payload: dict[str, Any], *, backend: Optional[Path] = None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("preferences payload must be an object")
    with _PHASE7_IO_LOCK:
        current = load_preferences(backend)
        if "driver_display_name" in payload and payload["driver_display_name"]:
            current["driver_display_name"] = str(payload["driver_display_name"]).strip()[:40]
        voice = payload.get("voice")
        if isinstance(voice, str) and voice in ("male", "female"):
            current["voice"]["value"] = voice
        elif isinstance(voice, dict) and voice.get("value") in ("male", "female"):
            current["voice"]["value"] = voice["value"]
        style = payload.get("radio_style")
        if isinstance(style, str) and style in ("minimal", "balanced", "detailed"):
            current["radio_style"]["value"] = style
        elif isinstance(style, dict) and style.get("value") in ("minimal", "balanced", "detailed"):
            current["radio_style"]["value"] = style["value"]
        ptt = payload.get("push_to_talk")
        if isinstance(ptt, bool):
            current["push_to_talk"]["enabled"] = ptt
        elif isinstance(ptt, dict) and "enabled" in ptt:
            current["push_to_talk"]["enabled"] = bool(ptt["enabled"])
        if "radio_ptt" in payload:
            from telemetry.voice_talkback.profile_radio import normalize_radio_ptt

            current["radio_ptt"] = normalize_radio_ptt(payload.get("radio_ptt"), current.get("radio_ptt"))
        if "race_engineer_conversation_version" in payload:
            from telemetry.voice_talkback.versioning import normalize_version

            raw = payload.get("race_engineer_conversation_version")
            if isinstance(raw, dict):
                raw = raw.get("value")
            current["race_engineer_conversation_version"]["value"] = normalize_version(raw)
        current["updated_utc"] = _now()
        path = preferences_path(backend)
        _atomic_write_text(path, json.dumps(current, indent=2) + "\n")
        return current


def generate_and_write(
    session_uids: Sequence[Any],
    *,
    driver_display_name: Optional[str] = None,
    backend: Optional[Path] = None,
) -> dict[str, Any]:
    prefs = load_preferences(backend)
    name = driver_display_name or prefs.get("driver_display_name") or DEFAULT_DRIVER_NAME
    conn = connect()
    try:
        uids = validate_session_uids(session_uids)
        features = []
        for uid in uids:
            laps = load_session_laps(uid, conn=conn)
            if not laps:
                raise ValueError(f"no player laps for session {uid_str(uid)}")
            feat = extract_session_features(uid, laps)
            if not feat["eligible"]:
                raise ValueError(
                    f"session {uid_str(uid)} is not eligible: {', '.join(feat['eligibility_reasons']) or 'quality'}"
                )
            features.append(feat)
        profile = build_profile(features, driver_display_name=name)
        stability = leave_one_race_out(features)
        write_artifacts(profile, features, stability, backend=backend)
        return profile
    finally:
        conn.close()


def public_methodology() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "methodology_version": METHODOLOGY_VERSION,
        "dimensions": DIMENSIONS,
        "score_scales": SCORE_SCALES,
        "archetypes": [
            ARCHETYPE_AGGRESSIVE,
            ARCHETYPE_SMOOTH,
            ARCHETYPE_RACECRAFT,
            ARCHETYPE_ADAPTIVE,
            ARCHETYPE_MIXED,
            ARCHETYPE_INSUFFICIENT,
        ],
        "min_races": MIN_RACES,
        "max_races": MAX_RACES,
        "green_lap_rule": "timed, not in/out/pit, not SC, damage < 40, not wear-reset",
        "weighting": "equal-race median of session medians",
        "not_a_population_percentile": True,
        "not_a_probability": True,
        "live_strategy_affected": False,
        "markdown": methodology_markdown({}),
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Driver DNA v1")
    sub = parser.add_subparsers(dest="cmd", required=True)
    gen = sub.add_parser("generate", help="Build and write the profile")
    gen.add_argument("--session-uids", nargs="*", default=None)
    gen.add_argument("--driver-name", default=None)
    sub.add_parser("eligible", help="List eligible real races")
    args = parser.parse_args(argv)
    if args.cmd == "eligible":
        rows = list_eligible_races()
        print(json.dumps(rows, indent=2, default=str))
        return 0
    uids: Sequence[Any] = args.session_uids or list(DEFAULT_SESSION_UIDS)
    profile = generate_and_write(uids, driver_display_name=args.driver_name)
    print(json.dumps({"profile_id": profile["profile_id"], "archetype": profile["archetype"]["primary"], "n_races": profile["n_races"], "scores": {k: profile["dimensions"][k]["presentation_score"] for k in DIMENSIONS}}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
