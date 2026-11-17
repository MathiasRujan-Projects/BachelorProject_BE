"""
Red flag: which tyre to fit, and the chance of keeping (or improving) the position at the restart.

Under a red flag the cars come into the pit lane and the tyres are changed for free, so there is
no stop to price. What is left is the choice of compound for the laps that remain, and the
question the driver cares about: with that tyre, at my usual pace, do I get back to my place, and
maybe past it?

Method: a Monte Carlo restart, repeated ``N_SIMS`` times for every compound that may be fitted.
* The cars restart in their position order, ``START_GAP_S`` apart, with lap-1 noise (assumed).
* Each lap, every car runs its predicted lap time plus noise. The player's comes from the PHASE 5
  stint model of the compound (fresh pace, degradation, fuel, wear cliff); a rival's from its
  own recent laps with the tyre age taken out. Everybody is on fresh tyres of the compound the
  rival already runs (assumption, chosen by the user), so the rivals have no tyre advantage.
* A car cannot pass the one in front for free: it needs to start the lap within ``close_gap_s``
  and then passes with the probability measured on the recorded races (``overtake_model``), a
  function of its pace advantage. Otherwise it is held up behind.
* The answer per compound: the chance to finish at or better than the position held at the red
  flag, the chance to be better, the chance to be worse (the risk) and the expected position.

The noise of a lap is the player's own lap-to-lap spread from the recorded laps of the race
(``player_sigma_ms``), also used for the rivals.

Not modelled (the output says so in ``limits``): a rival that does not change tyres, the start
itself (a flat noise term stands in for it), damage, rain, safety car laps after the restart, how
many laps the restart is behind the safety car.
"""
from __future__ import annotations

import logging
import math
import statistics
from typing import Any, Mapping, Optional, Sequence

import numpy as np

from telemetry import overtake_model
from telemetry.next_stint import observed_current_stint
from telemetry.race_state import LapSnapshot
from telemetry.strategy_model import (
    FUEL_EFFECT_MS_PER_KG,
    WEAR_CLIFF_PCT,
    StrategyPrior,
    build_state,
    fuel_mid_ahead,
    softness,
)
from telemetry.strategy_sim import (
    CLIFF_PENALTY_MS_PER_LAP,
    _rule_ok,
    compound_label,
    engineer_stint_models,
    tyre_choice,
)
from telemetry.track_position import Car

logger = logging.getLogger("telemetry.red_flag_strategy")

RED_STRATEGY_VERSION = "red_v1"
PERIOD_RED = "red"

N_SIMS = 300
SEED = 7
START_GAP_S = 0.4
START_NOISE_S = 0.8
STUCK_GAP_S = 0.35
MAX_SWEEPS = 3
DEFAULT_SIGMA_MS = 450.0
SIGMA_RANGE_MS = (250.0, 1200.0)
MIN_RIVAL_LAPS = 2
RIVAL_LAPS_USED = 6
RIVAL_CLEAN_MARGIN = 1.07
TYRE_ADJUST_CAP_MS = 2500.0

BOX = "BOX"

LIMITS: tuple[str, ...] = (
    "every rival is assumed to fit fresh tyres of the compound it already runs",
    "overtaking probability is measured on the first four recorded races, not on red-flag restarts (one red flag recorded)",
    "the restart itself is a flat noise term, not a model of the start",
    "damage, rain and safety-car laps after the restart are not modelled",
)


def unavailable(reason: str, **extra: Any) -> dict[str, Any]:
    return {
        "available": False,
        "version": RED_STRATEGY_VERSION,
        "period": PERIOD_RED,
        "action": "STAND_BY",
        "reason": reason,
        "compound": None,
        "red": None,
        "scenarios": [],
        "positions": None,
        "assumption": True,
        "limits": list(LIMITS),
        **extra,
    }


def player_sigma_ms(history: Sequence[LapSnapshot], current: LapSnapshot) -> float:
    """Lap-to-lap spread of the player's clean recent laps (ms), clamped; a default without laps."""
    laps = sorted(
        (
            s
            for s in history
            if s.lap_number <= current.lap_number
            and s.lap_time_ms
            and not (s.is_outlap or s.is_inlap or s.pit_this_lap or s.had_safety_car)
        ),
        key=lambda s: s.lap_number,
    )[-12:]
    times = [float(s.lap_time_ms) for s in laps]
    if len(times) < 5:
        return DEFAULT_SIGMA_MS
    median = statistics.median(times)
    times = [t for t in times if t <= median * RIVAL_CLEAN_MARGIN]
    if len(times) < 5:
        return DEFAULT_SIGMA_MS
    diffs = [b - a for a, b in zip(times, times[1:])]
    sigma = statistics.pstdev(diffs) / math.sqrt(2.0)
    return float(min(max(sigma, SIGMA_RANGE_MS[0]), SIGMA_RANGE_MS[1]))


