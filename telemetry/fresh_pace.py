"""
PHASE 6 item 4 — learned fresh-tyre pace (fp1).

CLI (from the Backend directory)::

    python -m telemetry.fresh_pace diagnose     # warm-up, traffic, temperature effects on stint pace
    python -m telemetry.fresh_pace evaluate     # candidates, chronological and leave-one-race-out
    python -m telemetry.fresh_pace write        # fp1 fitted on every F1 26 race (not active)

The simulator prices a new set from the current one (strategy_sim.new_stint_model)::

    fresh_same = anchor - slope * anchor_age        current set extrapolated to age 0
    fresh(c)   = fresh_same - gain(cur -> c)
    phase5_v2:   gain = COMPOUND_STEP_MS * (softness(c) - softness(cur))     (assumed 300 ms/step)

The target is the new stint's fuel-corrected OLS intercept as the race then
showed it, per dry stint transition of the next_stint dataset (decision lap =
in-lap - 1, priors from earlier races only). The observed gain mixes the
compound difference with what changes between two stints: track evolution and
the fuel-model error over the laps run (both grow with the laps on the old set
and cannot be told apart), plus the error of the age-0 reference itself.
Same-compound transitions measure the non-compound part, so

    fp1:  fresh(c) = ref - [a + g(soft_c) - g(soft_cur)],   g(s) = b*s + d_s

  ref  ``ols``: intercept of the current stint's own clean laps <= L (falls
       back to the whole phase5_v2 rule until MIN_TRUTH_LAPS clean laps);
       ``state``: phase5_v2's fresh_same (extrapolated with the blended slope)
  a    offset of every new set
  b    step per softness unit
  d_s  per-compound deviation from the line, partially pooled to 0 with the
       variance ratio maximising the marginal likelihood (empirical Bayes)

Estimation: Huber IRLS (k = 1.345, scale = MAD), because two transitions of
the 24 are >1.5 s off and dominate a least-squares fit; ``ls`` is kept as a
candidate.

Evidence rules (fitted on the training races only):
  - a and b need transitions from >= MIN_RACES races (b: with a compound
    change), otherwise a = 0 / b = 300 (labelled);
  - the whole model is used only if leave-one-race-out *within the training
    races* predicts fresh pace better than phase5_v2; otherwise it returns
    the phase5_v2 value (``source`` says which);
  - softness outside the trained range is clipped and the excess priced with
    the assumed 300 ms/step (no extrapolation of a learned value).
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any, Optional, Sequence

import numpy as np

logger = logging.getLogger("telemetry.fresh_pace")

FP_VERSION = "fp1"
MIN_RACES = 3
HUBER_K = 1.345
DRS_GAP_MS = 1000.0  # the game's DRS detection window
EB_GRID = tuple(float(v) for v in np.logspace(-2, 4, 61))


def _step_ms() -> float:
    from telemetry.strategy_sim import COMPOUND_STEP_MS

    return COMPOUND_STEP_MS


def transition(row: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Inputs and observed new-stint intercept of one next_stint dataset row."""
    from telemetry.strategy_model import softness

    s_cur, s_new = softness(row["code_cur"]), softness(row["code_new"])
    if s_cur is None or s_new is None:
        return None
    cur = row.get("current") or {}
    return {
        "session_uid": row["session_uid"],
        "race_index": row["race_index"],
        "track": row["track"],
        "in_lap": row["in_lap"],
        "s_cur": float(s_cur),
        "s_new": float(s_new),
        "laps_on_set": float(row["state"]["tyre_age"]) + 1.0,
        "fresh_same_ms": row["baseline"]["fresh_ms"] + _step_ms() * (s_new - s_cur),
        "fresh_ols_ms": cur.get("intercept_ms"),
        "fresh_obs_ms": row["truth"]["intercept_ms"],
    }


def v2_fresh_ms(fresh_same: float, soft_cur: Optional[float], soft_new: Optional[float]) -> float:
    if soft_cur is None or soft_new is None:
        return fresh_same
    return fresh_same - _step_ms() * (soft_new - soft_cur)


# --------------------------------------------------------------------------- model


