"""
PHASE 6 item 3 — next-stint degradation (dataset, candidates, evaluation).

CLI (from the Backend directory)::

    python -m telemetry.next_stint dataset
    python -m telemetry.next_stint evaluate

``dataset`` collects every dry stint transition of the F1 26 races (player
car): the stint before a stop, the stint after it, and what was known at
the last lap before the in-lap (decision lap L = in-lap - 1). The target is
the new stint's degradation as it then happened: OLS slope of fuel-corrected
lap time on tyre age over its clean laps (>= MIN_TRUTH_LAPS), and its mean
per-lap wear. Everything used as input comes from laps <= L of that race
and from races first seen before it.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import asdict, dataclass
from typing import Any, Optional, Sequence

import numpy as np

from telemetry.race_state import LapSnapshot, is_green_lap

logger = logging.getLogger("telemetry.next_stint")

MIN_TRUTH_LAPS = 4

EXTRA_SQL = """
SELECT l.session_uid, l.vehicle_idx, l.lap_number, lf.avg_tyre_temp_surface, lf.avg_g_force_lat,
       lf.tyre_wear_delta_fl, lf.tyre_wear_delta_fr, lf.tyre_wear_delta_rl, lf.tyre_wear_delta_rr,
       lf.avg_delta_to_front_ms, lf.pct_drs_open
