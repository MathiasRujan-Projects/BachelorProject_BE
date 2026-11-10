"""
PHASE 6 item 1 — measured pit-lane time loss per circuit (F1 26 only).

CLI (from the Backend directory)::

    python -m telemetry.pit_loss --report          # measure + table, no writes
    python -m telemetry.pit_loss --build           # write models/phase6/pit_loss/vN (not active)
    python -m telemetry.pit_loss --promote v1      # activate vN if its validation passed
    python -m telemetry.pit_loss --rollback        # previous active version, or the fixed 18 s

What "pit loss" means here
--------------------------
The time a stop costs compared with staying out, in the same units the strategy
simulator uses: the simulator charges every lap at model pace (in-lap on old
tyres, out-lap on fresh tyres at age 0), so the measured loss is

    sum over the pit-affected laps of (fuel-corrected lap time - reference)

Pit-affected laps are the consecutive laps with ``pit_status <> 0`` (pit entry
lap through pit exit lap); if entry and exit fall in one lap, the next lap is
added as the out-lap. The first affected lap is referenced to the old stint
(mean of its last clean laps, moved to the in-lap tyre age with that stint's
fitted slope); later affected laps to the new stint (first clean laps, moved
back to tyre age 0, 1, ...). This includes pit-lane speed limit, the stationary
time, pit entry/exit and out-lap tyre warm-up — everything the simulator does
not otherwise charge.

A stop is excluded (not measured) when: the race had just started, any
affected lap ran under SC/VSC, no tyre change happened (drive-through /
aborted), either tyre is an intermediate or wet (reference pace then comes
from different track conditions; the simulator plans dry strategy only), a
front wing was changed (repair time is charged separately), a time penalty was
served, or there are fewer than MIN_REF_LAPS clean laps on either side. Rejoining in traffic is a real part of pit loss, so such stops are
kept and flagged (your gap to the car ahead; other cars are not stored).

Circuit estimate (empirical Bayes partial pooling)
--------------------------------------------------
Within-circuit stop variance s2 and between-circuit variance t2 are estimated
from the data (method of moments). A circuit with n stops and mean x gets
    B = (s2/n) / (s2/n + t2),   estimate = B * mu + (1 - B) * x
so one stop is pulled towards the F1 26 mean mu, several stops much less.
Circuits with no usable stop get mu. With no usable stop at all, the fixed
18 s (DEFAULT_PIT_LOSS_MS) is kept.

Chronology
----------
Only per-stop measurements are stored. A profile is always computed "as of" a
session: stops from sessions first seen at or after that session are dropped,
so a race never sees its own stops or any later race.

Promotion
---------
``--build`` writes a candidate with a chronological one-race-ahead evaluation
against the fixed 18 s. ``--promote`` refuses a candidate that failed
VALIDATION_CRITERIA. Nothing is used live until a version is promoted;
``--rollback`` restores the previous active version or the fixed 18 s.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

import numpy as np

from telemetry.decision_engine import DEFAULT_PIT_LOSS_MS
from telemetry.feature_validator import COMPOUND_NAMES
from telemetry.lap_builder import find_backend_dir
from telemetry.race_state import LapSnapshot, group_by_car, is_green_lap
from telemetry.strategy_model import (
    CLEAN_LAP_MARGIN_MS,
    MIN_STINT_LAPS_FOR_SLOPE,
    corrected_time_ms,
    ols_slope,
)

logger = logging.getLogger("telemetry.pit_loss")

PIT_LOSS_VERSION = "pit_loss_v1"
GAME_VERSION = 2026
RACE_SESSION_TYPES: tuple[int, ...] = (15, 16, 17)

WET_CODES: tuple[int, ...] = (7, 8)

REF_LAPS = 3
MIN_REF_LAPS = 2
WING_CHANGE_MIN_PCT = 5.0
TRAFFIC_GAP_MS = 1000.0
TRAFFIC_SHARE = 0.25
OUTLIER_MIN_MS = 5000.0
OUTLIER_MAD_K = 4.0
FALLBACK_PIT_LOSS_MS = float(DEFAULT_PIT_LOSS_MS)

RELIABILITY_RULES = {
    "high": "n >= 3 usable stops and posterior SD <= 1.0 s",
    "medium": "n >= 2 usable stops",
    "low": "1 usable stop (estimate pulled towards the F1 26 mean)",
    "fallback": "no usable stop at this circuit: F1 26 mean of the other circuits",
    "default": "no usable F1 26 stop anywhere: fixed 18 s",
}

VALIDATION_CRITERIA = {
    "min_usable_stops": 10,
    "min_evaluated_stops": 8,
    "chronological_mae_below_fixed_default": True,
    "estimate_range_s": [5.0, 60.0],
}

OVERRIDES_FILE = "game_version_overrides.json"


# --------------------------------------------------------------------------- data


@dataclass(frozen=True)
class SessionInfo:
    session_uid: int
    track: Optional[str]
    first_seen_at: datetime
    game_version: Optional[int]
    session_type: Optional[int]
    game_version_source: str


@dataclass(frozen=True)
class PitTick:
    session_time: float
    pit_status: int
    penalties: int
    position: int
    delta_to_car_in_front_ms: int


@dataclass
class StopMeasurement:
    session_uid: int
    vehicle_idx: int
    track: Optional[str]
    first_seen_at: str
    in_lap: int
    affected_laps: list[int]
    compound_from: Optional[int]
    compound_to: Optional[int]
    status: str
    loss_ms: Optional[float] = None
    lap_excess_ms: list[float] = field(default_factory=list)
    ref_pre_laps: list[int] = field(default_factory=list)
    ref_post_laps: list[int] = field(default_factory=list)
    slope_pre_ms: Optional[float] = None
    slope_post_ms: Optional[float] = None
    pit_lane_s: Optional[float] = None
    stationary_s: Optional[float] = None
    traffic_share: Optional[float] = None
    positions_lost: Optional[int] = None
    flags: list[str] = field(default_factory=list)

    @property
    def usable(self) -> bool:
        return self.status == "ok" and self.loss_ms is not None


def _clean(laps: Sequence[LapSnapshot]) -> list[LapSnapshot]:
    good = [s for s in laps if is_green_lap(s) and s.tyre_age_at_start is not None and corrected_time_ms(s) is not None]
    if not good:
        return []
    med = float(np.median([corrected_time_ms(s) for s in good]))
    return [s for s in good if corrected_time_ms(s) <= med + CLEAN_LAP_MARGIN_MS]  # type: ignore[operator]


def _stint_slope(stint: Sequence[LapSnapshot]) -> float:
    """Fitted pace slope of a stint (ms per lap of tyre age), 0 if too short or negative."""
    if len(stint) < MIN_STINT_LAPS_FOR_SLOPE:
        return 0.0
    b = ols_slope([float(s.tyre_age_at_start) for s in stint], [corrected_time_ms(s) for s in stint])  # type: ignore[misc]
    return max(0.0, b or 0.0)


def _reference(laps: Sequence[LapSnapshot]) -> tuple[float, float]:
    """(mean corrected time, mean tyre age) of the reference laps."""
    return (
        float(np.mean([corrected_time_ms(s) for s in laps])),
        float(np.mean([float(s.tyre_age_at_start) for s in laps])),
    )


def _pit_runs(laps: Sequence[LapSnapshot]) -> list[list[LapSnapshot]]:
    runs: list[list[LapSnapshot]] = []
    cur: list[LapSnapshot] = []
    for s in laps:
        if s.pit_this_lap and (not cur or s.lap_number == cur[-1].lap_number + 1):
            cur.append(s)
            continue
        if cur:
            runs.append(cur)
        cur = [s] if s.pit_this_lap else []
    if cur:
        runs.append(cur)
    return runs


def _tick_summary(ticks: Sequence[PitTick]) -> dict[str, Any]:
    pit = [t for t in ticks if t.pit_status != 0]
    box = [t for t in ticks if t.pit_status == 2]
    racing = [t for t in ticks if t.pit_status == 0 and t.position > 1 and t.delta_to_car_in_front_ms > 0]
    traffic = (
        sum(1 for t in racing if t.delta_to_car_in_front_ms < TRAFFIC_GAP_MS) / len(racing) if racing else None
    )
    before = [t for t in ticks if pit and t.session_time < pit[0].session_time]
    after = [t for t in ticks if pit and t.session_time > pit[-1].session_time]
    return {
        "pit_lane_s": (pit[-1].session_time - pit[0].session_time) if pit else None,
        "stationary_s": (box[-1].session_time - box[0].session_time) if box else None,
        "traffic_share": traffic,
        "penalty_served": bool(ticks) and ticks[0].penalties > ticks[-1].penalties,
        "positions_lost": (after[-1].position - before[-1].position) if before and after else None,
    }


def measure_stops(
    laps: Sequence[LapSnapshot],
    *,
    first_seen_at: datetime,
    ticks_for: Optional[Callable[[int, int, int, int], Sequence[PitTick]]] = None,
    wing: Optional[dict[tuple[int, int, int], Any]] = None,
) -> list[StopMeasurement]:
    """Every pit stop of one car in one race, measured or with the reason it is excluded.

    ``ticks_for(session_uid, vehicle_idx, first_lap, last_lap)`` returns the race_state
    ticks of those laps; ``wing[(uid, vid, lap)]`` has ``max_pct`` / ``min_pct``.
    """
    laps = sorted(laps, key=lambda s: s.lap_number)
    by_lap = {s.lap_number: s for s in laps}
    out: list[StopMeasurement] = []
    for run in _pit_runs(laps):
        first = run[0]
        affected = list(run)
        if len(run) == 1 and (first.lap_number + 1) in by_lap:
            affected.append(by_lap[first.lap_number + 1])
        after = by_lap.get(affected[-1].lap_number + 1)
        m = StopMeasurement(
            session_uid=first.session_uid,
            vehicle_idx=first.vehicle_idx,
            track=first.track,
            first_seen_at=first_seen_at.isoformat(),
            in_lap=first.lap_number,
            affected_laps=[s.lap_number for s in affected],
            compound_from=first.compound_at_start,
            compound_to=(after or affected[-1]).compound_at_start,
            status="ok",
        )
        out.append(m)
        if ticks_for is not None:
            info = _tick_summary(ticks_for(first.session_uid, first.vehicle_idx, affected[0].lap_number, affected[-1].lap_number))
            m.pit_lane_s = info["pit_lane_s"]
            m.stationary_s = info["stationary_s"]
            m.traffic_share = info["traffic_share"]
            m.positions_lost = info["positions_lost"]
            if info["penalty_served"]:
                m.status = "penalty_served"
            if m.traffic_share is not None and m.traffic_share >= TRAFFIC_SHARE:
                m.flags.append("traffic")
        if m.status != "ok":
            continue
        if first.lap_number <= 1:
            m.status = "race_start"
            continue
        if any(s.had_safety_car for s in affected):
            m.status = "safety_car"
            continue
        age_in = first.tyre_age_at_start
        new_age = (after or affected[-1]).tyre_age_at_start
        if age_in is None or new_age is None or (new_age >= age_in and m.compound_to == m.compound_from):
            m.status = "no_tyre_change"
            continue
        if any(c in WET_CODES for c in (m.compound_from, m.compound_to)):
            m.status = "wet_tyres"
            continue
        if wing is not None:
            w_before = wing.get((first.session_uid, first.vehicle_idx, first.lap_number))
            w_after = wing.get((first.session_uid, first.vehicle_idx, (after or affected[-1]).lap_number))
            if (
                w_before is not None
                and w_after is not None
                and w_before.max_pct >= WING_CHANGE_MIN_PCT
                and w_after.max_pct <= w_before.max_pct - WING_CHANGE_MIN_PCT
            ):
                m.status = "front_wing_change"
                continue
        if any(corrected_time_ms(s) is None for s in affected):
            m.status = "missing_time"
            continue
        prev = by_lap.get(first.lap_number - 1)
        pre_stint = _clean([s for s in laps if prev is not None and s.stint_id == prev.stint_id and s.lap_number < first.lap_number])
        post_first = after.stint_id if after is not None else None
        post_stint = _clean([s for s in laps if post_first is not None and s.stint_id == post_first and s.lap_number > affected[-1].lap_number])
        pre, post = pre_stint[-REF_LAPS:], post_stint[:REF_LAPS]
        if len(pre) < MIN_REF_LAPS:
            m.status = "no_pre_reference"
            continue
        if len(post) < MIN_REF_LAPS:
            m.status = "no_post_reference"
            continue
        b_pre, b_post = _stint_slope(pre_stint), _stint_slope(post_stint)
        pre_t, pre_age = _reference(pre)
        post_t, post_age = _reference(post)
        excess: list[float] = []
        for k, s in enumerate(affected):
            if k == 0:
                ref = pre_t + b_pre * (float(age_in) - pre_age)
            else:
                ref = post_t + b_post * (float(k - 1) - post_age)
            excess.append(corrected_time_ms(s) - ref)  # type: ignore[operator]
        m.loss_ms = float(sum(excess))
        m.lap_excess_ms = excess
        m.ref_pre_laps = [s.lap_number for s in pre]
        m.ref_post_laps = [s.lap_number for s in post]
        m.slope_pre_ms = b_pre
        m.slope_post_ms = b_post
    return out


def mark_outliers(stops: list[StopMeasurement]) -> None:
    """Drop a stop far from the other stops at the same circuit (needs >= 2 others)."""
    ok = [s for s in stops if s.usable]
    by_track: dict[Optional[str], list[StopMeasurement]] = {}
    for s in ok:
        by_track.setdefault(s.track, []).append(s)
    resid = [
        s.loss_ms - float(np.median([o.loss_ms for o in g]))  # type: ignore[operator]
        for g in by_track.values()
        if len(g) >= 2
        for s in g
    ]
    if len(resid) < 4:
        return
    sigma = 1.4826 * float(np.median(np.abs(resid)))
    limit = max(OUTLIER_MIN_MS, OUTLIER_MAD_K * sigma)
    for g in by_track.values():
        for s in g:
            others = [o.loss_ms for o in g if o is not s]
            if len(others) >= 2 and abs(s.loss_ms - float(np.median(others))) > limit:  # type: ignore[operator]
                s.status = "outlier"


# --------------------------------------------------------------------------- profile


@dataclass
class PoolingFit:
    mu_ms: float
    se_mu_ms: float
    within_var: Optional[float]
    between_var: Optional[float]
    n_tracks: int
    n_stops: int
    df_within: int


def _fit_pooling(groups: dict[str, list[float]]) -> Optional[PoolingFit]:
    if not groups:
        return None
    n_stops = sum(len(v) for v in groups.values())
    df = sum(len(v) - 1 for v in groups.values())
    ss = sum(float(np.sum((np.asarray(v) - np.mean(v)) ** 2)) for v in groups.values())
    s2 = ss / df if df > 0 else None
    means = np.asarray([np.mean(v) for v in groups.values()], dtype=float)
    ns = np.asarray([len(v) for v in groups.values()], dtype=float)
    if len(means) >= 2 and s2 is not None:
        t2 = max(float(np.var(means, ddof=1)) - float(np.mean(s2 / ns)), 0.0)
    else:
        t2 = None
    if s2 is not None and t2 is not None:
        w = 1.0 / (t2 + s2 / ns)
        mu = float(np.sum(w * means) / np.sum(w))
        se = float(math.sqrt(1.0 / np.sum(w)))
    else:
        mu = float(np.mean(means))
        se = float(np.std(means, ddof=1) / math.sqrt(len(means))) if len(means) >= 2 else float("nan")
    return PoolingFit(mu, se, s2, t2, len(groups), n_stops, df)


def _reliability(n: int, sd_ms: Optional[float]) -> str:
    if n >= 3 and sd_ms is not None and sd_ms <= 1000.0:
        return "high"
    if n >= 2:
        return "medium"
    return "low"


def profile_as_of(
    stops: Sequence[StopMeasurement],
    *,
    as_of: Optional[datetime] = None,
) -> dict[str, Any]:
    """Per-circuit pit loss from stops of sessions first seen strictly before ``as_of``."""
    cutoff = None if as_of is None else as_of.isoformat()
    used = [s for s in stops if s.usable and (cutoff is None or s.first_seen_at < cutoff)]
    groups: dict[str, list[float]] = {}
    for s in used:
        groups.setdefault(s.track or "unknown", []).append(float(s.loss_ms))  # type: ignore[arg-type]
    fit = _fit_pooling(groups)
    tracks: dict[str, Any] = {}
    for track, vals in sorted(groups.items()):
        n = len(vals)
        mean = float(np.mean(vals))
        est, sd, shrink = mean, None, 0.0
        if fit is not None and fit.within_var is not None and fit.between_var is not None:
            se2 = fit.within_var / n
            tau2 = fit.between_var
            shrink = se2 / (se2 + tau2) if (se2 + tau2) > 0 else 1.0
            est = shrink * fit.mu_ms + (1.0 - shrink) * mean
            sd = math.sqrt(1.0 / (1.0 / tau2 + 1.0 / se2)) if tau2 > 0 else fit.se_mu_ms
        tracks[track] = {
            "pit_loss_ms": est,
            "raw_mean_ms": mean,
            "n_stops": n,
            "stop_losses_ms": vals,
            "spread_ms": float(np.std(vals, ddof=1)) if n >= 2 else None,
            "shrinkage_to_mean": shrink,
            "posterior_sd_ms": sd,
            "reliability": _reliability(n, sd),
            "method": "measured, partially pooled" if shrink > 0 else "measured",
        }
    return {
        "version": PIT_LOSS_VERSION,
        "as_of": cutoff,
        "n_usable_stops": len(used),
        "n_sessions": len({s.session_uid for s in used}),
        "pooling": None if fit is None else asdict(fit),
        "tracks": tracks,
    }


def pit_loss_for(profile: Optional[dict[str, Any]], track: Optional[str]) -> dict[str, Any]:
    """What the simulator should charge per stop at ``track``, with its provenance."""
    if profile is None or not profile.get("pooling"):
        return {"pit_loss_ms": FALLBACK_PIT_LOSS_MS, "source": "fixed_default", "reliability": "default", "n_stops": 0, "track": track}
    t = (profile.get("tracks") or {}).get(track or "")
    if t is not None:
        return {
            "pit_loss_ms": float(t["pit_loss_ms"]),
            "source": PIT_LOSS_VERSION,
            "reliability": t["reliability"],
            "n_stops": int(t["n_stops"]),
            "posterior_sd_ms": t.get("posterior_sd_ms"),
            "track": track,
        }
    pool = profile["pooling"]
    tau2 = pool.get("between_var")
    sd = math.sqrt(tau2 + pool["se_mu_ms"] ** 2) if tau2 is not None and not math.isnan(pool["se_mu_ms"]) else None
    return {
        "pit_loss_ms": float(pool["mu_ms"]),
        "source": PIT_LOSS_VERSION,
        "reliability": "fallback",
        "n_stops": 0,
        "posterior_sd_ms": sd,
        "track": track,
    }


# --------------------------------------------------------------------------- evaluation


def evaluate_chronological(stops: Sequence[StopMeasurement], sessions: Sequence[SessionInfo]) -> dict[str, Any]:
    """One race ahead: each race's stops predicted from earlier races only, vs the fixed 18 s."""
    rows: list[dict[str, Any]] = []
    for sess in sorted(sessions, key=lambda s: s.first_seen_at):
        target = [s for s in stops if s.session_uid == sess.session_uid and s.usable]
        if not target:
            continue
        pred = pit_loss_for(profile_as_of(stops, as_of=sess.first_seen_at), sess.track)
        for s in target:
            rows.append(
                {
                    "session_uid": str(sess.session_uid),
                    "track": sess.track,
                    "in_lap": s.in_lap,
                    "actual_ms": s.loss_ms,
                    "pred_ms": pred["pit_loss_ms"],
                    "pred_reliability": pred["reliability"],
                    "fixed_ms": FALLBACK_PIT_LOSS_MS,
                }
            )

    def summary(key: str) -> dict[str, Optional[float]]:
        if not rows:
            return {"mae_ms": None, "bias_ms": None}
        err = np.asarray([r[key] - r["actual_ms"] for r in rows], dtype=float)
        return {"mae_ms": float(np.mean(np.abs(err))), "bias_ms": float(np.mean(err))}

    return {
        "protocol": "chronological one race ahead; race R predicted from races first seen before R",
        "n_stops": len(rows),
        "pit_loss_v1": summary("pred_ms"),
        "fixed_18s": summary("fixed_ms"),
        "rows": rows,
    }