@dataclass
class FreshPaceModel:
    reference: str
    estimator: str
    offset_ms: float
    step_ms: float
    deviation_ms: dict[str, float]
    soft_range: list[float]
    n_transitions: int
    n_races: int
    offset_source: str
    step_source: str
    pooling_lambda: Optional[float]
    use_learned: bool
    inner_mae_ms: Optional[float] = None
    inner_mae_v2_ms: Optional[float] = None  # same reference, assumed 300 ms/step
    train_session_uids: list[str] = field(default_factory=list)
    version: str = FP_VERSION

    def g(self, soft: float) -> float:
        lo, hi = self.soft_range
        s = min(max(soft, lo), hi)
        return self.step_ms * s + self.deviation_ms.get(f"{s:g}", 0.0) + _step_ms() * (soft - s)

    def gain_ms(self, soft_cur: float, soft_new: float) -> float:
        return self.offset_ms + self.g(soft_new) - self.g(soft_cur)

    def fresh(
        self, fresh_same: float, fresh_ols: Optional[float], soft_cur: Optional[float], soft_new: Optional[float]
    ) -> tuple[float, str]:
        """(fresh pace of a new set of ``soft_new``, source label)."""
        ref = fresh_ols if self.reference == "ols" else fresh_same
        if ref is None or soft_cur is None or soft_new is None:
            return v2_fresh_ms(fresh_same, soft_cur, soft_new), "phase5_v2 (too few clean laps on this set)"
        if not self.use_learned:
            label = "phase5_v2" if self.reference == "state" else f"{self.version} reference, assumed 300 ms/step"
            return ref - _step_ms() * (soft_new - soft_cur), label
        return ref - self.gain_ms(soft_cur, soft_new), f"{self.version} learned"

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "FreshPaceModel":
        return cls(**d)


def _eb_lambda(X: np.ndarray, Z: np.ndarray, y: np.ndarray) -> Optional[float]:
    """Penalty sigma^2/tau^2 on the deviations maximising the marginal likelihood (None = no deviations)."""
    n = len(y)

    def loglik(V: np.ndarray) -> float:
        Vi = np.linalg.inv(V)
        beta = np.linalg.lstsq(X.T @ Vi @ X, X.T @ Vi @ y, rcond=None)[0]
        r = y - X @ beta
        s2 = float(r @ Vi @ r) / n
        return -0.5 * (n * np.log(max(s2, 1e-9)) + np.linalg.slogdet(V)[1])

    best, best_ll = None, loglik(np.eye(n))
    for lam in EB_GRID:
        ll = loglik(np.eye(n) + Z @ Z.T / lam)
        if ll > best_ll + 1e-9:
            best, best_ll = lam, ll
    return best


def _solve(A: np.ndarray, y: np.ndarray, P: np.ndarray, estimator: str) -> np.ndarray:
    w = np.ones(len(y))
    sol = np.linalg.lstsq(A.T @ A + P, A.T @ y, rcond=None)[0]
    if estimator == "ls":
        return sol
    for _ in range(50):
        r = y - A @ sol
        scale = 1.4826 * float(np.median(np.abs(r - np.median(r)))) or 1.0
        u = np.abs(r) / (HUBER_K * scale)
        w = np.where(u <= 1, 1.0, 1.0 / np.maximum(u, 1e-12))
        new = np.linalg.lstsq(A.T @ (A * w[:, None]) + P, A.T @ (w * y), rcond=None)[0]
        if np.allclose(new, sol, atol=1e-6):
            return new
        sol = new
    return sol


