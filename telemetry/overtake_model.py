"""
How often a faster car passes the car in front, per lap, measured on the recorded races.

Used by ``red_flag_strategy`` to turn a pace advantage into positions after a restart.

Data: ``opponent_lap`` (lap times, position and line-crossing time of every car) in the sessions
that have it. A pair is two neighbouring cars at the end of lap n with the gap under
``CLOSE_GAP_S``, neither stopping on laps n or n+1, no safety car on those laps. The pace
advantage is the lap time of the car in front minus the car behind on lap n+1 (positive: the car
behind is faster); the outcome is whether the two swapped by the end of lap n+1.

On the first four recorded races (2,534 pairs) the car behind passed in:
    advantage under 0.2 s   ~0 %       0.2-0.4 s   15 %       0.4-0.7 s   42 %       over 0.7 s   ~98 %
and, when it started more than 1 s behind, practically never. ``OvertakeModel.p`` is a logistic
fitted to the close pairs.

CLI (from the Backend directory)::

    python -m telemetry.overtake_model          # fits and saves models/red_flag/overtake.json
"""
from __future__ import annotations

import argparse
import json
import logging
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional, Sequence

logger = logging.getLogger("telemetry.overtake_model")

VERSION = "ovt_v1"
CLOSE_GAP_S = 1.0
MAX_GAP_S = 3.0
SC_MARGIN_S = 130.0
MIN_PAIRS = 100

from telemetry.lap_builder import find_backend_dir

BACKEND_DIR = find_backend_dir()
MODEL_DIR = BACKEND_DIR / "models" / "red_flag"
MODEL_FILE = "overtake.json"


@dataclass(frozen=True)
class OvertakeModel:
    """P(pass in a lap) = logistic(intercept + slope * pace advantage in seconds), if within ``close_gap_s``."""

    intercept: float = -5.5  # the fit on the first four recorded races (see ``main``)
    slope: float = 10.3
    close_gap_s: float = CLOSE_GAP_S
    n_pairs: int = 0
    n_passes: int = 0
    version: str = VERSION
    fitted: bool = False

    def p(self, advantage_s: float, gap_s: float) -> float:
        """Probability that the car behind (``gap_s`` back, ``advantage_s`` per lap faster) passes in a lap."""
        if gap_s >= self.close_gap_s:
            return 0.0
        z = self.intercept + self.slope * float(advantage_s)
        if z < -40.0:
            return 0.0
        return 1.0 / (1.0 + math.exp(-z))


DEFAULT = OvertakeModel()


def load(path: Optional[Path] = None) -> OvertakeModel:
    """The saved fit, or the default constants when none was saved."""
    path = path or MODEL_DIR / MODEL_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return OvertakeModel(
            intercept=float(raw["intercept"]),
            slope=float(raw["slope"]),
            close_gap_s=float(raw.get("close_gap_s", CLOSE_GAP_S)),
            n_pairs=int(raw.get("n_pairs", 0)),
            n_passes=int(raw.get("n_passes", 0)),
            version=str(raw.get("version", VERSION)),
            fitted=True,
        )
    except (OSError, ValueError, KeyError, TypeError):
        return DEFAULT


def fit(pairs: Sequence[tuple[float, float, bool]]) -> OvertakeModel:
    """Logistic fit on the close pairs ``(advantage_s, gap_s, passed)``."""
    import numpy as np
    from sklearn.linear_model import LogisticRegression

    close = [(d, bool(p)) for d, g, p in pairs if 0.0 < g < CLOSE_GAP_S]
    y = np.array([p for _, p in close], dtype=int)
    if len(close) < MIN_PAIRS or y.min() == y.max():
        return DEFAULT
    X = np.array([[d] for d, _ in close], dtype=float)
    clf = LogisticRegression(C=100.0, max_iter=1000).fit(X, y)
    return OvertakeModel(
        intercept=float(clf.intercept_[0]),
        slope=float(clf.coef_[0][0]),
        n_pairs=len(close),
        n_passes=int(y.sum()),
        fitted=True,
    )