def validate(stops: Sequence[StopMeasurement], evaluation: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any]:
    c = VALIDATION_CRITERIA
    n_usable = sum(1 for s in stops if s.usable)
    m_new = evaluation["pit_loss_v1"]["mae_ms"]
    m_old = evaluation["fixed_18s"]["mae_ms"]
    lo, hi = c["estimate_range_s"]
    ests = [t["pit_loss_ms"] / 1000.0 for t in profile["tracks"].values()]
    checks = {
        "min_usable_stops": n_usable >= c["min_usable_stops"],
        "min_evaluated_stops": evaluation["n_stops"] >= c["min_evaluated_stops"],
        "chronological_mae_below_fixed_default": m_new is not None and m_old is not None and m_new < m_old,
        "estimate_range_s": all(lo <= e <= hi for e in ests),
    }
    return {"criteria": c, "checks": checks, "passed": all(checks.values())}


# --------------------------------------------------------------------------- DB


SESSION_SQL = """
SELECT s.session_uid, t.name, s.first_seen_at, s.game_version, s.session_type
FROM session s LEFT JOIN track t ON t.track_id = s.track_id
WHERE EXISTS (SELECT 1 FROM lap l WHERE l.session_uid = s.session_uid)
ORDER BY s.first_seen_at
"""