def rival_pace_ms(laps_ms: Optional[Sequence[float]]) -> Optional[float]:
    """Median of a rival's recent clean lap times (ms); None with fewer than ``MIN_RIVAL_LAPS``."""
    recent = [float(t) for t in (laps_ms or []) if t and float(t) > 0][-RIVAL_LAPS_USED:]
    if len(recent) < MIN_RIVAL_LAPS:
        return None
    median = statistics.median(recent)
    clean = [t for t in recent if t <= median * RIVAL_CLEAN_MARGIN]
    return float(statistics.median(clean)) if clean else None


def _player_laps_ms(state: Any, model: Any, wear_start: float, laps: int) -> np.ndarray:
    age0 = wear_start / model.wear_rate_pct if wear_start > 0 and model.wear_rate_pct > 0 else 0.0
    out = np.empty(laps, dtype=float)
    for k in range(1, laps + 1):
        wear = wear_start + k * model.wear_rate_pct
        t = model.fresh_ms + model.slope_ms * (age0 + k - 1) + FUEL_EFFECT_MS_PER_KG * fuel_mid_ahead(state, k)
        if wear > WEAR_CLIFF_PCT:
            t += CLIFF_PENALTY_MS_PER_LAP
        out[k - 1] = t
    return out


def _rival_laps_ms(
    state: Any,
    prior: StrategyPrior,
    pace_ms: float,
    tyre: Optional[tuple[int, int]],
    laps: int,
) -> np.ndarray:
    """A rival on fresh tyres: its recent pace with the fuel and the tyre age taken out."""
    fuel_now = fuel_mid_ahead(state, 0)
    slope = state.slope_ms_per_lap
    adjust = 0.0
    if tyre is not None:
        code, age = tyre
        soft = softness(code)
        if soft is not None:
            slope = max(0.0, prior.slope_ms(soft, state.track_temperature))
            adjust = min(TYRE_ADJUST_CAP_MS, max(0.0, slope * float(age)))
    fresh = pace_ms - FUEL_EFFECT_MS_PER_KG * fuel_now - adjust
    return np.array(
        [fresh + slope * (k - 1) + FUEL_EFFECT_MS_PER_KG * fuel_mid_ahead(state, k) for k in range(1, laps + 1)],
        dtype=float,
    )


def restart_position(
    grid: Sequence[int],
    player: int,
    means_s: Mapping[int, np.ndarray],
    sigma_s: float,
    model: overtake_model.OvertakeModel,
    rng: np.random.Generator,
) -> int:
    """Final position (1 = first) of ``player`` in one simulated restart. ``grid`` is the order of car ids."""
    order = list(grid)
    n = len(order)
    cum = {car: i * START_GAP_S for i, car in enumerate(order)}
    laps = len(means_s[player])
    for k in range(laps):
        t = {}
        for car in order:
            noise = rng.normal(0.0, sigma_s)
            if k == 0:
                noise += rng.normal(0.0, START_NOISE_S)
            t[car] = float(means_s[car][k]) + noise
        new = {car: cum[car] + t[car] for car in order}
        for _ in range(MAX_SWEEPS):
            changed = False
            for i in range(1, n):
                a, b = order[i - 1], order[i]
                if new[b] >= new[a] + STUCK_GAP_S:
                    continue
                gap0 = cum[b] - cum[a]
                if new[b] < new[a] and rng.random() < model.p(t[a] - t[b], gap0):
                    order[i - 1], order[i] = b, a
                    changed = True
                else:
                    new[b] = new[a] + STUCK_GAP_S
            if not changed:
                break
        cum = new
    return order.index(player) + 1