FROM lap l JOIN lap_feature lf ON lf.lap_id = l.lap_id
"""


def load_extras() -> dict[tuple[int, int, int], dict[str, Optional[float]]]:
    """Per-lap telemetry the LapSnapshot does not carry: tyre surface temperature, lateral g, wear per corner."""
    from telemetry.lap_builder import connect

    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(EXTRA_SQL)
            rows = cur.fetchall()
    finally:
        conn.close()
    out: dict[tuple[int, int, int], dict[str, Optional[float]]] = {}
    for uid, vid, lap, temp, lat, fl, fr, rl, rr, gap, drs in rows:
        corners = [v for v in (fl, fr, rl, rr) if v is not None]
        out[(int(uid), int(vid), int(lap))] = {
            "tyre_temp": None if temp is None else float(temp),
            "lat_g": None if lat is None else float(lat),
            "wear_max_corner": max(corners) if corners else None,
            "gap_front_ms": None if gap is None else float(gap),
            "drs_pct": None if drs is None else float(drs),
        }
    return out


def stint_summary(
    hist: Sequence[LapSnapshot],
    stint_id: int,
    upto_lap: int,
    extras: dict[tuple[int, int, int], dict[str, Optional[float]]],
) -> Optional[dict[str, Any]]:
    """Degradation of one stint from its laps <= ``upto_lap``: OLS slope on clean laps, wear per lap, tyre temperature."""
    from telemetry.ml_models import is_usable_for_degradation
    from telemetry.strategy_model import clean_stint_laps, corrected_time_ms, ols_slope, softness

    seen = [s for s in hist if s.lap_number <= upto_lap]
    laps = [s for s in seen if s.stint_id == stint_id]
    if not laps:
        return None
    last = max(laps, key=lambda s: s.lap_number)
    clean = clean_stint_laps(seen, last)
    if len(clean) < MIN_TRUTH_LAPS:
        return None
    code = clean[0].compound_at_start
    if softness(code) is None:
        return None
    age = [float(s.tyre_age_at_start) for s in clean]
    y = [corrected_time_ms(s) for s in clean]
    slope = ols_slope(age, y)
    if slope is None:
        return None
    intercept = float(np.mean(y) - slope * np.mean(age))
    wear = [float(s.wear_delta_avg) for s in laps if is_usable_for_degradation(s, seen)]
    ex = [extras.get((s.session_uid, s.vehicle_idx, s.lap_number)) or {} for s in clean]
    temps = [e["tyre_temp"] for e in ex if e.get("tyre_temp") is not None]
    lat = [e["lat_g"] for e in ex if e.get("lat_g") is not None]
    corner = [e["wear_max_corner"] for e in ex if e.get("wear_max_corner") is not None]
    track_t = [float(s.track_temperature) for s in clean if s.track_temperature is not None]
    return {
        "stint_id": stint_id,
        "compound": int(code),
        "softness": softness(code),
        "slope_ms": float(slope),
        "intercept_ms": intercept,
        "n_laps": len(clean),
        "first_lap": min(s.lap_number for s in laps),
        "last_lap": last.lap_number,
        "age_range": [int(min(age)), int(max(age))],
        "wear_rate_pct": float(np.mean(wear)) if wear else None,
        "wear_max_corner_pct": float(np.mean(corner)) if corner else None,
        "tyre_temp_c": float(np.mean(temps)) if temps else None,
        "track_temp_c": float(np.mean(track_t)) if track_t else None,
        "lat_g": float(np.mean(lat)) if lat else None,
    }


def _transitions(job: dict[str, Any]) -> list[dict[str, Any]]:
    from telemetry.early_stop_study import _actual_stops
    from telemetry.strategy_model import build_state, fit_prior
    from telemetry.strategy_sim import DRY_CODES, new_stint_model

    hist: list[LapSnapshot] = job["hist"]
    extras = job["extras"]
    prior = fit_prior(job["earlier"])
    by_lap = {s.lap_number: s for s in hist}
    total = job["total_laps"]
    lat = [
        (s.lap_number, (extras.get((s.session_uid, s.vehicle_idx, s.lap_number)) or {}).get("lat_g"))
        for s in hist
        if is_green_lap(s)
    ]
    rows: list[dict[str, Any]] = []
    for P, code_new in _actual_stops(hist):
        cur = by_lap.get(P - 1)
        nxt = next((by_lap[n] for n in sorted(by_lap) if n > P and not by_lap[n].pit_this_lap), None)
        if cur is None or nxt is None or cur.stint_id is None or nxt.stint_id is None:
            continue
        if cur.compound_at_start not in DRY_CODES or code_new not in DRY_CODES:
            continue
        L = P - 1
        truth = stint_summary(hist, nxt.stint_id, 10**6, extras)
        if truth is None:
            continue
        seen = [s for s in hist if s.lap_number <= L]
        state = build_state(cur, seen, prior)
        if state is None:
            continue
        current = stint_summary(hist, cur.stint_id, L, extras)
        earlier = []
        for sid in sorted({s.stint_id for s in seen if s.stint_id is not None and s.stint_id != cur.stint_id}):
            st = stint_summary(hist, sid, L, extras)
            if st is not None and st["compound"] in DRY_CODES:
                earlier.append(st)
        base = new_stint_model(state, prior, code_new)
        lat_so_far = [g for n, g in lat if n <= L and g is not None]
        rows.append(
            {
                "session_uid": str(job["session_uid"]),
                "race_index": job["race_index"],
                "track": job["track"],
                "total_laps": total,
                "in_lap": P,
                "decision_lap": L,
                "laps_after_stop": total - P,
                "code_cur": int(cur.compound_at_start),
                "code_new": int(code_new),
                "truth": truth,
                "current": current,
                "earlier_stints": earlier,
                "state": {
                    "slope_ms": state.slope_ms_per_lap,
                    "slope_observed_ms": state.slope_observed_ms,
                    "slope_prior_ms": state.slope_prior_ms,
                    "n_slope_laps": state.n_slope_laps,
                    "wear_rate_pct": state.wear_rate_pct,
                    "track_temp_c": state.track_temperature,
                    "tyre_age": state.tyre_age_at_start,
                },
                "prior_slope_new_ms": prior.slope_ms(_soft(code_new), state.track_temperature),
                "baseline": {"slope_ms": base.slope_ms, "fresh_ms": base.fresh_ms, "wear_rate_pct": base.wear_rate_pct},
                "race_lat_g": float(np.mean(lat_so_far)) if lat_so_far else None,
            }
        )
    return rows


def race_stints(job: dict[str, Any]) -> dict[str, Any]:
    """Every completed dry stint of the race (training data once the race is history)."""
    from telemetry.strategy_sim import DRY_CODES

    hist = job["hist"]
    stints = []
    for sid in sorted({s.stint_id for s in hist if s.stint_id is not None}):
        st = stint_summary(hist, sid, 10**6, job["extras"])
        if st is not None and st["compound"] in DRY_CODES:
            stints.append(st)
    return {
        "session_uid": str(job["session_uid"]),
        "race_index": job["race_index"],
        "track": job["track"],
        "total_laps": job["total_laps"],
        "stints": stints,
    }


def _soft(code: int) -> Optional[float]:
    from telemetry.strategy_model import softness

    return softness(code)


def build_jobs() -> list[dict[str, Any]]:
    """Every F1 26 race, player car, with the earlier races' snapshots (the first race is history only)."""
    from telemetry.lap_builder import connect
    from telemetry.pit_loss import f1_26_races, load_sessions
    from telemetry.race_state import group_by_car, snapshots_from_db
    from telemetry.strategy_sim import session_total_laps

    conn = connect()
    try:
        races = sorted(f1_26_races(load_sessions(conn)), key=lambda s: s.first_seen_at)
    finally:
        conn.close()
    snaps = snapshots_from_db()
    extras = load_extras()
    jobs = []
    for i, race in enumerate(races):
        earlier_uids = {r.session_uid for r in races[:i]}
        cars = group_by_car([s for s in snaps if s.session_uid == race.session_uid])
        if not cars:
            continue
        (uid, vid), hist = sorted(cars.items())[0]
        jobs.append(
            {
                "session_uid": uid,
                "race_index": i,
                "track": race.track,
                "hist": sorted(hist, key=lambda s: s.lap_number),
                "earlier": [s for s in snaps if s.session_uid in earlier_uids],
                "earlier_uids": sorted(earlier_uids),
                "extras": {k: v for k, v in extras.items() if k[0] == uid},
                "total_laps": session_total_laps(uid) or max(s.lap_number for s in hist),
            }
        )
    return jobs