LAP_TIME_SQL = """
SELECT session_uid, vehicle_idx, lap_number, session_time_start, session_time_end FROM lap
"""

TICK_SQL = """
SELECT session_time, pit_status, penalties, position, delta_to_car_in_front
FROM race_state
WHERE session_uid = %s AND vehicle_idx = %s AND session_time BETWEEN %s AND %s
ORDER BY session_time
"""


def models_dir() -> Path:
    return find_backend_dir() / "models" / "phase6" / "pit_loss"


def load_overrides() -> dict[str, Any]:
    path = find_backend_dir() / "models" / OVERRIDES_FILE
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def load_sessions(conn) -> list[SessionInfo]:
    overrides = {str(k): v for k, v in (load_overrides().get("sessions") or {}).items()}
    with conn.cursor() as cur:
        cur.execute(SESSION_SQL)
        rows = cur.fetchall()
    out: list[SessionInfo] = []
    for uid, track, first_seen, gv, stype in rows:
        src = "db"
        if gv is None and str(uid) in overrides:
            gv, src = int(overrides[str(uid)]["game_version"]), "override"
        out.append(SessionInfo(int(uid), track, first_seen, None if gv is None else int(gv), stype, src))
    return out


def f1_26_races(sessions: Iterable[SessionInfo]) -> list[SessionInfo]:
    return [
        s
        for s in sessions
        if s.game_version == GAME_VERSION and s.session_type in RACE_SESSION_TYPES and s.session_uid != 0
    ]