def save(model: OvertakeModel, path: Optional[Path] = None) -> Path:
    path = path or MODEL_DIR / MODEL_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {k: v for k, v in asdict(model).items() if k != "fitted"}
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def collect_pairs() -> list[tuple[float, float, bool]]:
    """``(advantage_s, gap_s, passed)`` for every usable pair of neighbours in the recorded races."""
    from telemetry.lap_builder import connect
    from telemetry.opponent_telemetry import load_opponent_laps
    from telemetry.sc_pit_loss import periods_from_conditions

    conn = connect()
    pairs: list[tuple[float, float, bool]] = []
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT session_uid FROM opponent_lap")
            uids = [r[0] for r in cur.fetchall()]
        for uid in uids:
            laps = load_opponent_laps(conn, int(uid))
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT session_time, safety_car_status FROM session_condition WHERE session_uid = %s ORDER BY session_time",
                    (int(uid),),
                )
                periods = periods_from_conditions(cur.fetchall())
            pairs.extend(pairs_from_laps(laps, periods))
    finally:
        conn.close()
    return pairs


def pairs_from_laps(
    laps: Sequence[dict[str, Any]], periods: Sequence[tuple[float, float, str]]
) -> list[tuple[float, float, bool]]:
    """Pairs of one session (see the module doc)."""
    import numpy as np

    by = {(int(r["vehicle_idx"]), int(r["lap_number"])): r for r in laps}
    by_lap: dict[int, list[dict[str, Any]]] = {}
    for r in laps:
        if r.get("position_end") and r.get("session_time_end") is not None:
            by_lap.setdefault(int(r["lap_number"]), []).append(r)

    def under_period(lap: int) -> bool:
        times = [float(r["session_time_end"]) for r in by_lap.get(lap, [])]
        if not times:
            return True
        t = float(np.median(times))
        return any(a - SC_MARGIN_S <= t <= b + SC_MARGIN_S for a, b, _ in periods)

    out: list[tuple[float, float, bool]] = []
    for lap, rows in by_lap.items():
        if lap + 1 not in by_lap or lap < 3 or under_period(lap) or under_period(lap + 1):
            continue
        rows = sorted(rows, key=lambda r: int(r["position_end"]))
        for front, back in zip(rows, rows[1:]):
            gap = float(back["session_time_end"]) - float(front["session_time_end"])
            if not (0.0 < gap < MAX_GAP_S):
                continue
            f1 = by.get((int(front["vehicle_idx"]), lap + 1))
            b1 = by.get((int(back["vehicle_idx"]), lap + 1))
            if not f1 or not b1 or any(r.get("pitted") != 0 for r in (front, back, f1, b1)):
                continue
            if not f1.get("lap_time_ms") or not b1.get("lap_time_ms"):
                continue
            if f1.get("position_end") is None or b1.get("position_end") is None:
                continue
            advantage = (float(f1["lap_time_ms"]) - float(b1["lap_time_ms"])) / 1000.0
            out.append((advantage, gap, int(b1["position_end"]) < int(f1["position_end"])))
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Fit the per-lap overtaking probability on the recorded races")
    p.add_argument("--no-save", action="store_true")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    pairs = collect_pairs()
    model = fit(pairs)
    print(f"pairs {len(pairs)}, close pairs {model.n_pairs}, passes {model.n_passes}, fitted {model.fitted}")
    print(f"P(pass) = logistic({model.intercept:.2f} + {model.slope:.2f} * advantage_s)  within {model.close_gap_s:.1f} s")
    for adv in (0.1, 0.3, 0.5, 0.7, 1.0):
        print(f"  advantage {adv:.1f} s -> {model.p(adv, 0.5):.2f}")
    if model.fitted and not args.no_save:
        print("saved", save(model))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