# --------------------------------------------------------------------------- candidates
#
# slope(stint) = base(x) * R_race
#   base(x)  cross-race compound curve, log(slope) = a + b*softness [+ c*extra],
#            least squares weighted by laps, on completed dry stints of earlier
#            races with slope > 0 (a non-positive whole-stint slope is noise).
#   R_race   this race's level: lap-weighted mean of slope_k / base(x_k) over its
#            stints observed so far, shrunk to 1 with weight n0 laps.
#            n0 = sigma^2 / tau^2 from the earlier races (empirical Bayes):
#            sigma^2 = lap-level within-race variance of the ratio,
#            tau^2   = between-race variance of the race-mean ratio.

FEATURES: dict[str, tuple[str, ...]] = {
    "compound": (),
    "compound_temp": ("track_temp_c",),
    "compound_tyretemp": ("tyre_temp_c",),
    "compound_len": ("log_n",),
    "compound_latg": ("lat_g",),
}
TARGETS: tuple[str, ...] = ("slope_ms", "wear_rate_pct")


def _x(st: dict[str, Any], extra: Sequence[str], n_laps: Optional[float] = None) -> Optional[list[float]]:
    row = [1.0, float(st["softness"])]
    for f in extra:
        if f == "log_n":
            n = n_laps if n_laps is not None else st["last_lap"] - st["first_lap"] + 1
            row.append(float(np.log(max(1.0, n))))
        else:
            v = st.get(f)
            if v is None:
                return None
            row.append(float(v))
    return row


class CompoundCurve:
    def __init__(self, stints: Sequence[dict[str, Any]], extra: Sequence[str] = (), target: str = "slope_ms"):
        self.extra = tuple(extra)
        self.target = target
        rows = [
            (x, st)
            for st in stints
            if st.get(target) is not None and st[target] > 0
            for x in [_x(st, extra)]
            if x is not None
        ]
        self.n = len(rows)
        self.coef: Optional[np.ndarray] = None
        self.ranges: list[tuple[float, float]] = []
        if self.n < len(self.extra) + 4:
            return
        X = np.asarray([x for x, _ in rows], dtype=float)
        y = np.log(np.asarray([st[target] for _, st in rows], dtype=float))
        w = np.sqrt(np.asarray([st["n_laps"] for _, st in rows], dtype=float))
        self.coef = np.linalg.lstsq(X * w[:, None], y * w, rcond=None)[0]
        self.ranges = [(float(X[:, j].min()), float(X[:, j].max())) for j in range(X.shape[1])]

    def __call__(self, st: dict[str, Any], n_laps: Optional[float] = None) -> Optional[float]:
        if self.coef is None:
            return None
        x = _x(st, self.extra, n_laps)
        if x is None:
            return None
        # No extrapolation beyond the training range of any input.
        x = [min(max(v, lo), hi) for v, (lo, hi) in zip(x, self.ranges)]
        return float(np.exp(np.dot(self.coef, x)))