def _fit(rows, reference, estimator, offset, step, pooled) -> FreshPaceModel:
    races = {r["session_uid"] for r in rows}
    change_races = {r["session_uid"] for r in rows if r["s_new"] != r["s_cur"]}
    use_a = offset and len(races) >= MIN_RACES
    use_b = step and len(change_races) >= MIN_RACES
    softs = sorted({r["s_cur"] for r in rows} | {r["s_new"] for r in rows})
    ref = np.asarray([r["fresh_ols_ms"] if reference == "ols" else r["fresh_same_ms"] for r in rows], dtype=float)
    y = ref - np.asarray([r["fresh_obs_ms"] for r in rows], dtype=float)  # gain
    ds = np.asarray([r["s_new"] - r["s_cur"] for r in rows], dtype=float)
    if not use_b:
        y = y - _step_ms() * ds
    cols = ([np.ones(len(rows))] if use_a else []) + ([ds] if use_b else [])
    a, b, dev, lam = 0.0, _step_ms(), {}, None
    if cols:
        X = np.column_stack(cols)
        Z = np.asarray([[(r["s_new"] == s) - (r["s_cur"] == s) for s in softs] for r in rows], dtype=float)
        if pooled and use_b and len(softs) > 2:
            lam = _eb_lambda(X, Z, y)
        if lam is None:
            beta, d = _solve(X, y, np.zeros((X.shape[1], X.shape[1])), estimator), np.zeros(len(softs))
        else:
            A = np.column_stack([X, Z])
            P = np.diag([0.0] * X.shape[1] + [lam] * Z.shape[1])
            sol = _solve(A, y, P, estimator)
            beta, d = sol[: X.shape[1]], sol[X.shape[1]:]
            # deviations are defined up to a line in s; keep them orthogonal to b*s
            sv = np.asarray(softs)
            d = d - np.mean(d) - np.polyfit(sv, d, 1)[0] * (sv - sv.mean())
        i = 0
        if use_a:
            a, i = float(beta[0]), 1
        if use_b:
            b = float(beta[i])
        if lam is not None:
            dev = {f"{s:g}": float(v) for s, v in zip(softs, d)}
    return FreshPaceModel(
        reference=reference,
        estimator=estimator,
        offset_ms=a,
        step_ms=b,
        deviation_ms=dev,
        soft_range=[softs[0], softs[-1]] if softs else [0.0, 0.0],
        n_transitions=len(rows),
        n_races=len(races),
        offset_source="learned" if use_a else "assumed 0 (too few races)",
        step_source="learned" if use_b else "assumed 300 ms/step (too few compound changes)",
        pooling_lambda=lam,
        use_learned=bool(use_a or use_b),
        train_session_uids=sorted(races),
    )


def _abs_err(m: FreshPaceModel, rows) -> list[float]:
    return [abs(m.fresh(t["fresh_same_ms"], t["fresh_ols_ms"], t["s_cur"], t["s_new"])[0] - t["fresh_obs_ms"]) for t in rows]


def fit_fresh_pace(
    rows: Sequence[dict[str, Any]],
    *,
    reference: str = "ols",
    estimator: str = "huber",
    offset: bool = True,
    step: bool = True,
    pooled: bool = True,
    gate: bool = True,
) -> FreshPaceModel:
    """fp1 from transitions of earlier / other races (output of ``transition``)."""
    rows = [r for r in rows if r is not None and (reference != "ols" or r["fresh_ols_ms"] is not None)]
    model = _fit(rows, reference, estimator, offset, step, pooled)
    if not gate or not model.use_learned:
        return model
    # Learned offset/step only if, on the training races alone, they beat the same reference
    # with the assumed 300 ms/step (leave-one-race-out).
    races = sorted({r["session_uid"] for r in rows})
    assumed = _fit(rows, reference, estimator, False, False, False)
    err = []
    for uid in races:
        test = [r for r in rows if r["session_uid"] == uid]
        inner = _fit([r for r in rows if r["session_uid"] != uid], reference, estimator, offset, step, pooled)
        err.extend(_abs_err(inner, test))
    model.inner_mae_ms = float(np.mean(err))
    model.inner_mae_v2_ms = float(np.mean(_abs_err(assumed, rows)))
    model.use_learned = model.inner_mae_ms < model.inner_mae_v2_ms
    return model


CANDIDATES: dict[str, dict[str, Any]] = {
    "v2": {"reference": "state", "offset": False, "step": False, "pooled": False, "gate": False},
    "state+ls": {"reference": "state", "estimator": "ls", "gate": False},
    "state+huber": {"reference": "state", "estimator": "huber", "gate": False},
    "ols_ref_300": {"reference": "ols", "offset": False, "step": False, "pooled": False, "gate": False},
    "ols+ls": {"reference": "ols", "estimator": "ls", "gate": False},
    "ols+huber": {"reference": "ols", "estimator": "huber", "gate": False},
    "ols+huber+gate": {"reference": "ols", "estimator": "huber", "gate": True},
}
# Fresh-pace variants carried into the strategy replay: the reference change alone (= the gated
# model whenever the gate rejects the learned step) and the learned offset + step without the gate.
REPLAY_VARIANTS: dict[str, str] = {"fpr": "ols_ref_300", "fpl": "ols+huber"}
FP_CANDIDATE = "ols+huber+gate"