def decide_under_red_flag(
    current: LapSnapshot,
    history: Sequence[LapSnapshot],
    prior: StrategyPrior,
    *,
    total_laps: Optional[int],
    cars: Optional[Sequence[Car]],
    player_index: Optional[int],
    rival_laps: Optional[Mapping[int, Sequence[float]]] = None,
    rival_tyres: Optional[Mapping[int, tuple[int, int]]] = None,
    pit_context: Any = None,
    compounds: Optional[Sequence[int]] = None,
    next_stint: Any = None,
    fresh_pace: Any = None,
    model: Optional[overtake_model.OvertakeModel] = None,
    session_type: Any = None,
    track_id: Any = None,
    weather: Any = None,
    weather_snapshot: Any = None,
    n_sims: int = N_SIMS,
    seed: int = SEED,
) -> dict[str, Any]:
    """Compound to fit under a red flag and the odds of the position at the restart.

    State is read at the end of ``current`` (the last completed lap); ``history`` must not hold
    later laps. Never raises for missing data: it returns an unavailable decision with the reason.
    """
    if total_laps is None or int(total_laps) <= 0:
        return unavailable("total laps unknown")
    laps = int(total_laps) - current.lap_number
    if laps < 1:
        return unavailable("no laps left")
    if not cars or player_index is None:
        return unavailable("positions of the field unknown")
    player = next((c for c in cars if c.index == int(player_index)), None)
    if player is None:
        return unavailable("player not in the live timing")
    seen = [s for s in history if s.lap_number <= current.lap_number]
    state = build_state(current, seen, prior)
    if state is None:
        return unavailable("no clean lap in the current stint yet")

    from telemetry.strategy_sim import resolve_compound_rule
    from telemetry.wet_crossover import wet_candidates_active

    used = {int(s.compound_at_start) for s in seen if s.compound_at_start is not None}
    if current.compound_at_start is not None:
        used.add(int(current.compound_at_start))
    include_wet = wet_candidates_active(
        weather, weather_snapshot, rival_tyres, current_compound=current.compound_at_start
    )
    tyres = tyre_choice(current.compound_at_start, compounds, pit_context, include_wet=include_wet)
    rule = resolve_compound_rule(
        total_laps=int(total_laps),
        session_type=session_type,
        track_id=track_id,
        weather=weather,
        current_compound=current.compound_at_start,
    )
    cands = [c for c in tyres["compounds"] if _rule_ok(used, [c], compound_rule=str(rule["status"]))]
    if not cands:
        return unavailable("no compound can be fitted (tyre sets or the two-compound rule)")
    stint_models, _source = engineer_stint_models(
        state,
        prior,
        cands,
        observed_current_stint(seen, current),
        next_stint,
        fresh_pace,
        current_code=current.compound_at_start,
    )

    # Rivals: their own pace where it is known, the median of the known ones otherwise.
    rivals = [c for c in cars if c.index != player.index]
    paces = {c.index: rival_pace_ms((rival_laps or {}).get(c.index)) for c in rivals}
    known = [p for p in paces.values() if p is not None]
    if len(known) < max(3, len(rivals) // 2):
        return unavailable("not enough laps of the other cars to know their pace")
    fallback = float(statistics.median(known))
    rival_means_s = {
        c.index: _rival_laps_ms(
            state, prior, paces[c.index] if paces[c.index] is not None else fallback, (rival_tyres or {}).get(c.index), laps
        )
        / 1000.0
        for c in rivals
    }
    sigma_ms = player_sigma_ms(seen, current)
    grid = [c.index for c in sorted(cars, key=lambda c: c.position)]
    otm = model or overtake_model.load()

    results: list[dict[str, Any]] = []
    for code in cands:
        wear_start = 0.0
        if tyres["set_wear"] is not None:
            spare = tyres["set_wear"].get(code) or []
            wear_start = float(spare[0]) if spare else 0.0
        means = dict(rival_means_s)
        means[player.index] = _player_laps_ms(state, stint_models[code], wear_start, laps) / 1000.0
        rng = np.random.default_rng(seed)
        finals = np.array(
            [restart_position(grid, player.index, means, sigma_ms / 1000.0, otm, rng) for _ in range(int(n_sims))]
        )
        results.append(
            {
                "compound": code,
                "compound_name": compound_label(code),
                "p_hold": round(float((finals <= player.position).mean()), 3),
                "p_better": round(float((finals < player.position).mean()), 3),
                "p_worse": round(float((finals > player.position).mean()), 3),
                "expected_position": round(float(finals.mean()), 2),
                "p10_position": int(np.percentile(finals, 10)),
                "p90_position": int(np.percentile(finals, 90)),
                "pace_ms_first_lap": round(float(means[player.index][0] * 1000.0), 0),
            }
        )
    best = min(results, key=lambda r: (r["expected_position"], -r["p_hold"]))
    pct_hold = int(round(best["p_hold"] * 100))
    red = {
        "position_now": player.position,
        "laps_left": laps,
        "n_sims": int(n_sims),
        "field_size": len(cars),
        "rivals_with_own_pace": len(known),
        "rivals_total": len(rivals),
        "lap_sigma_ms": round(sigma_ms, 0),
        "overtake_model": otm.version + ("" if otm.fitted else " (default constants)"),
        "candidates": sorted(results, key=lambda r: r["expected_position"]),
        "chosen": best["compound_name"],
        "risk_pct": int(round(best["p_worse"] * 100)),
        "hold_pct": pct_hold,
        "better_pct": int(round(best["p_better"] * 100)),
    }
    return {
        "available": True,
        "version": RED_STRATEGY_VERSION,
        "period": PERIOD_RED,
        "box_lap": current.lap_number + 1,
        "action": BOX,
        "reason": (
            f"fit {best['compound_name']}: {pct_hold}% to hold P{player.position} or better, "
            f"{red['risk_pct']}% to lose places, expected P{best['expected_position']:.1f}"
        ),
        "compound": best["compound_name"],
        "red": red,
        "scenarios": [],
        "positions": None,
        "assumption": True,
        "limits": list(LIMITS),
    }


def red_line(decision: Mapping[str, Any]) -> str:
    """Radio line for a red-flag decision."""
    red = decision.get("red") or {}
    compound = decision.get("compound")
    line = f"Box, box. {compound}." if compound else "Box, box."
    hold, pos = red.get("hold_pct"), red.get("position_now")
    if hold is None or pos is None:
        return line
    tail = f"{int(hold)}% to stay P1." if int(pos) <= 1 else f"{int(hold)}% to hold P{int(pos)} or better."
    return f"{line} {tail}"