def measure_all(snapshots: Optional[Sequence[LapSnapshot]] = None) -> tuple[list[SessionInfo], list[StopMeasurement]]:
    """Measure every stop of every F1 26 race in the database."""
    from telemetry.lap_builder import connect
    from telemetry.race_state import snapshots_from_db
    from telemetry.strategy_sim import load_lap_wing_damage

    conn = connect()
    try:
        races = f1_26_races(load_sessions(conn))
        with conn.cursor() as cur:
            cur.execute(LAP_TIME_SQL)
            bounds = {(int(u), int(v), int(n)): (a, b) for u, v, n, a, b in cur.fetchall()}

        def ticks_for(uid: int, vid: int, first: int, last: int) -> list[PitTick]:
            a = bounds.get((uid, vid, first), (None, None))[0]
            b = bounds.get((uid, vid, last), (None, None))[1]
            if a is None or b is None:
                return []
            with conn.cursor() as cur:
                cur.execute(TICK_SQL, (uid, vid, a, b))
                return [PitTick(float(t), int(p), int(pen), int(pos), int(d)) for t, p, pen, pos, d in cur.fetchall()]

        snaps = list(snapshots) if snapshots is not None else snapshots_from_db()
        wing = load_lap_wing_damage()
        keep = {s.session_uid: s for s in races}
        stops: list[StopMeasurement] = []
        for (uid, _vid), laps in sorted(group_by_car([s for s in snaps if s.session_uid in keep]).items()):
            stops.extend(measure_stops(laps, first_seen_at=keep[uid].first_seen_at, ticks_for=ticks_for, wing=wing))
    finally:
        conn.close()
    mark_outliers(stops)
    return races, stops