def evaluate(trans: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Fresh-pace error (predicted - observed new-stint intercept) per candidate: chronological
    (earlier races only) and leave-one-race-out, both grouped by race."""
    out: dict[str, Any] = {}
    for name, kw in CANDIDATES.items():
        res = {}
        for scheme in ("chronological", "leave_one_race_out"):
            errs, fallback, learned = [], 0, 0
            for t in trans:
                if scheme == "chronological":
                    train = [r for r in trans if r["race_index"] < t["race_index"]]
                else:
                    train = [r for r in trans if r["session_uid"] != t["session_uid"]]
                m = fit_fresh_pace(train, **kw)
                pred, src = m.fresh(t["fresh_same_ms"], t["fresh_ols_ms"], t["s_cur"], t["s_new"])
                fallback += src.startswith("phase5_v2") and name != "v2"
                learned += src.endswith("learned")
                errs.append(pred - t["fresh_obs_ms"])
            e = np.asarray(errs)
            res[scheme] = {
                "n": len(e),
                "n_fallback_v2": fallback,
                "n_learned_used": learned,
                "mae_ms": round(float(np.mean(np.abs(e))), 1),
                "median_abs_ms": round(float(np.median(np.abs(e))), 1),
                "bias_ms": round(float(np.mean(e)), 1),
                "errors_ms": [round(float(v), 1) for v in e],
            }
        out[name] = res
    return out


def bootstrap_step(trans: Sequence[dict[str, Any]], n: int = 2000, seed: int = 0, **kw) -> dict[str, Any]:
    """Race-level bootstrap of the offset and the step (uncertainty, not a test)."""
    rng = np.random.default_rng(seed)
    by_race = defaultdict(list)
    for t in trans:
        by_race[t["session_uid"]].append(t)
    uids = sorted(by_race)
    a, b = [], []
    for _ in range(n):
        rows = [t for u in rng.choice(uids, len(uids)) for t in by_race[u]]
        m = fit_fresh_pace(rows, gate=False, **kw)
        a.append(m.offset_ms)
        b.append(m.step_ms)
    q = lambda v: [round(float(x), 0) for x in np.quantile(v, [0.05, 0.5, 0.95])]  # noqa: E731
    return {"offset_ms_5_50_95": q(a), "step_ms_5_50_95": q(b), "n_boot": n}


# --------------------------------------------------------------------------- diagnostics


def diagnose() -> dict[str, Any]:
    """Residual structure of completed dry stints (player car, every F1 26 race):
    warm-up (first clean laps vs a fit on the later ones), traffic (gap to the car ahead
    inside the DRS window), and the track-temperature change between consecutive stints."""
    from telemetry.next_stint import MIN_TRUTH_LAPS, build_jobs
    from telemetry.strategy_model import clean_stint_laps, corrected_time_ms
    from telemetry.strategy_sim import DRY_CODES

    warm: dict[int, list[float]] = defaultdict(list)
    traffic: dict[str, list[float]] = {"in_drs_window": [], "free_air": []}
    temp_change: list[float] = []
    for job in build_jobs():
        hist = job["hist"]
        prev_temp = None
        for sid in sorted({s.stint_id for s in hist if s.stint_id is not None}):
            laps = [s for s in hist if s.stint_id == sid]
            clean = clean_stint_laps(hist, max(laps, key=lambda s: s.lap_number))
            if not clean or clean[0].compound_at_start not in DRY_CODES:
                continue
            temps = [float(s.track_temperature) for s in clean if s.track_temperature is not None]
            if temps and prev_temp is not None:
                temp_change.append(float(np.mean(temps)) - prev_temp)
            prev_temp = float(np.mean(temps)) if temps else prev_temp
            if len(clean) < MIN_TRUTH_LAPS + 2:
                continue
            age = np.asarray([float(s.tyre_age_at_start) for s in clean])
            y = np.asarray([corrected_time_ms(s) for s in clean], dtype=float)
            late = np.polyfit(age[2:], y[2:], 1)
            for i in range(2):
                warm[i + 1].append(float(y[i] - np.polyval(late, age[i])))
            full = np.polyfit(age, y, 1)
            for s, a, v in zip(clean, age, y):
                gap = (job["extras"].get((s.session_uid, s.vehicle_idx, s.lap_number)) or {}).get("gap_front_ms")
                if gap is None or gap <= 0:
                    continue
                traffic["in_drs_window" if gap <= DRS_GAP_MS else "free_air"].append(float(v - np.polyval(full, a)))

    def summ(v: Sequence[float]) -> dict[str, Any]:
        if not v:
            return {"n": 0}
        a = np.asarray(v)
        se = float(np.std(a, ddof=1) / np.sqrt(len(a))) if len(a) > 1 else None
        return {"n": len(a), "mean": round(float(a.mean()), 1), "median": round(float(np.median(a)), 1),
                "se": None if se is None else round(se, 1)}

    return {
        "warm_up_residual_ms_vs_later_laps": {f"clean_lap_{k}": summ(v) for k, v in sorted(warm.items())},
        "traffic_residual_ms": {k: summ(v) for k, v in traffic.items()},
        "track_temp_change_between_stints_c": summ(temp_change),
    }


# --------------------------------------------------------------------------- data / storage


def models_dir():
    from telemetry.strategy_model import find_backend_dir

    return find_backend_dir() / "models" / "phase6" / "fresh_pace"


def load_transitions() -> list[dict[str, Any]]:
    from telemetry.next_stint import dataset_path

    data = json.loads(dataset_path().read_text(encoding="utf-8"))
    return [t for t in (transition(r) for r in data["rows"]) if t is not None]


def active_version(directory=None) -> Optional[str]:
    path = (directory or models_dir()) / "active.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8")).get("active")


def load_excluding(session_uid: int) -> Optional[FreshPaceModel]:
    """The promoted model refitted without ``session_uid``'s race, or None (phase5_v2 compound step)."""
    version = active_version()
    if version is None:
        return None
    if version != FP_VERSION:
        logger.warning("active fresh-pace model %s is unknown to this code; keeping phase5_v2", version)
        return None
    return fit_fresh_pace([t for t in load_transitions() if t["session_uid"] != str(session_uid)],
                          **CANDIDATES[FP_CANDIDATE])


def main(argv: Optional[Sequence[str]] = None) -> int:
    from telemetry.pit_loss import _write

    p = argparse.ArgumentParser(description="Learned fresh-tyre pace (F1 26).")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("diagnose")
    sub.add_parser("evaluate")
    w = sub.add_parser("write")
    w.add_argument("--version", default=FP_VERSION)
    pr = sub.add_parser("promote")
    pr.add_argument("version")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    if args.cmd == "diagnose":
        print(json.dumps(diagnose(), indent=2))
        return 0
    if args.cmd == "promote":
        if not (models_dir() / args.version / "evaluation.json").exists():
            raise SystemExit(f"{models_dir() / args.version} has no evaluation.json; run write first")
        _write(models_dir() / "active.json", {"active": args.version})
        print(f"active fresh-pace model: {args.version}")
        return 0
    trans = load_transitions()
    ev = evaluate(trans)
    for name, res in ev.items():
        c, l = res["chronological"], res["leave_one_race_out"]
        print(
            f"{name:<15} chrono MAE {c['mae_ms']:>6} med {c['median_abs_ms']:>6} bias {c['bias_ms']:>7} "
            f"(learned {c['n_learned_used']:>2}) | LORO MAE {l['mae_ms']:>6} med {l['median_abs_ms']:>6} "
            f"bias {l['bias_ms']:>7} (learned {l['n_learned_used']:>2})"
        )
    kw = {k: v for k, v in CANDIDATES[FP_CANDIDATE].items() if k != "gate"}
    boot = bootstrap_step(trans, **kw)
    model = fit_fresh_pace(trans, **CANDIDATES[FP_CANDIDATE])
    print("race bootstrap (90%):", boot)
    print(json.dumps({k: v for k, v in model.to_json().items() if k != "train_session_uids"}, indent=1))
    if args.cmd == "write":
        d = models_dir() / args.version
        _write(d / "model.json", model.to_json())
        _write(d / "evaluation.json", {"candidate": FP_CANDIDATE, "candidates": ev, "bootstrap": boot,
                                       "diagnostics": diagnose()})
        print(f"wrote {d} (not active; run promote)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
