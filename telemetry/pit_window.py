"""
PHASE 6 — uncertainty-aware pit windows.

The simulator prices every pit plan. Instead of boxing whenever stopping this
lap is the cheapest plan (often by a fraction of a second), the engineer:

1. builds the cost curve: best total race time for every first-stop lap
   p = L+1 .. T-MIN_STINT_LAPS, plus "no further stop";
2. calls the pit window every lap whose cost is within the timing
   uncertainty of the best one: C(p) - C* <= U(|p - p*|). Target = p*;
3. says "box this lap" only when
   - mandatory: no later stop lap is feasible and the race cannot be
     finished without a stop (two-compound rule), or
   - strategic: the predicted cost of not boxing now, D = min over every
     option that stays out this lap (any later stop lap, or no stop) of
     C(o) - C(L+1), exceeds the box threshold. All later laps are compared,
     not just the next one.

Nothing is chosen by hand. ``pit_window_study`` replays stored F1 26 races
(earlier races only) and prices the same options with the tyre behaviour the
race then showed:
- U(k) = median absolute error of a predicted cost difference between two
  stop laps k apart: laps inside the window are not distinguishable from the
  target by the model's typical error.
- box threshold = the smallest predicted D at which the observed D was
  positive on average (isotonic regression of observed on predicted D):
  below it, history says staying out was at least as good.
Rejected alternatives (replay evidence in pit_window_study): testing every
later option against a quantile of its own error (far-off options are so
uncertain the engineer never boxed), and a quantile of the D error (its
spread comes from laps where staying out was clearly right). Without a
calibration the engineer falls back to the old rule (box when stopping now
is the cheapest plan) and says so.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np

logger = logging.getLogger("telemetry.pit_window")

NO_STOP = "none"
DEFAULT_BOX_VS_STAY_MARGIN_MS = 500.0
# k buckets (laps between the two stop laps); the last one is open-ended.
K_EDGES: tuple[int, ...] = (1, 2, 3, 4, 6, 9, 13, 20)
MIN_BUCKET_SAMPLES = 20


def bucket(k: int) -> int:
    """Index of the k bucket: [1], [2], [3], [4-5], [6-8], [9-12], [13-19], [20+]."""
    k = max(1, int(k))
    idx = 0
    for i, edge in enumerate(K_EDGES):
        if k >= edge:
            idx = i
    return idx


def _plan_timing_cost(p: Any) -> float:
    fn = getattr(p, "timing_total_ms", None)
    if callable(fn):
        return float(fn())
    return float(p.total_ms) - float(getattr(p, "cap_penalty_ms", 0.0) or 0.0)


def cost_curve(plans: Sequence[Any]) -> dict[Any, float]:
    """Best plan cost per first-stop lap (and NO_STOP). ``plans`` are strategy_sim.Plan objects."""
    curve: dict[Any, float] = {}
    for p in plans:
        key = p.stops[0][0] if p.stops else NO_STOP
        cost = _plan_timing_cost(p)
        if key not in curve or cost < curve[key]:
            curve[key] = cost
    return curve


@dataclass
class Calibration:
    """Window band U(k) per k bucket and the box threshold, in ms.

    ``u_ms[i]`` is None when the bucket had too few samples.
    ``box_threshold_ms`` is the predicted cost of staying out above which the
    historically observed cost was positive on average (isotonic fit).
    """

    u_ms: list[Optional[float]]
    n: list[int]
    box_threshold_ms: Optional[float] = None
    n_delay: int = 0
    n_delay_positive: int = 0
    isotonic: list[list[float]] = field(default_factory=list)
    train_session_uids: list[str] = field(default_factory=list)
    version: Optional[str] = None
    # Degradation model whose predictions the threshold was fitted on (phase5_v2 / ns1).
    engineer_model: Optional[str] = None

    def u(self, k: int) -> float:
        """Uncertainty for a k-lap timing difference; an empty bucket borrows the nearest smaller one."""
        i = bucket(k)
        while i >= 0:
            if self.u_ms[i] is not None:
                return float(self.u_ms[i])
            i -= 1
        return 0.0

    def to_json(self) -> dict[str, Any]:
        return {**asdict(self), "k_edges": list(K_EDGES)}

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> "Calibration":
        return cls(
            u_ms=[None if v is None else float(v) for v in raw["u_ms"]],
            n=[int(v) for v in raw["n"]],
            box_threshold_ms=None if raw.get("box_threshold_ms") is None else float(raw["box_threshold_ms"]),
            n_delay=int(raw.get("n_delay") or 0),
            n_delay_positive=int(raw.get("n_delay_positive") or 0),
            isotonic=[list(map(float, p)) for p in raw.get("isotonic") or []],
            train_session_uids=list(raw.get("train_session_uids") or []),
            version=raw.get("version"),
            engineer_model=raw.get("engineer_model"),
        )


def isotonic(x: Sequence[float], y: Sequence[float]) -> tuple[np.ndarray, np.ndarray]:
    """Non-decreasing least-squares fit of y on x (pool adjacent violators). Returns (x sorted, fitted y)."""
    order = np.argsort(np.asarray(x, dtype=float), kind="stable")
    xs = np.asarray(x, dtype=float)[order]
    ys = np.asarray(y, dtype=float)[order]
    blocks: list[list[float]] = []  # [sum, count]
    for v in ys:
        blocks.append([float(v), 1.0])
        while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] > blocks[-1][0] / blocks[-1][1]:
            s, c = blocks.pop()
            blocks[-1][0] += s
            blocks[-1][1] += c
    fit = np.concatenate([np.full(int(c), s / c) for s, c in blocks])
    return xs, fit


def box_threshold(pred: Sequence[float], observed: Sequence[float]) -> Optional[float]:
    """Smallest predicted cost of staying out where the isotonic fit of the observed cost is > 0.

    None when no prediction ever led to a positive observed cost on average.
    """
    if not len(pred):
        return None
    xs, fit = isotonic(pred, observed)
    pos = np.nonzero(fit > 0)[0]
    if not len(pos):
        return None
    i = int(pos[0])
    if i == 0:
        return float(xs[0])
    # Midway between the last prediction that was wrong on average and the first that was right.
    return float((xs[i - 1] + xs[i]) / 2.0)


def fit_calibration(
    timing_errors: Sequence[tuple[int, float]],
    delay_pairs: Sequence[tuple[float, float]],
    train_uids: Sequence[str] = (),
) -> Calibration:
    """``timing_errors``: (k, predicted - observed cost difference of two stop laps k apart), ms.
    ``delay_pairs``: (predicted, observed) cost of not boxing now (``delay_cost``), ms.

    U(k) = median absolute error in bucket(k) (the typical error of a k-lap
    comparison), non-decreasing in k. The box threshold needs at least
    MIN_BUCKET_SAMPLES laps where staying out was predicted to cost time.
    """
    by: dict[int, list[float]] = {i: [] for i in range(len(K_EDGES))}
    for k, e in timing_errors:
        by[bucket(k)].append(abs(float(e)))
    u: list[Optional[float]] = []
    n: list[int] = []
    running = 0.0
    for i in range(len(K_EDGES)):
        xs = by[i]
        n.append(len(xs))
        if len(xs) < MIN_BUCKET_SAMPLES:
            u.append(None)
            continue
        running = max(running, float(np.median(xs)))
        u.append(running)
    pred = [p for p, _ in delay_pairs]
    obs = [o for _, o in delay_pairs]
    n_pos = sum(1 for p in pred if p > 0)
    threshold = box_threshold(pred, obs) if n_pos >= MIN_BUCKET_SAMPLES else None
    iso: list[list[float]] = []
    if pred:
        xs, fit = isotonic(pred, obs)
        keep = [i for i in range(len(xs)) if i == 0 or i == len(xs) - 1 or fit[i] != fit[i - 1]]
        iso = [[round(float(xs[i]), 1), round(float(fit[i]), 1)] for i in keep]
    return Calibration(
        u_ms=u,
        n=n,
        box_threshold_ms=threshold,
        n_delay=len(delay_pairs),
        n_delay_positive=n_pos,
        isotonic=iso,
        train_session_uids=sorted(train_uids),
    )


def delay_cost(curve: dict[Any, float], lap: int) -> Optional[tuple[Any, float]]:
    """(cheapest option that stays out this lap, its cost minus boxing now); None if either side is missing."""
    now = lap + 1
    if now not in curve:
        return None
    later = [o for o in curve if o != now]
    if not later:
        return None
    best = min(later, key=lambda o: curve[o])
    return best, curve[best] - curve[now]


def decide(
    curve: dict[Any, float],
    lap: int,
    total_laps: int,
    calibration: Optional[Calibration],
    previous_call: Optional[str] = None,
    *,
    box_now_vs_stay_ms: Optional[float] = None,
    box_margin_ms: float = DEFAULT_BOX_VS_STAY_MARGIN_MS,
) -> dict[str, Any]:
    """Pit window and the call at the end of ``lap``.

    ``curve`` only holds feasible options, so a missing NO_STOP means the race
    cannot be finished without another stop.

    ``previous_call`` is last lap's window call (BOX / STAY_OUT). Once BOX has
    fired, it is held while staying out is still predicted to cost time, so a
    0.1 s jitter around the threshold cannot retract the call.
    """
    now = lap + 1
    threshold = None if calibration is None else calibration.box_threshold_ms
    out: dict[str, Any] = {
        "calibrated": threshold is not None,
        "calibration_version": None if calibration is None else calibration.version,
        "box_threshold_ms": 0.0 if threshold is None else threshold,
        "box_threshold_source": "calibrated" if threshold is not None else "uncalibrated: box when cheapest",
    }
    if not curve:
        out.update(call="STAY_OUT", reason="no_feasible_plan", window=None, target_lap=None)
        return out
    best_key = min(curve, key=lambda k: curve[k])
    best = curve[best_key]
    stop_laps = sorted(k for k in curve if k != NO_STOP)
    no_stop_ok = NO_STOP in curve

    def u(k: int) -> float:
        return 0.0 if calibration is None else calibration.u(k)

    def gap_laps(a: Any, b: Any) -> int:
        a = total_laps if a == NO_STOP else int(a)
        b = total_laps if b == NO_STOP else int(b)
        return abs(a - b)

    window = [p for p in stop_laps if curve[p] - best <= u(gap_laps(p, best_key))]
    no_stop_competitive = no_stop_ok and curve[NO_STOP] - best <= u(gap_laps(NO_STOP, best_key))
    out.update(
        target_lap=None if best_key == NO_STOP else int(best_key),
        best_is_no_stop=best_key == NO_STOP,
        window=None if not window else {"first_lap": window[0], "last_lap": window[-1], "laps": window},
        no_stop_competitive=bool(no_stop_competitive),
        mandatory_stop=not no_stop_ok,
        last_feasible_stop_lap=stop_laps[-1] if stop_laps else None,
    )

    if now not in curve:
        out.update(call="STAY_OUT", reason="cannot_stop_this_lap")
        return out
    dc = delay_cost(curve, lap)
    if dc is None:
        out.update(call="BOX", reason="mandatory" if not no_stop_ok else "only_option")
        return out
    option, cost = dc
    out.update(delay_cost_ms=cost, best_delay_option=option if option == NO_STOP else int(option))
    w = out.get("window")
    in_window = (
        isinstance(w, dict)
        and w.get("first_lap") is not None
        and w.get("last_lap") is not None
        and int(w["first_lap"]) <= now <= int(w["last_lap"])
    )
    margin = float(box_margin_ms)
    if in_window and box_now_vs_stay_ms is not None:
        out["box_now_vs_stay_ms"] = box_now_vs_stay_ms
        out["box_margin_ms"] = margin
        if box_now_vs_stay_ms < -margin:
            out.update(call="BOX", reason="box_now_cheaper")
        elif box_now_vs_stay_ms > margin:
            out.update(call="STAY_OUT", reason="in_or_before_window")
        elif previous_call == "BOX":
            out.update(call="BOX", reason="window_hysteresis")
        else:
            out.update(call="STAY_OUT", reason="window_hysteresis")
        return out
    if cost > out["box_threshold_ms"]:
        out.update(call="BOX", reason="window_closing")
    elif previous_call == "BOX" and cost > 0:
        out.update(call="BOX", reason="window_closing")
    elif box_now_vs_stay_ms is not None and calibration is None and box_now_vs_stay_ms < -margin:
        out.update(call="BOX", reason="box_now_cheaper")
    else:
        out.update(call="STAY_OUT", reason="no_stop" if best_key == NO_STOP else "in_or_before_window")
    return out


def callout(window_decision: Optional[dict[str, Any]], *, box_reason: Optional[str] = None) -> Optional[str]:
    """Short radio line, e.g. "Pit window laps 30-35. Target lap 33. Stay out."."""
    d = window_decision
    if not d:
        return None
    if d.get("call") == "BOX":
        if (box_reason or d.get("reason")) == "mandatory":
            return "Box, box. Last lap for the mandatory stop."
        if d.get("reason") == "box_now_cheaper":
            ms = d.get("box_now_vs_stay_ms")
            if ms is not None:
                return f"Box this lap. Stopping now is cheaper by {abs(float(ms)) / 1000.0:.1f} s."
            return "Box this lap. Stopping now is cheaper."
        return "Box, box. Pit window closing."
    if d.get("best_is_no_stop"):
        return "No stop needed. Stay out."
    w = d.get("window")
    if not w:
        return "Stay out."
    rng = f"lap {w['first_lap']}" if w["first_lap"] == w["last_lap"] else f"laps {w['first_lap']}-{w['last_lap']}"
    target = f" Box on lap {d['target_lap']}." if d.get("target_lap") is not None else ""
    return f"Pit window {rng}.{target} Stay out."


# --------------------------------------------------------------------------- storage


def models_dir() -> Path:
    from telemetry.strategy_model import find_backend_dir

    return find_backend_dir() / "models" / "phase6" / "pit_window"


def load_active(directory: Optional[Path] = None) -> Optional[Calibration]:
    """The promoted calibration, or None (engineer then uses the uncalibrated fallback)."""
    d = directory or models_dir()
    active = d / "active.json"
    if not active.exists():
        return None
    version = json.loads(active.read_text(encoding="utf-8")).get("active")
    if not version:
        return None
    path = d / version / "calibration.json"
    if not path.exists():
        logger.warning("active pit-window version %s has no calibration.json", version)
        return None
    cal = Calibration.from_json(json.loads(path.read_text(encoding="utf-8")))
    cal.version = version
    return cal


def load_for_model(engineer_model: Optional[str], directory: Optional[Path] = None) -> Optional[Calibration]:
    """Calibration fitted on the same degradation model the engineer is about to run.

    The promoted file is used when it matches. Otherwise a version folder whose
    ``engineer_model`` equals ``engineer_model`` is returned (latest name wins).
    A mismatch is not patched with the active file: that would box against a
    threshold fitted on different predictions. None → uncalibrated fallback.
    """
    d = directory or models_dir()
    active = load_active(d)
    if engineer_model is None:
        return active
    if active is not None and active.engineer_model in (None, engineer_model):
        return active
    matches: list[Calibration] = []
    for path in sorted(d.glob("*/calibration.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if raw.get("engineer_model") != engineer_model:
            continue
        cal = Calibration.from_json(raw)
        cal.version = path.parent.name
        matches.append(cal)
    return matches[-1] if matches else None