def shrink_weight(races: Sequence[Sequence[dict[str, Any]]], curve: CompoundCurve) -> Optional[float]:
    """n0 (laps) for the race factor from earlier races' stints; None = no detectable race effect."""
    means, within, sizes = [], [], []
    for stints in races:
        q = [
            (st[curve.target] / b, st["n_laps"])
            for st in stints
            if st.get(curve.target) is not None
            for b in [curve(st)]
            if b
        ]
        if len(q) < 2:
            continue
        v = np.asarray([a for a, _ in q])
        n = np.asarray([c for _, c in q], dtype=float)
        m = float(np.average(v, weights=n))
        means.append(m)
        sizes.append(float(n.sum()))
        within.append(float(np.sum(n * (v - m) ** 2) / (len(q) - 1)))
    if len(means) < 3:
        return None
    sigma2 = float(np.mean(within))
    tau2 = float(np.var(means, ddof=1)) - sigma2 * float(np.mean([1.0 / s for s in sizes]))
    if tau2 <= 0:
        return None
    return sigma2 / tau2


def race_factor(observed: Sequence[dict[str, Any]], curve: CompoundCurve, n0: Optional[float]) -> float:
    if n0 is None:
        return 1.0
    num, den = n0, n0
    for st in observed:
        b = curve(st)
        if b and st.get(curve.target) is not None:
            num += st["n_laps"] * st[curve.target] / b
            den += st["n_laps"]
    return num / den


def _new_stint(row: dict[str, Any]) -> dict[str, Any]:
    """What is known about the new stint at the decision lap: compound and conditions now."""
    cur = row["current"] or {}
    return {
        "softness": row["truth"]["softness"],
        "track_temp_c": row["state"]["track_temp_c"],
        "tyre_temp_c": cur.get("tyre_temp_c"),
        "lat_g": row.get("race_lat_g"),
        "first_lap": row["in_lap"] + 1,
        "last_lap": row["truth"]["last_lap"],
    }


def predict(
    row: dict[str, Any],
    history: Sequence[dict[str, Any]],
    candidate: str,
    target: str = "slope_ms",
) -> Optional[float]:
    """Next-stint ``target`` for ``row`` from the races in ``history`` (earlier races only)."""
    if candidate == "v2":
        return row["baseline"][target]
    if candidate == "current_live":
        if target == "wear_rate_pct":
            return row["state"]["wear_rate_pct"]
        return None if row["current"] is None else row["current"][target]
    base_name, _, use = candidate.partition("+")
    curve = CompoundCurve([st for r in history for st in r["stints"]], FEATURES[base_name], target)
    new = _new_stint(row)
    n_new = row["truth"]["last_lap"] - row["in_lap"] if base_name == "compound_len" else None
    b = curve(new, n_new)
    if b is None:
        return None
    if not use:
        return b
    observed = [row["current"]] if row["current"] else []
    if use == "race_all":
        observed = observed + list(row["earlier_stints"])
    n0 = shrink_weight([r["stints"] for r in history], curve)
    return b * race_factor(observed, curve, n0)


CANDIDATES: tuple[str, ...] = (
    "v2",
    "current_live",
    "compound",
    "compound+race_current",
    "compound+race_all",
    "compound_temp+race_all",
    "compound_tyretemp+race_all",
    "compound_len+race_all",
    "compound_latg+race_current",
)


def evaluate(data: dict[str, Any], target: str = "slope_ms") -> dict[str, Any]:
    """Chronological: each transition is predicted from earlier races only; no curve yet -> v2 (counted)."""
    races = sorted(data["races"], key=lambda r: r["race_index"])
    out: dict[str, Any] = {}
    for cand in CANDIDATES:
        errs, rows = [], []
        n_fallback = 0
        for row in data["rows"]:
            truth = row["truth"].get(target)
            if truth is None:
                continue
            history = [r for r in races if r["race_index"] < row["race_index"]]
            pred = predict(row, history, cand, target)
            if pred is None:
                pred = row["baseline"][target]
                n_fallback += 1
            rows.append({"track": row["track"], "in_lap": row["in_lap"], "pred": pred, "truth": truth})
            errs.append(pred - truth)
        e = np.asarray(errs, dtype=float)
        nd = 1 if target == "slope_ms" else 3
        out[cand] = {
            "n": len(errs),
            "n_fallback_v2": n_fallback,
            "mae_ms": round(float(np.mean(np.abs(e))), nd) if len(e) else None,
            "median_abs_ms": round(float(np.median(np.abs(e))), nd) if len(e) else None,
            "bias_ms": round(float(np.mean(e)), nd) if len(e) else None,
            "rows": rows,
        }
    return out