# --------------------------------------------------------------------------- versions


def _active_path() -> Path:
    return models_dir() / "active.json"


def read_active() -> dict[str, Any]:
    p = _active_path()
    if not p.exists():
        return {"active": None, "history": []}
    return json.loads(p.read_text(encoding="utf-8"))


def _write(path: Path, payload: Any) -> None:
    from telemetry.ml_models import to_jsonable

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(to_jsonable(payload), indent=2), encoding="utf-8")


def _versions() -> list[str]:
    d = models_dir()
    if not d.exists():
        return []
    return sorted((p.name for p in d.iterdir() if p.is_dir() and p.name.startswith("v")), key=lambda n: int(n[1:]))


def build(races: Sequence[SessionInfo], stops: Sequence[StopMeasurement]) -> tuple[str, dict[str, Any]]:
    versions = _versions()
    name = f"v{int(versions[-1][1:]) + 1 if versions else 1}"
    d = models_dir() / name
    profile = profile_as_of(stops)
    evaluation = evaluate_chronological(stops, races)
    validation = validate(stops, evaluation, profile)
    _write(d / "stops.json", [asdict(s) for s in stops])
    _write(d / "profile_all_races.json", profile)
    _write(d / "evaluation.json", evaluation)
    _write(
        d / "manifest.json",
        {
            "version": name,
            "method": PIT_LOSS_VERSION,
            "built_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "game_version": GAME_VERSION,
            "sessions": [
                {
                    "session_uid": str(s.session_uid),
                    "track": s.track,
                    "first_seen_at": s.first_seen_at.isoformat(),
                    "game_version_source": s.game_version_source,
                }
                for s in races
            ],
            "constants": {
                "ref_laps": REF_LAPS,
                "min_ref_laps": MIN_REF_LAPS,
                "wing_change_min_pct": WING_CHANGE_MIN_PCT,
                "wet_codes": list(WET_CODES),
                "traffic_gap_ms": TRAFFIC_GAP_MS,
                "traffic_share": TRAFFIC_SHARE,
                "outlier_min_ms": OUTLIER_MIN_MS,
                "outlier_mad_k": OUTLIER_MAD_K,
                "fallback_pit_loss_ms": FALLBACK_PIT_LOSS_MS,
            },
            "reliability_rules": RELIABILITY_RULES,
            "validation": validation,
        },
    )
    return name, validation