# --------------------------------------------------------------------------- model used by the simulator

NS_VERSION = "ns1"
NS_CANDIDATE = "compound+race_current"


@dataclass
class NextStintModel:
    """ns1: new-stint slope = compound curve(softness) x race factor of the current stint.

    Fresh pace and wear rate of the new stint stay the phase5_v2 ones.
    """

    coef: list[float]
    ranges: list[list[float]]
    n0_laps: Optional[float]
    n_stints: int
    train_session_uids: list[str]
    version: str = NS_VERSION

    def base_ms(self, soft: float) -> float:
        x = [1.0, float(soft)]
        x = [min(max(v, lo), hi) for v, (lo, hi) in zip(x, self.ranges)]
        return float(np.exp(np.dot(self.coef, x)))

    def race_factor(self, observed: Sequence[dict[str, Any]]) -> float:
        if self.n0_laps is None:
            return 1.0
        num = den = self.n0_laps
        for st in observed:
            num += st["n_laps"] * st["slope_ms"] / self.base_ms(st["softness"])
            den += st["n_laps"]
        return num / den

    def slope_ms(self, code: int, observed: Sequence[dict[str, Any]]) -> Optional[float]:
        from telemetry.strategy_model import softness

        soft = softness(code)
        if soft is None:
            return None
        return self.base_ms(soft) * self.race_factor(observed)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def race_stint_lists(snapshots: Sequence[LapSnapshot]) -> list[list[dict[str, Any]]]:
    """Completed dry stints per (race, car)."""
    from telemetry.race_state import group_by_car
    from telemetry.strategy_sim import DRY_CODES

    out = []
    for _key, hist in sorted(group_by_car(snapshots).items()):
        hist = sorted(hist, key=lambda s: s.lap_number)
        stints = []
        for sid in sorted({s.stint_id for s in hist if s.stint_id is not None}):
            st = stint_summary(hist, sid, 10**6, {})
            if st is not None and st["compound"] in DRY_CODES:
                stints.append(st)
        out.append(stints)
    return out


def fit_next_stint(snapshots: Sequence[LapSnapshot]) -> Optional[NextStintModel]:
    """ns1 from the given (earlier / other) races; None when there are too few stints for a curve."""
    races = race_stint_lists(snapshots)
    curve = CompoundCurve([st for r in races for st in r], FEATURES["compound"])
    if curve.coef is None:
        return None
    return NextStintModel(
        coef=[float(v) for v in curve.coef],
        ranges=[list(r) for r in curve.ranges],
        n0_laps=shrink_weight(races, curve),
        n_stints=curve.n,
        train_session_uids=sorted({str(s.session_uid) for s in snapshots}),
    )


def observed_current_stint(history: Sequence[LapSnapshot], current: LapSnapshot) -> list[dict[str, Any]]:
    """The current stint's degradation from laps <= L (empty until MIN_TRUTH_LAPS clean laps)."""
    from telemetry.strategy_sim import DRY_CODES

    if current.stint_id is None:
        return []
    hist = [s for s in history if s.session_uid == current.session_uid and s.vehicle_idx == current.vehicle_idx]
    st = stint_summary(hist, current.stint_id, current.lap_number, {})
    return [st] if st is not None and st["compound"] in DRY_CODES else []


def models_dir():
    from telemetry.strategy_model import find_backend_dir

    return find_backend_dir() / "models" / "phase6" / "next_stint"


def active_version(directory=None) -> Optional[str]:
    """Promoted next-stint model version, or None (simulator keeps phase5_v2)."""
    path = (directory or models_dir()) / "active.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8")).get("active")


def load_excluding(session_uid: int) -> Optional[NextStintModel]:
    """The promoted model refitted on every other F1 26 race, or None when nothing is promoted."""
    version = active_version()
    if version is None:
        return None
    if version != NS_VERSION:
        logger.warning("active next-stint model %s is unknown to this code; keeping phase5_v2", version)
        return None
    from telemetry.lap_builder import connect
    from telemetry.pit_loss import f1_26_races, load_sessions
    from telemetry.race_state import snapshots_from_db

    conn = connect()
    try:
        uids = {r.session_uid for r in f1_26_races(load_sessions(conn))} - {session_uid}
    finally:
        conn.close()
    return fit_next_stint([s for s in snapshots_from_db() if s.session_uid in uids])


def dataset_path(start_rule: Optional[str] = None):
    """Transitions built under a race-start rule (default: the active one); "off" = dataset.json."""
    from telemetry.race_state import get_race_start_rule

    rule = start_rule or get_race_start_rule()
    return models_dir() / ("dataset.json" if rule == "off" else f"dataset_{rule}.json")


def main(argv: Optional[Sequence[str]] = None) -> int:
    from telemetry.pit_loss import _write

    p = argparse.ArgumentParser(description="Next-stint degradation: dataset and evaluation.")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dataset")
    d.add_argument("--start-rule", choices=("off", "standing_start", "first_two_laps"), default="off")
    sub.add_parser("evaluate")
    w = sub.add_parser("write", help="store ns1 fitted on every F1 26 race plus its evaluation (not active)")
    w.add_argument("--version", default=NS_VERSION)
    pr = sub.add_parser("promote")
    pr.add_argument("version")
    args = p.parse_args(argv)
    if args.cmd == "promote":
        if not (models_dir() / args.version / "evaluation.json").exists():
            raise SystemExit(f"{models_dir() / args.version} has no evaluation.json; run write first")
        _write(models_dir() / "active.json", {"active": args.version})
        print(f"active next-stint model: {args.version}")
        return 0
    if args.cmd == "write":
        data = json.loads(dataset_path().read_text(encoding="utf-8"))
        uids = {int(r["session_uid"]) for r in data["races"]}
        from telemetry.race_state import snapshots_from_db

        model = fit_next_stint([s for s in snapshots_from_db() if s.session_uid in uids])
        if model is None:
            raise SystemExit("too few stints for the compound curve")
        d = models_dir() / args.version
        _write(d / "model.json", model.to_json())
        _write(
            d / "evaluation.json",
            {"candidate": NS_CANDIDATE, **{t: evaluate(data, t) for t in TARGETS}},
        )
        print(f"wrote {d} (not active; run promote). Live refits on every other F1 26 race.")
        return 0
    if args.cmd == "evaluate":
        data = json.loads(dataset_path().read_text(encoding="utf-8"))
        for target in TARGETS:
            print(target)
            for cand, r in evaluate(data, target).items():
                print(
                    f"  {cand:<28} n={r['n']:>2} (v2 fallback {r['n_fallback_v2']})  MAE {r['mae_ms']}  "
                    f"median |e| {r['median_abs_ms']}  bias {r['bias_ms']}"
                )
        return 0
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    if args.cmd == "dataset":
        from telemetry.race_state import set_race_start_rule

        set_race_start_rule(args.start_rule)
        jobs = build_jobs()
        rows = [r for job in jobs if job["race_index"] > 0 for r in _transitions(job)]
        races = [race_stints(job) for job in jobs]
        _write(dataset_path(), {"rows": rows, "races": races, "start_rule": args.start_rule})
        print(f"{len(rows)} transitions from {len({r['session_uid'] for r in rows})} races")
        for r in rows:
            t, b = r["truth"], r["baseline"]
            print(
                f"{r['track']:<18} in {r['in_lap']:>3} {r['code_cur']}->{r['code_new']} "
                f"truth slope {t['slope_ms']:>6.1f} (n={t['n_laps']:>2}) base {b['slope_ms']:>6.1f} "
                f"live {r['state']['slope_observed_ms'] if r['state']['slope_observed_ms'] is None else round(r['state']['slope_observed_ms'], 1)} "
                f"cur {None if r['current'] is None else round(r['current']['slope_ms'], 1)} "
                f"earlier {[round(e['slope_ms'], 1) for e in r['earlier_stints']]} | "
                f"wear truth {None if t['wear_rate_pct'] is None else round(t['wear_rate_pct'], 2)} base {b['wear_rate_pct']:.2f}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