def promote(name: str) -> None:
    manifest = json.loads((models_dir() / name / "manifest.json").read_text(encoding="utf-8"))
    if not manifest["validation"]["passed"]:
        raise SystemExit(f"{name} failed validation {manifest['validation']['checks']}; not promoted")
    state = read_active()
    if state.get("active") == name:
        return
    state["history"] = list(state.get("history") or []) + [state.get("active")]
    state["active"] = name
    state["promoted_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    _write(_active_path(), state)


def rollback() -> Optional[str]:
    state = read_active()
    history = list(state.get("history") or [])
    state["active"] = history.pop() if history else None
    state["history"] = history
    state["rolled_back_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    _write(_active_path(), state)
    return state["active"]


def load_active_stops() -> Optional[list[StopMeasurement]]:
    """Stops of the promoted version, or None (simulator keeps the fixed 18 s)."""
    name = read_active().get("active")
    if not name:
        return None
    path = models_dir() / name / "stops.json"
    if not path.exists():
        logger.warning("active pit-loss version %s has no stops.json; using fixed default", name)
        return None
    return [StopMeasurement(**row) for row in json.loads(path.read_text(encoding="utf-8"))]


def live_pit_loss(track: Optional[str], session_first_seen_at: Optional[datetime]) -> dict[str, Any]:
    """Pit loss for a live race from the promoted version, as of that race."""
    stops = load_active_stops()
    if stops is None:
        return pit_loss_for(None, track)
    if session_first_seen_at is None:
        return pit_loss_for(None, track)
    return pit_loss_for(profile_as_of(stops, as_of=session_first_seen_at), track)


def session_pit_loss(session_uid: int) -> dict[str, Any]:
    """``live_pit_loss`` for a session in the database (track and first_seen_at looked up)."""
    from telemetry.lap_builder import connect

    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT t.name, s.first_seen_at FROM session s LEFT JOIN track t ON t.track_id = s.track_id "
                "WHERE s.session_uid = %s",
                (int(session_uid),),
            )
            row = cur.fetchone()
    finally:
        conn.close()
    track, first_seen = (row or (None, None))
    return live_pit_loss(track, first_seen)


# --------------------------------------------------------------------------- CLI


def _fmt_s(ms: Optional[float]) -> str:
    return "—" if ms is None else f"{ms / 1000.0:.1f}"


def print_report(races: Sequence[SessionInfo], stops: Sequence[StopMeasurement]) -> None:
    profile = profile_as_of(stops)
    print(f"F1 26 races: {len(races)}  (game_version from override: {sum(1 for r in races if r.game_version_source == 'override')})")
    print(f"Stops found: {len(stops)}  usable: {sum(1 for s in stops if s.usable)}")
    print()
    print(f"{'track':<18}{'lap':>4}  {'laps':<8}{'tyres':<10}{'loss s':>7}{'lane s':>8}{'box s':>7}{'traffic':>8}{'pos':>5}  status")
    for s in sorted(stops, key=lambda x: (x.first_seen_at, x.in_lap)):
        tr = "—" if s.traffic_share is None else f"{s.traffic_share:.0%}"
        pos = "—" if s.positions_lost is None else f"{s.positions_lost:+d}"
        tyres = f"{COMPOUND_NAMES.get(s.compound_from, '?')}>{COMPOUND_NAMES.get(s.compound_to, '?')}"
        print(
            f"{(s.track or '?'):<18}{s.in_lap:>4}  {','.join(map(str, s.affected_laps)):<8}{tyres:<10}"
            f"{_fmt_s(s.loss_ms):>7}{('—' if s.pit_lane_s is None else f'{s.pit_lane_s:.1f}'):>8}"
            f"{('—' if s.stationary_s is None else f'{s.stationary_s:.1f}'):>7}{tr:>8}{pos:>5}  "
            f"{s.status}{(' [' + ','.join(s.flags) + ']') if s.flags else ''}"
        )
    print()
    pool = profile["pooling"] or {}
    print(
        "Pooling: F1 26 mean {:.1f} s (SE {:.1f}), within-circuit SD {}, between-circuit SD {}".format(
            pool.get("mu_ms", float("nan")) / 1000.0,
            pool.get("se_mu_ms", float("nan")) / 1000.0,
            "—" if pool.get("within_var") is None else f"{math.sqrt(pool['within_var']) / 1000.0:.1f} s",
            "—" if pool.get("between_var") is None else f"{math.sqrt(pool['between_var']) / 1000.0:.1f} s",
        )
    )
    print(f"{'track':<18}{'n':>3}{'raw mean':>10}{'spread':>8}{'estimate':>10}{'± SD':>7}{'shrink':>8}  reliability")
    for r in races:
        t = profile["tracks"].get(r.track or "")
        if t is None:
            fb = pit_loss_for(profile, r.track)
            print(f"{(r.track or '?'):<18}{0:>3}{'—':>10}{'—':>8}{_fmt_s(fb['pit_loss_ms']):>10}{_fmt_s(fb.get('posterior_sd_ms')):>7}{'—':>8}  {fb['reliability']}")
            continue
        print(
            f"{(r.track or '?'):<18}{t['n_stops']:>3}{_fmt_s(t['raw_mean_ms']):>10}{_fmt_s(t['spread_ms']):>8}"
            f"{_fmt_s(t['pit_loss_ms']):>10}{_fmt_s(t['posterior_sd_ms']):>7}{t['shrinkage_to_mean']:>8.2f}  {t['reliability']}"
        )
    ev = evaluate_chronological(stops, races)
    print()
    print(
        f"Chronological one-race-ahead ({ev['n_stops']} stops): "
        f"pit_loss_v1 MAE {_fmt_s(ev['pit_loss_v1']['mae_ms'])} s (bias {_fmt_s(ev['pit_loss_v1']['bias_ms'])}), "
        f"fixed 18 s MAE {_fmt_s(ev['fixed_18s']['mae_ms'])} s (bias {_fmt_s(ev['fixed_18s']['bias_ms'])})"
    )


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="PHASE 6 measured pit loss per circuit (F1 26).")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--report", action="store_true", help="measure and print, no writes (default)")
    g.add_argument("--build", action="store_true", help="write a new candidate version (not active)")
    g.add_argument("--promote", metavar="VERSION", help="activate a version that passed validation")
    g.add_argument("--rollback", action="store_true", help="restore the previous active version")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    if args.promote:
        promote(args.promote)
        print(f"active pit-loss version: {read_active()['active']}")
        return 0
    if args.rollback:
        print(f"active pit-loss version: {rollback() or 'none (fixed 18 s)'}")
        return 0
    races, stops = measure_all()
    print_report(races, stops)
    if args.build:
        name, validation = build(races, stops)
        print()
        print(f"built {name}: validation {'PASSED' if validation['passed'] else 'FAILED'} {validation['checks']}")
        print(f"not active; run --promote {name} to use it")
    return 0


if __name__ == "__main__":
    sys.exit(main())
