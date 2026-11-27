"""
PHASE 5 — Strategy simulator.

At the end of lap L, enumerates every pit plan to the flag (0, 1 or 2 stops,
compound per new stint) and costs it with the PHASE 5 per-lap model
(``strategy_model``). Lowest predicted remaining race time wins.

CLI (from the Backend directory)::

    python -m telemetry.strategy_sim --session-uid <uid> --lap 20
    python -m telemetry.strategy_sim --session-uid <uid> --lap 20 --front-wing-damage 40
    python -m telemetry.strategy_sim --session-uid <uid> --replay
    python -m telemetry.strategy_sim --fit-damage

The CLI replays a stored race, so the prior and the damage cost are fitted
on every OTHER race. ``--fit-damage`` fits on all races and saves
models/phase5/damage_cost.json for live use.

Stop convention
---------------
A stop "on lap p" means pit entry at the end of lap p; new tyres from p+1.
At the end of lap L the car is on lap L+1, so "box this lap" is p = L+1.

Plan cost (ms)
--------------
sum of predicted lap times (fuel effect included)
+ pit loss per stop (+ FRONT_WING_REPAIR_MS if the wing is changed)

Pit loss is the measured per-circuit value (``telemetry.pit_loss``, PHASE 6)
when one is passed in, else the fixed PIT_LOSS_MS. Without it the simulator
behaves exactly as phase5_sim_v2.
+ damage delta on every remaining lap
+ CLIFF_PENALTY_MS_PER_LAP for every lap driven above WEAR_CLIFF_PCT

Damage
------
The pace anchor (last clean laps) already carries the wing damage those laps
had, so every lap is charged ``cost * (damage on that lap - anchor damage)``.
Damage stays until the first stop; plans with a stop are tried with and
without a wing change at that stop. ``cost`` (ms per lap per % front wing) is
fitted from stored races (``--fit-damage``, stints where the damage changed
on the same tyres) and used only if it is clearly above zero (> 2 SE);
otherwise DAMAGE_PACE_MS_PER_PCT (an assumption) is used.

New stints have no live data yet, so they are derived from the live stint:
  fresh pace(c) = live pace extrapolated to tyre age 0
                  - COMPOUND_STEP_MS * (softness(c) - softness(current))
  slope(c)      = live slope + prior.slope(c) - prior.slope(current), >= 0
  wear rate(c)  = live wear rate * prior.wear(c) / prior.wear(current)
Differences between compounds come from the cross-race prior; the level
(track, car, driver) comes from the live race.

Rules
-----
Dry race: at least two different dry compounds over the race (compounds
already used count). New stints are at least MIN_STINT_LAPS laps.

Tyre sets (F1 26 packet 12, ``pit_context``)
--------------------------------------------
When the game's tyre sets are known at lap L, new stints may only use
compounds with a spare set, each compound at most once per spare set, and a
used set starts at its real wear (pace from the tyre age that wear means at
the predicted wear rate). Without them: current C-number +-1, every set new,
unlimited sets. Every output says which applied (``inputs``).

The game's lap delta per set, set life, pit window and rejoin position are
reported next to the engineer's numbers (``game``) but do not change costs:
they are game estimates not yet checked against measured races.

Fixed assumptions (not fitted)
------------------------------
COMPOUND_STEP_MS, FRONT_WING_REPAIR_MS, CLIFF_PENALTY_MS_PER_LAP, and the
fallback compound set above.
"""
from __future__ import annotations

import argparse
import itertools
import json
import logging
import math
import os
import sys
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Mapping, Optional, Sequence

import numpy as np

from telemetry.decision_engine import DEFAULT_PIT_LOSS_MS, EARLY_STINT_LAPS
from telemetry.feature_validator import COMPOUND_NAMES  # noqa: F401 used in parse_compound_token
from telemetry import pit_window
from telemetry.ml_models import to_jsonable
from telemetry.fresh_pace import FreshPaceModel
from telemetry.next_stint import NextStintModel, observed_current_stint
from telemetry.pit_context import ASSUMPTION, GAME_ESTIMATE, LEARNED, TELEMETRY, PitContext
from telemetry.pit_window_radio import tyre_label
from telemetry.race_state import LapSnapshot, group_by_car, is_green_lap, is_start_affected, snapshots_from_db
from telemetry.strategy_model import (
    ANCHOR_LAPS,
    FUEL_EFFECT_MS_PER_KG,
    MIN_STINT_LAPS_FOR_SLOPE,
    WEAR_CLIFF_PCT,
    LiveState,
    StrategyPrior,
    build_state,
    clean_stint_laps,
    corrected_time_ms,
    fit_prior,
    fuel_mid_ahead,
    models_dir,
    softness,
    write_json,
)

logger = logging.getLogger("telemetry.strategy_sim")

SIM_VERSION = "phase5_sim_v4"

PIT_LOSS_MS = float(DEFAULT_PIT_LOSS_MS)
COMPOUND_STEP_MS = 300.0
FRONT_WING_REPAIR_MS = 5000.0
DAMAGE_PACE_MS_PER_PCT = 20.0
CLIFF_PENALTY_MS_PER_LAP = 2000.0
MIN_STINT_LAPS = 3
MAX_STOPS = 2

# How the dry two-compound obligation is resolved for this session.
# ``legacy_unspecified`` keeps the historical planner rule when the caller
# does not describe the session. A live race always passes session type.
COMPOUND_CHANGE_REQUIRED = "compound_change_required"
COMPOUND_CHANGE_NOT_REQUIRED = "compound_change_not_required"
COMPOUND_RULE_UNKNOWN = "compound_rule_unknown"
RACE_SESSION_TYPES = (15, 16, 17)
STANDARD_SHORT_RACE_LAPS = 5
# Rain, heavy rain, storm. Clear / cloud / overcast stay dry.
WET_WEATHER = (3, 4, 5)
INTER_COMPOUND = 7
WET_COMPOUND = 8
# 2025 championship full-race lap counts. Used only to recognise the game's
# 25%, 35%, 50% and 100% presets. The plan itself always uses session total_laps.
# F1 26 has no decoded PacketSessionData field for the compound rule.
FULL_RACE_LAPS = {
    0: 58, 2: 56, 3: 57, 4: 66, 5: 78, 6: 70, 7: 52, 9: 70, 10: 44, 11: 53,
    12: 62, 13: 53, 14: 58, 15: 56, 16: 71, 17: 71, 19: 71, 20: 51, 26: 72,
    27: 63, 29: 50, 30: 57, 31: 50, 32: 57,
}
STANDARD_DISTANCE_FRACTIONS = (0.25, 0.35, 0.50, 1.0)
# Lap-count tolerance when matching 25/35/50% presets (e.g. Monza 50% = 26.5 → 27 laps).
RACE_DISTANCE_LAP_TOLERANCE = 1
PRIOR_WEAR_REF_AGE = 5.0
N_ALTERNATIVES = 5

# F1 26 dry compounds: 16 C5 .. 21 C0, and 22 C6 (softer than C5 despite the code).
DRY_CODES: tuple[int, ...] = (16, 17, 18, 19, 20, 21, 22)
C6 = 22


def compound_label(code: Optional[int]) -> Optional[str]:
    if code is None:
        return None
    return COMPOUND_NAMES.get(int(code), f"code_{int(code)}")


def default_compounds(current: Optional[int]) -> list[int]:
    """Fallback when the game's tyre sets are unknown: current compound and its C-number neighbours.

    C6 is only assumed when the car is already on it; a C5 start does not
    imply a C6 nomination.
    """
    if current is None or int(current) not in DRY_CODES:
        return [] if current is None else [int(current)]
    c = int(current)
    if c == C6:
        return [16, C6]
    return [x for x in (c - 1, c, c + 1) if x in DRY_CODES and x != C6]


@dataclass
class Damage:
    """Front-wing damage at the end of lap L, relative to the pace anchor.

    The anchor laps already carry ``anchor_front_wing_pct`` of damage, so a lap
    with damage d costs ``ms_per_pct * (d - anchor)`` against the anchor pace.
    A repaired wing (d = 0) is therefore a gain when the anchor was damaged.
    """

    front_wing_pct: float = 0.0
    anchor_front_wing_pct: float = 0.0
    ms_per_pct: float = DAMAGE_PACE_MS_PER_PCT
    extra_pace_ms_per_lap: float = 0.0

    def lap_delta_ms(self, repaired: bool) -> float:
        d = 0.0 if repaired else self.front_wing_pct
        extra = 0.0 if repaired else self.extra_pace_ms_per_lap
        return self.ms_per_pct * (d - self.anchor_front_wing_pct) + extra

    def repair_ms(self) -> float:
        return FRONT_WING_REPAIR_MS


@dataclass
class StintModel:
    compound: int
    fresh_ms: float
    slope_ms: float
    wear_rate_pct: float


@dataclass
class Plan:
    stops: list[tuple[int, int]]
    total_ms: float
    laps_ms: float
    pit_ms: float
    damage_ms: float
    cliff_ms: float
    stint_wear_end: list[Optional[float]]
    repair_front_wing: bool = False
    cap_penalty_ms: float = 0.0
    flags: list[str] = field(default_factory=list)

    def timing_total_ms(self) -> float:
        """Race cost for pit-window timing (excludes wear-above-cap surcharge)."""
        return self.total_ms - float(self.cap_penalty_ms)

    def to_json(self) -> dict[str, Any]:
        return {
            "n_stops": len(self.stops),
            "stops": [
                {"lap": lap, "compound": code, "compound_name": compound_label(code)} for lap, code in self.stops
            ],
            "repair_front_wing": self.repair_front_wing,
            "total_ms": self.total_ms,
            "components": {
                "laps_ms": self.laps_ms,
                "pit_ms": self.pit_ms,
                "damage_ms": self.damage_ms,
                "cliff_ms": self.cliff_ms,
                "cap_penalty_ms": self.cap_penalty_ms,
            },
            "cap_penalty_ms": self.cap_penalty_ms,
            "stint_wear_end_pct": self.stint_wear_end,
            "flags": self.flags,
        }


def new_stint_model(state: LiveState, prior: StrategyPrior, code: int) -> StintModel:
    soft_cur = state.softness
    soft_new = softness(code)
    fresh_same = state.anchor_ms - state.slope_ms_per_lap * state.anchor_age
    if soft_cur is None or soft_new is None:
        return StintModel(code, fresh_same, max(0.0, state.slope_ms_per_lap), state.wear_rate_pct)
    temp = state.track_temperature
    fresh = fresh_same - COMPOUND_STEP_MS * (soft_new - soft_cur)
    slope = state.slope_ms_per_lap + prior.slope_ms(soft_new, temp) - prior.slope_ms(soft_cur, temp)
    w_cur = prior.wear_rate_pct(soft_cur, temp, PRIOR_WEAR_REF_AGE)
    w_new = prior.wear_rate_pct(soft_new, temp, PRIOR_WEAR_REF_AGE)
    if w_cur > 0:
        wear = state.wear_rate_pct * (w_new / w_cur)
    else:
        wear = w_new
    if soft_cur is not None and soft_new is not None and soft_new > soft_cur:
        softness_ratio = max(1.0, float(soft_new) / float(soft_cur))
        wear = max(wear, state.wear_rate_pct * softness_ratio)
    return StintModel(code, fresh, max(0.0, slope), max(0.0, wear))


def engineer_stint_models(
    state: LiveState,
    prior: StrategyPrior,
    codes: Sequence[int],
    observed: Sequence[dict[str, Any]],
    next_stint: Optional[NextStintModel],
    fresh_pace: Optional[FreshPaceModel],
    *,
    current_code: Optional[int],
) -> tuple[dict[int, StintModel], str]:
    """New-stint models per compound: phase5_v2, with the ns1 slope and / or the fp1 fresh pace.

    ``observed`` = ``observed_current_stint`` (laps <= L). Returns the models and the fresh-pace source.
    """
    fresh_same = state.anchor_ms - state.slope_ms_per_lap * state.anchor_age
    fresh_ols = observed[0]["intercept_ms"] if observed else None
    soft_cur = softness(current_code)
    out: dict[int, StintModel] = {}
    source = prior.model_version
    for c in codes:
        m = new_stint_model(state, prior, c)
        if next_stint is not None:
            slope = next_stint.slope_ms(c, observed)
            if slope is not None:
                m = replace(m, slope_ms=max(0.0, slope))
        if fresh_pace is not None:
            fresh, source = fresh_pace.fresh(fresh_same, fresh_ols, soft_cur, softness(c))
            m = replace(m, fresh_ms=fresh)
        out[c] = m
    return out, source


def engineer_model_name(next_stint: Optional[NextStintModel], fresh_pace: Optional[FreshPaceModel]) -> str:
    """Name a pit-window calibration must match (pit_window_study.ENGINEER_MODELS)."""
    name = "phase5_v2" if next_stint is None else next_stint.version
    if fresh_pace is not None:
        name += f"+{fresh_pace.version}" + ("_learned" if fresh_pace.use_learned else "")
    return name


def _cliff_laps(wear_start: Optional[float], rate: float, n: int) -> int:
    if wear_start is None or rate <= 0:
        return 0
    end = wear_start + n * rate
    if end <= WEAR_CLIFF_PCT:
        return 0
    return min(n, math.ceil((end - WEAR_CLIFF_PCT) / rate))


def stint_lap_count(completed_lap: int, last_lap_in_stint: int) -> int:
    """Inclusive lap count for one stint: laps (completed_lap + 1) .. last_lap_in_stint.

    ``last_lap_in_stint`` is the in-lap on the stint compound (pit at end of that lap).
  Final stint uses ``last_lap_in_stint == total_laps``.
    """
    return max(0, int(last_lap_in_stint) - int(completed_lap))


def plan_stint_lap_counts(completed_lap: int, total_laps: int, stops: Sequence[tuple[int, int]]) -> list[int]:
    """Per-stint inclusive lap counts; sum equals ``total_laps - completed_lap``."""
    bounds = [int(completed_lap)] + [int(p) for p, _ in stops] + [int(total_laps)]
    return [stint_lap_count(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)]


def current_stint_cost(state: LiveState, n: int) -> tuple[float, Optional[float], int]:
    """Corrected lap-time sum, wear at end, laps above cliff for laps L+1..L+n on the current tyres."""
    if n <= 0:
        return 0.0, state.wear_end_pct, 0
    age_sum = n * state.tyre_age_at_start + n * (n + 1) / 2
    laps = n * state.anchor_ms + state.slope_ms_per_lap * (age_sum - n * state.anchor_age)
    wear_end = None if state.wear_end_pct is None else state.wear_end_pct + n * state.wear_rate_pct
    return laps, wear_end, _cliff_laps(state.wear_end_pct, state.wear_rate_pct, n)


def new_stint_cost(model: StintModel, n: int, wear_start: float = 0.0) -> tuple[float, float, int]:
    """A used set (``wear_start`` > 0) starts at the tyre age that wear corresponds to at this wear rate."""
    age0 = wear_start / model.wear_rate_pct if wear_start > 0 and model.wear_rate_pct > 0 else 0.0
    laps = n * (model.fresh_ms + model.slope_ms * age0) + model.slope_ms * n * (n - 1) / 2
    return laps, wear_start + n * model.wear_rate_pct, _cliff_laps(wear_start, model.wear_rate_pct, n)


def _rule_ok(
    used: set[int],
    plan_codes: Sequence[int],
    *,
    compound_rule: str = COMPOUND_CHANGE_REQUIRED,
) -> bool:
    """Two different dry compounds, only when this session actually requires it.

    A wet compound in the plan still satisfies the rule. ``not_required`` and
    ``unknown`` do not invent a mandatory stop.
    """
    if compound_rule != COMPOUND_CHANGE_REQUIRED:
        return True
    all_codes = used | set(plan_codes)
    if any(c not in DRY_CODES for c in all_codes):
        return True
    return len(all_codes) >= 2


def _positive_int(value: Any) -> Optional[int]:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _preset_lap_counts(full: int, frac: float) -> set[int]:
    if frac == 1.0:
        base = {full}
    else:
        target = full * frac
        base = {int(math.floor(target)), int(round(target)), int(math.ceil(target))}
    tol = RACE_DISTANCE_LAP_TOLERANCE
    out: set[int] = set()
    for n in base:
        out.update(range(n - tol, n + tol + 1))
    return {n for n in out if n > 0}


def _standard_distance_band(track_id: Optional[int], total_laps: int) -> Optional[str]:
    full = FULL_RACE_LAPS.get(int(track_id)) if track_id is not None else None
    if not full:
        return None
    labels = {0.25: "25%", 0.35: "35%", 0.50: "50%", 1.0: "100%"}
    laps = int(total_laps)
    for frac in STANDARD_DISTANCE_FRACTIONS:
        if laps in _preset_lap_counts(full, frac):
            return labels[frac]
    return None


def resolve_compound_rule(
    *,
    total_laps: Optional[int],
    session_type: Optional[int] = None,
    track_id: Optional[int] = None,
    weather: Optional[int] = None,
    current_compound: Optional[int] = None,
    override: Optional[str] = None,
) -> dict[str, Any]:
    """Whether this session must use at least two dry compounds in a feasible plan.

    Returns ``status`` (``required`` / ``not_required`` / ``unknown``), ``source``
    (e.g. ``standard_50%``, ``unrecognised_distance``), and ``min_stint_laps``.
    Five-lap races are not obligatory. Preset 25/35/50/100% distances on a known
    track require two compounds. Unlisted lap counts on a race default to
    ``required``; non-race sessions and wet nominations are ``not_required``.
    """
    known = {COMPOUND_CHANGE_REQUIRED, COMPOUND_CHANGE_NOT_REQUIRED, COMPOUND_RULE_UNKNOWN}
    if override in known:
        status = str(override)
        source = "override"
    else:
        laps = _positive_int(total_laps)
        kind = _positive_int(session_type)
        if kind is None or laps is None:
            status, source = COMPOUND_CHANGE_REQUIRED, "legacy_unspecified"
        elif kind not in RACE_SESSION_TYPES:
            status, source = COMPOUND_CHANGE_NOT_REQUIRED, "not_a_race_session"
        elif weather in WET_WEATHER or current_compound in (INTER_COMPOUND, WET_COMPOUND):
            status, source = COMPOUND_CHANGE_NOT_REQUIRED, "wet_or_intermediate"
        elif laps == STANDARD_SHORT_RACE_LAPS:
            status, source = COMPOUND_CHANGE_NOT_REQUIRED, "standard_five_lap_race"
        else:
            band = _standard_distance_band(track_id, laps)
            if band:
                status, source = COMPOUND_CHANGE_REQUIRED, f"standard_{band}"
            elif kind in RACE_SESSION_TYPES:
                status, source = COMPOUND_CHANGE_REQUIRED, "unrecognised_distance_race_default"
            else:
                status, source = COMPOUND_RULE_UNKNOWN, "unrecognised_distance"
    # The three-lap floor is a planning heuristic, not a sporting regulation.
    # It stays on races long enough to fit it. A five-lap override must still
    # be able to place a stop, and a short or unknown race must still be able
    # to stay out.
    laps_n = _positive_int(total_laps)
    if status == COMPOUND_CHANGE_REQUIRED and (laps_n is None or laps_n >= MIN_STINT_LAPS * 2):
        floor = MIN_STINT_LAPS
    else:
        floor = 1
    return {
        "status": status,
        "source": source,
        "min_stint_laps": floor,
        "min_stint_role": "planner_heuristic",
    }


def enumerate_plans(
    state: LiveState,
    prior: StrategyPrior,
    *,
    total_laps: int,
    current_compound: Optional[int],
    used_compounds: set[int],
    compounds: Sequence[int],
    damage: Optional[Damage] = None,
    max_stops: int = MAX_STOPS,
    pit_loss_ms: float = PIT_LOSS_MS,
    stint_models: Optional[dict[int, StintModel]] = None,
    set_wear: Optional[dict[int, list[float]]] = None,
    set_life: Optional[dict[int, list[Optional[int]]]] = None,
    pit_loss_for_lap: Optional[Callable[[int], float]] = None,
    compound_rule: str = COMPOUND_CHANGE_REQUIRED,
    min_stint_laps: int = MIN_STINT_LAPS,
) -> list[Plan]:
    """``set_wear`` (from the game's tyre sets): wear % of every spare set per compound,
    freshest first. A compound is then used at most once per spare set, the k-th
    stint on it starting at the k-th set's wear. Without it every new set is new
    and unlimited. ``set_life`` (game laps left per set, same order) only flags plans.

    ``pit_loss_for_lap`` (stop lap -> ms) prices each stop by the lap it is made on, for
    laps run under a safety car. Without it every stop costs ``pit_loss_ms``.
    """
    L = state.lap_number
    T = int(total_laps)
    remaining = T - L
    if remaining <= 0:
        return []
    dmg = damage or Damage()
    damaged = dmg.front_wing_pct > 0
    fuel_ms = sum(FUEL_EFFECT_MS_PER_KG * fuel_mid_ahead(state, j) for j in range(1, remaining + 1))
    models = {c: (stint_models or {}).get(c) or new_stint_model(state, prior, c) for c in compounds}
    used = set(used_compounds)
    if current_compound is not None:
        used.add(int(current_compound))

    def build_one(stops: list[tuple[int, int]], repair: bool) -> Optional[Plan]:
        bounds = [L] + [p for p, _ in stops] + [T]
        stint_counts = [stint_lap_count(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)]
        n_cur = stint_counts[0]
        laps, wear_end, cliff = current_stint_cost(state, n_cur)
        wears: list[Optional[float]] = [wear_end]
        uses: dict[int, int] = {}
        beyond_life = False
        for k, (_p, code) in enumerate(stops):
            n = stint_counts[k + 1]
            if n < int(min_stint_laps):
                return None
            nth = uses.get(code, 0)
            uses[code] = nth + 1
            wear_start = 0.0
            if set_wear is not None:
                spare = set_wear.get(code) or []
                if nth >= len(spare):
                    return None
                wear_start = float(spare[nth])
                life = (set_life or {}).get(code) or []
                if nth < len(life) and life[nth] is not None and n > life[nth]:
                    beyond_life = True
            l2, w2, c2 = new_stint_cost(models[code], n, wear_start)
            laps += l2
            cliff += c2
            wears.append(w2)
        stop_cost = (
            len(stops) * pit_loss_ms
            if pit_loss_for_lap is None
            else sum(float(pit_loss_for_lap(int(p))) for p, _ in stops)
        )
        pit = stop_cost + (dmg.repair_ms() if repair else 0.0)
        after_first_stop = sum(stint_counts[1:]) if stops else 0
        damage_ms = dmg.lap_delta_ms(False) * n_cur + dmg.lap_delta_ms(repair) * after_first_stop
        cliff_ms = cliff * CLIFF_PENALTY_MS_PER_LAP
        cap_penalty = sum(_wear_above_cap_penalty_ms(w) for w in wears)
        flags: list[str] = []
        if cliff:
            flags.append("wear_above_cliff")
        if cap_penalty > 0:
            flags.append("wear_above_cap")
        if damaged and not repair:
            flags.append("damage_not_repaired")
        if beyond_life:
            flags.append("beyond_game_set_life")
        laps_total = laps + fuel_ms
        return Plan(
            stops=stops,
            total_ms=laps_total + pit + damage_ms + cliff_ms + cap_penalty,
            laps_ms=laps_total,
            pit_ms=pit,
            damage_ms=damage_ms,
            cliff_ms=cliff_ms,
            cap_penalty_ms=cap_penalty,
            stint_wear_end=wears,
            repair_front_wing=repair,
            flags=flags,
        )

    def build(stops: list[tuple[int, int]]) -> list[Plan]:
        options = (False, True) if stops and damaged else (False,)
        return [p for p in (build_one(stops, r) for r in options) if p is not None]

    def sets_ok(codes: Sequence[int]) -> bool:
        if set_wear is None:
            return True
        return all(codes.count(c) <= len(set_wear.get(c) or []) for c in set(codes))

    plans: list[Plan] = []
    if _rule_ok(used, [], compound_rule=compound_rule):
        plans.extend(build([]))
    last_stop = T - int(min_stint_laps)
    stop_laps = range(L + 1, last_stop + 1)
    if max_stops >= 1:
        singles = [c1 for c1 in compounds if _rule_ok(used, [c1], compound_rule=compound_rule) and sets_ok([c1])]
        for p1 in stop_laps:
            for c1 in singles:
                plans.extend(build([(p1, c1)]))
    if max_stops >= 2:
        pairs = [
            (c1, c2)
            for c1, c2 in itertools.product(compounds, repeat=2)
            if _rule_ok(used, [c1, c2], compound_rule=compound_rule) and sets_ok([c1, c2])
        ]
        for p1, p2 in itertools.combinations(stop_laps, 2):
            if p2 - p1 < MIN_STINT_LAPS:
                continue
            for c1, c2 in pairs:
                plans.extend(build([(p1, c1), (p2, c2)]))
    legal = [p for p in plans if _rule_ok(used, [c for _, c in p.stops], compound_rule=compound_rule)]
    legal = _select_plans_wear_cliff(legal, L)
    if legal and any("cliff_exceeded" in p.flags for p in legal):
        box_lap = L + 1
        legal.sort(
            key=lambda p: (
                _max_stint_wear_pct(p),
                0 if (p.stops and int(p.stops[0][0]) == box_lap) else 1,
                p.total_ms,
            )
        )
    else:
        legal.sort(key=lambda p: p.total_ms)
    return legal


def plan_wear_cliff_margin_pct() -> float:
    """Headroom below WEAR_CLIFF_PCT (70%).

    Default 8% → cap 62%. Matches observed pace loss ramping steeply above ~65% in
  race wear data; leaves margin for a ~6.9%/lap C5 stint (8 laps ≈ 55% from fresh).
    """
    raw = os.getenv("F1_PLAN_WEAR_CLIFF_MARGIN_PCT", "8")
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return 8.0


def plan_wear_cap_pct() -> float:
    return WEAR_CLIFF_PCT - plan_wear_cliff_margin_pct()


def _wear_above_cap_penalty_ms(wear_end: Optional[float]) -> float:
    if wear_end is None:
        return 0.0
    cap = plan_wear_cap_pct()
    if wear_end <= cap:
        return 0.0
    per_pct = float(os.getenv("F1_WEAR_ABOVE_CAP_MS_PER_PCT", "800"))
    return (float(wear_end) - cap) * per_pct


def _max_stint_wear_pct(plan: Plan) -> float:
    vals = [float(w) for w in plan.stint_wear_end if w is not None]
    return max(vals) if vals else 0.0


def _plan_exceeds_wear_cap(plan: Plan) -> bool:
    return _max_stint_wear_pct(plan) > plan_wear_cap_pct()


def _plan_exceeds_wear_cliff(plan: Plan) -> bool:
    return _max_stint_wear_pct(plan) > WEAR_CLIFF_PCT


def _select_plans_wear_cliff(plans: list[Plan], lap_number: int) -> list[Plan]:
    """Hard-filter only plans above the observed cliff (70%).

    Plans between the planning cap and the cliff stay legal and pay cap surcharges
    in ``total_ms``. If every plan is over the cliff, keep the least-bad set.
    """
    under_cliff = [p for p in plans if not _plan_exceeds_wear_cliff(p)]
    if under_cliff:
        return under_cliff
    if not plans:
        return []
    box_lap = int(lap_number) + 1

    def order_key(p: Plan) -> tuple[float, int, float]:
        over = _max_stint_wear_pct(p) - WEAR_CLIFF_PCT
        box_pref = 0 if (p.stops and int(p.stops[0][0]) == box_lap) else 1
        return (max(0.0, over), box_pref, p.total_ms)

    ordered = sorted(plans, key=order_key)
    for p in ordered:
        if _plan_exceeds_wear_cliff(p) and "cliff_exceeded" not in p.flags:
            p.flags.append("cliff_exceeded")
    return ordered


def _filter_plans_wear_cliff_margin(plans: list[Plan], *, lap_number: int = 0) -> list[Plan]:
    return _select_plans_wear_cliff(plans, lap_number)


def tyre_choice(
    current: Optional[int],
    given: Optional[Sequence[int]],
    ctx: Optional[PitContext],
    *,
    include_wet: bool = False,
) -> dict[str, Any]:
    """Compounds a new stint may use, and where that list comes from.

    given        caller's list (e.g. weekend nomination)
    telemetry    game tyre sets: every dry compound with a spare set, plus set wear / life
    assumption   current compound +-1 (no tyre-set data, or the car is on inters / wets)
    """
    if given:
        return {"compounds": list(given), "source": "given", "set_wear": None, "set_life": None, "summary": None}
    wet_codes = (INTER_COMPOUND, WET_COMPOUND)
    if include_wet and ctx is not None and ctx.has_tyre_sets and current is not None and int(current) in DRY_CODES:
        dry_spare = ctx.spare_sets(DRY_CODES)
        wet_spare = ctx.spare_sets(wet_codes)
        codes = sorted(set(dry_spare) | set(wet_spare))
        spare = {c: (dry_spare.get(c) or wet_spare.get(c) or []) for c in codes}
        return {
            "compounds": codes,
            "source": TELEMETRY,
            "set_wear": {c: [s.wear_pct for s in spare[c]] for c in codes},
            "set_life": {c: [s.life_span_laps for s in spare[c]] for c in codes},
            "summary": [
                {
                    "compound": c,
                    "compound_name": compound_label(c),
                    "sets": len(spare[c]),
                    "wear_pct": [s.wear_pct for s in spare[c]],
                }
                for c in codes
            ],
        }
    if ctx is not None and ctx.has_tyre_sets and current is not None and int(current) in DRY_CODES:
        spare = ctx.spare_sets(DRY_CODES)
        codes = sorted(spare)
        return {
            "compounds": codes,
            "source": TELEMETRY,
            "set_wear": {c: [s.wear_pct for s in spare[c]] for c in codes},
            "set_life": {c: [s.life_span_laps for s in spare[c]] for c in codes},
            "summary": [
                {
                    "compound": c,
                    "compound_name": compound_label(c),
                    "sets": len(spare[c]),
                    "wear_pct": [s.wear_pct for s in spare[c]],
                }
                for c in codes
            ],
        }
    return {
        "compounds": default_compounds(current),
        "source": ASSUMPTION,
        "set_wear": None,
        "set_life": None,
        "summary": None,
    }


def game_estimates(
    current: LapSnapshot,
    ctx: Optional[PitContext],
    state: LiveState,
    prior: StrategyPrior,
    compounds: Sequence[int],
) -> Optional[dict[str, Any]]:
    """The game's own pit numbers next to the engineer's. Reported only; plan costs ignore them.

    ``compound_pace``: for the freshest spare set of each compound, the game's
    lap delta vs the fitted set and the simulator's own estimate of the same
    thing (first lap on that set minus next lap on the current tyres, both
    fuel-corrected). Stored so the two can be compared once races have both.
    """
    if ctx is None:
        return None
    spare = ctx.spare_sets(DRY_CODES)
    next_lap_now = state.anchor_ms + state.slope_ms_per_lap * (state.tyre_age_at_start + 1 - state.anchor_age)
    pace = []
    for c in compounds:
        sets = spare.get(c) or []
        if not sets:
            continue
        s = sets[0]
        first_lap, _w, _c = new_stint_cost(new_stint_model(state, prior, c), 1, s.wear_pct)
        pace.append(
            {
                "compound": c,
                "compound_name": compound_label(c),
                "set_idx": s.set_idx,
                "wear_pct": s.wear_pct,
                "game_lap_delta_ms": s.lap_delta_ms,
                "model_lap_delta_ms": first_lap - next_lap_now,
                "game_life_span_laps": s.life_span_laps,
                "game_usable_life_laps": s.usable_life_laps,
            }
        )
    pos = current.end_position
    rejoin = ctx.rejoin_position
    return {
        "source": GAME_ESTIMATE,
        "pit_window_ideal_lap": ctx.pit_window_ideal_lap,
        "pit_window_latest_lap": ctx.pit_window_latest_lap,
        "rejoin_position": rejoin,
        "position_now": pos,
        "positions_lost_if_box_now": None if rejoin is None or pos is None else int(rejoin) - int(pos),
        "compound_pace": pace,
    }


def simulate(
    current: LapSnapshot,
    history: Sequence[LapSnapshot],
    prior: StrategyPrior,
    *,
    total_laps: int,
    compounds: Optional[Sequence[int]] = None,
    damage: Optional[Damage] = None,
    wing_by_lap: Optional[dict[int, float]] = None,
    max_stops: int = MAX_STOPS,
    pit_loss: Optional[dict[str, Any]] = None,
    pit_context: Optional[PitContext] = None,
    window_calibration: Optional[pit_window.Calibration] = None,
    next_stint: Optional[NextStintModel] = None,
    fresh_pace: Optional[FreshPaceModel] = None,
    pit_loss_for_lap: Optional[Callable[[int], float]] = None,
    previous_call: Optional[str] = None,
    cars: Optional[Sequence[Any]] = None,
    player_index: Optional[int] = None,
    session_type: Optional[int] = None,
    track_id: Optional[int] = None,
    weather: Optional[int] = None,
    compound_rule: Optional[str] = None,
    weather_snapshot: Optional[Mapping[str, Any]] = None,
    field_tyres: Optional[Mapping[int, tuple[int, int]]] = None,
    field_laps: Optional[Mapping[int, Sequence[float]]] = None,
    wet_crossover_previous: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Best plan at the end of lap L. Future rows in ``history`` are ignored.

    ``pit_loss_for_lap`` (stop lap -> ms) overrides the cost of a stop by lap; ``sc_strategy``
    uses it for a stop made under a safety car. Default None: unchanged behaviour.

    ``box_this_lap`` follows ``pit_window.decide``: with a calibration
    (``pit_window.load_for_model()``) only when staying out is predicted to cost
    more than the calibrated threshold, or a stop is mandatory; without one,
    when stopping this lap is the cheapest plan (``cheapest_is_box_now``).
    BOX is withheld until the current stint has run ``EARLY_STINT_LAPS`` unless
    the stop is mandatory. ``previous_call`` is last lap's window call.
    ``cars`` / ``player_index`` attach a green-flag rejoin estimate; they do not
    change plan costs (measured pit loss already includes typical traffic).
    ``next_stint`` (``next_stint.fit_next_stint`` on earlier races) replaces the
    new-stint slope and ``fresh_pace`` (``fresh_pace.fit_fresh_pace``) its fresh
    pace (see ``engineer_stint_models``); wear stays phase5_v2.

    ``wing_by_lap`` (lap -> front-wing %) sets the anchor laps' damage, and the
    current damage when ``damage`` is not given. ``pit_loss`` is
    ``pit_loss.pit_loss_for(...)`` output; without it every stop costs PIT_LOSS_MS.
    ``pit_context`` is the game data at the end of lap L (``pit_context.load_pit_context``):
    its tyre sets replace the compound assumption and limit plans to real sets.
    """
    pit_info = pit_loss or {"pit_loss_ms": PIT_LOSS_MS, "source": "fixed_default", "reliability": "default", "n_stops": 0}
    seen = [s for s in history if s.lap_number <= current.lap_number]
    out: dict[str, Any] = {
        "sim_version": SIM_VERSION,
        "model_version": prior.model_version,
        "session_uid": str(current.session_uid),
        "lap_number": current.lap_number,
        "total_laps": int(total_laps),
        "box_lap_if_now": current.lap_number + 1,
    }
    state = build_state(
        current,
        seen,
        prior,
        total_laps=int(total_laps),
        track_id=track_id,
        allow_provisional=True,
    )
    provisional = not clean_stint_laps(seen, current)
    if state is None:
        out.update(available=False, reason="no clean lap in the current stint yet")
        return to_jsonable(out)
    code = current.compound_at_start
    used = {int(s.compound_at_start) for s in seen if s.compound_at_start is not None}
    from telemetry.wet_crossover import maybe_apply_wet_crossover, wet_candidates_active

    include_wet = wet_candidates_active(weather, weather_snapshot, field_tyres, current_compound=code)
    tyres = tyre_choice(code, compounds, pit_context, include_wet=include_wet)
    cands = tyres["compounds"]
    dmg = damage or Damage()
    if wing_by_lap is not None:
        anchor_laps = clean_stint_laps(seen, current)[-ANCHOR_LAPS:]
        anchor_pct = (
            sum(wing_by_lap.get(s.lap_number, 0.0) for s in anchor_laps) / len(anchor_laps)
            if anchor_laps
            else 0.0
        )
        now_pct = dmg.front_wing_pct if damage is not None else wing_by_lap.get(current.lap_number, 0.0)
        dmg = replace(dmg, front_wing_pct=now_pct, anchor_front_wing_pct=anchor_pct)
    stint_models, fresh_source = None, prior.model_version
    if next_stint is not None or fresh_pace is not None:
        stint_models, fresh_source = engineer_stint_models(
            state, prior, cands, observed_current_stint(seen, current), next_stint, fresh_pace,
            current_code=current.compound_at_start,
        )
    rule = resolve_compound_rule(
        total_laps=total_laps,
        session_type=session_type,
        track_id=track_id,
        weather=weather,
        current_compound=code,
        override=compound_rule,
    )
    out.update(
        compound_rule=rule["status"],
        compound_rule_source=rule["source"],
        min_stint_laps=rule["min_stint_laps"],
        min_stint_role=rule["min_stint_role"],
    )
    plans = enumerate_plans(
        state,
        prior,
        total_laps=total_laps,
        current_compound=code,
        used_compounds=used,
        compounds=cands,
        damage=dmg,
        max_stops=max_stops,
        pit_loss_ms=float(pit_info["pit_loss_ms"]),
        set_wear=tyres["set_wear"],
        set_life=tyres["set_life"],
        stint_models=stint_models,
        pit_loss_for_lap=pit_loss_for_lap,
        compound_rule=rule["status"],
        min_stint_laps=int(rule["min_stint_laps"]),
    )
    inputs = {
        "compounds": tyres["source"],
        "set_wear": TELEMETRY if tyres["set_wear"] is not None else ASSUMPTION,
        "pit_loss": ASSUMPTION if pit_info.get("source") == "fixed_default" else LEARNED,
        "degradation": LEARNED,
        "compound_pace": ASSUMPTION,
        "wear_cliff": ASSUMPTION,
    }
    out.update(
        inputs=inputs,
        next_stint_model=prior.model_version if next_stint is None else next_stint.version,
        fresh_pace_model=fresh_source,
        tyre_sets=tyres["summary"],
        game=game_estimates(current, pit_context, state, prior, cands),
    )
    if not plans:
        out.update(available=False, reason="no feasible plan (race over or no compound candidates)")
        return to_jsonable(out)
    best = plans[0]
    alternatives = _distinct(plans, N_ALTERNATIVES + 1)[1:]
    box_now = current.lap_number + 1
    best_box_now = next((p for p in plans if p.stops and p.stops[0][0] == box_now), None)
    best_stay = next((p for p in plans if not p.stops or p.stops[0][0] > box_now), None)
    box_vs = (
        None
        if best_box_now is None or best_stay is None
        else best_box_now.timing_total_ms() - best_stay.timing_total_ms()
    )
    window = pit_window.decide(
        pit_window.cost_curve(plans),
        current.lap_number,
        total_laps,
        window_calibration,
        previous_call=previous_call,
        box_now_vs_stay_ms=box_vs,
    )
    lis = current.lap_in_stint
    too_early = lis is not None and int(lis) < EARLY_STINT_LAPS
    # A five-lap race never reaches the early-stint age before the last legal
    # pit entry, so the guard would ban every optional repair. Longer races
    # keep it, including a mandatory compound stop which is already exempt.
    short_race = int(total_laps) <= STANDARD_SHORT_RACE_LAPS
    cheapest_now = bool(best.stops and best.stops[0][0] == box_now)
    if too_early and window.get("reason") != "mandatory" and not short_race:
        if window.get("call") == "BOX":
            window = {**window, "call": "STAY_OUT", "reason": "early_stint"}
        elif window.get("call") == "STAY_OUT" and cheapest_now:
            window = {**window, "reason": "early_stint"}
    wet_memory = None
    wet_trace = None
    if include_wet:
        baseline_ms = float(state.anchor_ms) if state.anchor_ms is not None else None
        window, best, wet_memory, wet_trace = maybe_apply_wet_crossover(
            window=window,
            best=best,
            live_lap=current.lap_number,
            total_laps=int(total_laps),
            current_compound=code,
            weather=weather,
            weather_snapshot=weather_snapshot,
            field_tyres=field_tyres,
            field_laps=field_laps,
            player_index=player_index,
            history=seen,
            baseline_ms=baseline_ms,
            pit_context=pit_context,
            previous_state=wet_crossover_previous,
        )
    inputs["box_threshold"] = LEARNED if window["calibrated"] else ASSUMPTION
    rejoin = None
    if cars is not None and player_index is not None:
        from telemetry.track_position import estimate_rejoin

        rejoin = estimate_rejoin(
            cars, int(player_index), float(pit_info["pit_loss_ms"]) / 1000.0, period="green"
        )
    out.update(
        available=True,
        provisional=provisional,
        compounds_considered=[{"compound": c, "compound_name": compound_label(c)} for c in cands],
        compounds_used=sorted(used),
        pit_loss=pit_info,
        damage={
            "front_wing_pct": dmg.front_wing_pct,
            "anchor_front_wing_pct": dmg.anchor_front_wing_pct,
            "ms_per_pct": dmg.ms_per_pct,
            "unrepaired_ms_per_lap": dmg.lap_delta_ms(False),
            "repaired_ms_per_lap": dmg.lap_delta_ms(True),
            "repair_ms": dmg.repair_ms(),
        },
        box_this_lap=window["call"] == "BOX",
        cheapest_is_box_now=cheapest_now,
        pit_window=window,
        rejoin=rejoin,
        wet_crossover=wet_trace,
        wet_crossover_state=wet_memory,
        best=best.to_json(),
        margin_to_next_ms=(alternatives[0].total_ms - best.total_ms) if alternatives else None,
        margin_to_next_lap_ms=(plans[1].total_ms - best.total_ms) if len(plans) > 1 else None,
        best_if_box_now=None if best_box_now is None else best_box_now.to_json(),
        best_if_stay_out=None if best_stay is None else best_stay.to_json(),
        box_now_vs_stay_ms=box_vs,
        alternatives=[p.to_json() for p in alternatives],
        n_plans=len(plans),
        state={
            "slope_ms_per_lap": state.slope_ms_per_lap,
            "wear_rate_pct": state.wear_rate_pct,
            "wear_end_pct": state.wear_end_pct,
            "fuel_end_kg": state.fuel_end_kg,
        },
        cost_basis=_cost_basis(
            state,
            prior,
            lap=current.lap_number,
            total_laps=int(total_laps),
            current_compound=code,
            compounds=cands,
            stint_models=stint_models,
            pit_loss_ms=float(pit_info["pit_loss_ms"]),
            pit_loss_source=str(pit_info.get("source") or "fixed_default"),
            min_stint_laps=int(rule["min_stint_laps"]),
            compound_rule=str(rule["status"]),
            tyre_labels=_tyre_labels(pit_context),
            damage_unrepaired_ms=dmg.lap_delta_ms(False),
            damage_repaired_ms=dmg.lap_delta_ms(True),
            repair_ms=dmg.repair_ms(),
        ),
        tyre_labels=_tyre_labels(pit_context),
    )
    return to_jsonable(out)


def cost_explicit_stops(
    basis: Mapping[str, Any],
    stops: Sequence[tuple[int, int]],
    *,
    repair: bool = False,
) -> Optional[dict[str, Any]]:
    """Cost one named plan with the same stint functions the live simulator uses.

    Fuel is omitted. It is the same additive term for every plan that covers
    the same remaining laps, so it does not change the difference. The result
    is remaining-race cost from the end of ``basis["lap"]``, not elapsed time.
    """
    lap = int(basis["lap"])
    total = int(basis["total_laps"])
    if any(int(p) <= lap or int(p) >= total for p, _ in stops):
        return None
    ordered = [int(p) for p, _ in stops]
    if ordered != sorted(ordered) or len(ordered) != len(set(ordered)):
        return None
    bounds = [lap] + ordered + [total]
    min_stint = int(basis.get("min_stint_laps") or 1)
    stint_counts = [stint_lap_count(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)]
    if any(n < min_stint for n in stint_counts[1:]):
        return None
    state = SimpleNamespace(
        tyre_age_at_start=float(basis["tyre_age_at_start"]),
        anchor_ms=float(basis["anchor_ms"]),
        slope_ms_per_lap=float(basis["slope_ms_per_lap"]),
        anchor_age=float(basis["anchor_age"]),
        wear_end_pct=basis.get("wear_end_pct"),
        wear_rate_pct=float(basis["wear_rate_pct"]),
    )
    n_cur = stint_counts[0]
    current_ms, wear_end, cliff = current_stint_cost(state, n_cur)
    laps_ms = current_ms
    new_ms = 0.0
    wears: list[Optional[float]] = [wear_end]
    raw_models = basis.get("models") if isinstance(basis.get("models"), dict) else {}
    for index, (_pit, code) in enumerate(stops):
        n = stint_counts[index + 1]
        model_raw = raw_models.get(str(int(code))) or raw_models.get(int(code))
        if not isinstance(model_raw, dict):
            return None
        model = StintModel(
            int(code),
            float(model_raw["fresh_ms"]),
            float(model_raw["slope_ms"]),
            float(model_raw["wear_rate_pct"]),
        )
        laps_i, wear_i, cliff_i = new_stint_cost(model, n, 0.0)
        laps_ms += laps_i
        new_ms += laps_i
        cliff += cliff_i
        wears.append(wear_i)
    pit_ms = len(stops) * float(basis["pit_loss_ms"])
    if repair:
        pit_ms += float(basis.get("repair_ms") or 0.0)
    damage_rate = float(basis.get("damage_repaired_ms") or 0.0) if repair else float(basis.get("damage_unrepaired_ms") or 0.0)
    after_first_stop = sum(stint_counts[1:]) if stops else 0
    damage_ms = float(basis.get("damage_unrepaired_ms") or 0.0) * n_cur + damage_rate * after_first_stop
    cliff_ms = cliff * CLIFF_PENALTY_MS_PER_LAP
    total_ms = laps_ms + pit_ms + damage_ms + cliff_ms
    return {
        "stops": [{"lap": int(p), "compound": int(c)} for p, c in stops],
        "total_ms": total_ms,
        "laps_ms": laps_ms,
        "current_stint_ms": current_ms,
        "new_stint_ms": new_ms,
        "pit_ms": pit_ms,
        "damage_ms": damage_ms,
        "cliff_ms": cliff_ms,
        "stint_wear_end": wears,
        "cliff_laps": cliff,
    }


def _cost_basis(
    state: LiveState,
    prior: StrategyPrior,
    *,
    lap: int,
    total_laps: int,
    current_compound: Optional[int],
    compounds: Sequence[int],
    stint_models: Optional[dict[int, StintModel]],
    pit_loss_ms: float,
    pit_loss_source: str,
    min_stint_laps: int,
    compound_rule: str,
    tyre_labels: dict[int, str],
    damage_unrepaired_ms: float,
    damage_repaired_ms: float,
    repair_ms: float,
) -> dict[str, Any]:
    models: dict[str, dict[str, float]] = {}
    for code in compounds:
        model = (stint_models or {}).get(int(code)) or new_stint_model(state, prior, int(code))
        models[str(int(code))] = {
            "fresh_ms": model.fresh_ms,
            "slope_ms": model.slope_ms,
            "wear_rate_pct": model.wear_rate_pct,
        }
    return {
        "lap": int(lap),
        "total_laps": int(total_laps),
        "anchor_ms": state.anchor_ms,
        "anchor_age": state.anchor_age,
        "tyre_age_at_start": state.tyre_age_at_start,
        "slope_ms_per_lap": state.slope_ms_per_lap,
        "wear_end_pct": state.wear_end_pct,
        "wear_rate_pct": state.wear_rate_pct,
        "current_compound": None if current_compound is None else int(current_compound),
        "pit_loss_ms": float(pit_loss_ms),
        "pit_loss_source": pit_loss_source,
        "min_stint_laps": int(min_stint_laps),
        "compound_rule": compound_rule,
        "model_version": prior.model_version,
        "models": models,
        "tyre_labels": {str(k): v for k, v in tyre_labels.items()},
        "damage_unrepaired_ms": float(damage_unrepaired_ms),
        "damage_repaired_ms": float(damage_repaired_ms),
        "repair_ms": float(repair_ms),
        "fuel_note": "Fuel is omitted from both totals because it is the same over the same remaining laps.",
    }


def _tyre_labels(ctx: Optional[PitContext]) -> dict[int, str]:
    """Actual compound code to the race's own name: softs, mediums, hards, inters or wets.

    Only compounds present in this race's tyre sets are labelled. The name comes
    from the game's visual compound, so a C3 can be the soft one weekend and the
    hard the next. It does not change any plan cost.
    """
    if ctx is None:
        return {}
    labels: dict[int, str] = {}
    for tyre in ctx.tyre_sets:
        name = tyre_label(tyre.visual_compound)
        if name and tyre.compound not in labels:
            labels[tyre.compound] = name
    return labels


@dataclass
class PlanForPitState:
    """Snapshot at end of lap L for a pure what-if pit query (no LLM)."""

    live_state: LiveState
    prior: Optional[StrategyPrior]
    lap_number: int
    total_laps: int
    current_compound: Optional[int]
    used_compounds: set[int]
    compounds: Sequence[int]
    compound_rule: str
    min_stint_laps: int
    pit_loss_ms: float
    damage: Damage = field(default_factory=Damage)
    stint_models: Optional[dict[int, StintModel]] = None
    set_wear: Optional[dict[int, list[float]]] = None
    set_life: Optional[dict[int, list[Optional[int]]]] = None
    pit_loss_for_lap: Optional[Callable[[int], float]] = None
    baseline_total_ms: Optional[float] = None
    window_calibration: Optional[pit_window.Calibration] = None
    wear_worst_end_pct: Optional[float] = None
    prior_source: str = "joblib"


_COMPOUND_TOKEN_PATTERNS: dict[str, int] = {
    "c0": 21,
    "c1": 20,
    "c2": 19,
    "c3": 18,
    "c4": 17,
    "c5": 16,
    "c6": 22,
    "soft": 16,
    "softs": 16,
    "medium": 17,
    "mediums": 17,
    "hard": 18,
    "hards": 18,
    "inter": 7,
    "intermediate": 7,
    "inters": 7,
    "intermediates": 7,
    "wet": 8,
    "wets": 8,
    "morbida": 16,
    "morbide": 16,
    "media": 17,
    "medie": 17,
    "dura": 18,
    "dure": 18,
    "intermedia": 7,
    "intermedie": 7,
    "bagnata": 8,
    "bagnato": 8,
    "bagnate": 8,
}
# Global C-codes and wet compounds only; soft/medium/hard names are session-specific (tyre_labels).
_C_TOKEN_TO_ACTUAL_NAMES = frozenset(
    {f"c{i}" for i in range(7)}
    | {"inter", "intermediate", "inters", "intermediates", "intermedia", "intermedie", "wet", "wets", "bagnata", "bagnato", "bagnate"}
)


def parse_compound_token(
    token: Any,
    basis: Mapping[str, Any],
    *,
    tyre_labels: Optional[Mapping[Any, Any]] = None,
) -> Optional[int]:
    if token is None or token == "":
        return None
    try:
        code = int(token)
        return code if code in COMPOUND_NAMES or code in DRY_CODES or code in (7, 8) else code
    except (TypeError, ValueError):
        pass
    raw = str(token).strip().lower().replace(" tyres", "").replace("tyres", "")
    labels = dict(tyre_labels or basis.get("tyre_labels") or {})
    from telemetry.driver_tyre_speech import map_from_labels

    session_map = map_from_labels(labels)
    spoken_actual = session_map.actual_for_spoken(raw)
    if spoken_actual is not None:
        return spoken_actual
    if raw in _COMPOUND_TOKEN_PATTERNS and raw in _C_TOKEN_TO_ACTUAL_NAMES:
        return _COMPOUND_TOKEN_PATTERNS[raw]
    for code, name in labels.items():
        if str(name).lower().rstrip("s") == raw.rstrip("s") or str(name).lower() == raw:
            try:
                return int(code)
            except (TypeError, ValueError):
                continue
    from telemetry.voice_talkback.counterfactual import _compound_code

    return _compound_code(dict(basis), str(token).strip())


def sim_snapshot_from_brief(brief: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    strategy = brief.get("strategy")
    if not isinstance(strategy, Mapping) or not strategy.get("available"):
        return None
    basis = strategy.get("cost_basis")
    if not isinstance(basis, Mapping):
        return None
    fc = brief.get("forecast") if isinstance(brief.get("forecast"), Mapping) else {}
    state_blob = fc.get("state") if fc.get("available") and isinstance(fc.get("state"), Mapping) else {}
    models = basis.get("models") if isinstance(basis.get("models"), Mapping) else {}
    compounds: list[dict[str, Any]] = []
    for key in models:
        try:
            code = int(key)
        except (TypeError, ValueError):
            continue
        compounds.append({"compound": code, "compound_name": compound_label(code)})
    stops = strategy.get("stops") or []
    best = {"stops": stops, "total_ms": basis.get("baseline_total_ms")}
    return {
        "available": True,
        "lap_number": strategy.get("lap") or brief.get("lap"),
        "total_laps": strategy.get("total_laps"),
        "compounds_considered": compounds,
        "compounds_used": list(strategy.get("compounds_used") or basis.get("compounds_used") or []),
        "compound_rule": strategy.get("compound_rule"),
        "min_stint_laps": strategy.get("min_stint_laps"),
        "cost_basis": dict(basis),
        "pit_loss": strategy.get("pit_loss"),
        "best": best,
        "state": dict(state_blob),
    }


def live_state_from_sim_snapshot(sim: Mapping[str, Any]) -> LiveState:
    state_blob = sim.get("state") if isinstance(sim.get("state"), Mapping) else {}
    basis = sim.get("cost_basis") if isinstance(sim.get("cost_basis"), Mapping) else {}
    return LiveState(
        session_uid=0,
        lap_number=int(sim.get("lap_number") or 0),
        softness=None,
        track_temperature=None,
        tyre_age_at_start=float(
            state_blob.get("tyre_age_at_start")
            or state_blob.get("anchor_age")
            or basis.get("anchor_age")
            or 0
        ),
        anchor_ms=float(state_blob.get("anchor_ms") or basis.get("anchor_ms") or 90_000),
        anchor_age=float(state_blob.get("anchor_age") or basis.get("anchor_age") or 0),
        anchor_fuel_mid_kg=50.0,
        slope_ms_per_lap=float(state_blob.get("slope_ms_per_lap") or 0),
        slope_prior_ms=float(state_blob.get("slope_ms_per_lap") or 0),
        slope_observed_ms=None,
        n_slope_laps=int(state_blob.get("n_slope_laps") or 0),
        wear_end_pct=state_blob.get("wear_end_pct"),
        wear_rate_pct=float(state_blob.get("wear_rate_pct") or 0),
        wear_prior_pct=float(state_blob.get("wear_rate_pct") or 0),
        n_wear_laps=int(state_blob.get("n_wear_laps") or 0),
        fuel_end_kg=state_blob.get("fuel_end_kg"),
        fuel_rate_kg=None,
    )


def plan_for_pit_state_from_sim(
    sim: Mapping[str, Any],
    live_state: LiveState,
    prior: Optional[StrategyPrior],
    *,
    prior_source: str = "joblib",
) -> Optional[PlanForPitState]:
    if not sim.get("available"):
        return None
    basis = sim.get("cost_basis")
    if not isinstance(basis, dict):
        return None
    try:
        compounds = [int(c["compound"]) for c in sim.get("compounds_considered") or []]
    except (KeyError, TypeError, ValueError):
        compounds = []
    used_raw = sim.get("compounds_used") or []
    used = {int(c) for c in used_raw}
    pit = sim.get("pit_loss") if isinstance(sim.get("pit_loss"), dict) else {}
    best = sim.get("best") if isinstance(sim.get("best"), dict) else {}
    return PlanForPitState(
        live_state=live_state,
        prior=prior,
        lap_number=int(sim["lap_number"]),
        total_laps=int(sim["total_laps"]),
        current_compound=basis.get("current_compound"),
        used_compounds=used,
        compounds=compounds or list(used),
        compound_rule=str(sim.get("compound_rule") or COMPOUND_CHANGE_REQUIRED),
        min_stint_laps=int(sim.get("min_stint_laps") or MIN_STINT_LAPS),
        pit_loss_ms=float(basis.get("pit_loss_ms") or pit.get("pit_loss_ms") or PIT_LOSS_MS),
        wear_worst_end_pct=live_state.wear_end_pct,
        baseline_total_ms=float(best.get("total_ms")) if best.get("total_ms") is not None else None,
        prior_source=prior_source,
    )


def _effective_prior(state: PlanForPitState):
    from telemetry.strategy_model import fit_prior as _fit_prior

    if state.prior is not None:
        return state.prior
    return _fit_prior([])


def _ordinal_tyre_labels(compounds: Sequence[int]) -> dict[str, str]:
    from telemetry.driver_tyre_speech import SessionTyreMap

    tyre_map = SessionTyreMap()
    tyre_map.dry_actuals.update(int(c) for c in compounds)
    return {
        str(code): slot
        for code in compounds
        if (slot := tyre_map.slot_for_actual(int(code))) is not None
    }


def plan_for_pit(
    state: PlanForPitState,
    pit_lap: int,
    compound: Optional[int] = None,
) -> dict[str, Any]:
    """Best legal plan with first stop on ``pit_lap``. Pure; suitable for orchestrator tools."""
    import time

    started = time.perf_counter()
    trace_id = f"pfp-{state.lap_number}-{pit_lap}-{int(started * 1000)}"
    tyre_labels = _ordinal_tyre_labels(state.compounds)
    out: dict[str, Any] = {
        "available": False,
        "pit_lap": int(pit_lap),
        "requested_compound": None if compound is None else int(compound),
        "recommended_compound": None,
        "recommended_compound_name": None,
        "plan": None,
        "stops_remaining": 0,
        "delta_vs_baseline_ms": None,
        "delta_vs_baseline_s": None,
        "wear_worst_end_pct": state.wear_worst_end_pct,
        "wear_projection_end_pct": None,
        "laps_to_worst_cliff": None,
        "uncertainty_ms": None,
        "uncertainty_source": "none",
        "legal": None,
        "requested_feasible": None,
        "explanation": None,
        "best_alternative_compound": None,
        "best_alternative_compound_name": None,
        "best_alternative_plan": None,
        "best_alternative_delta_ms": None,
        "trace": {
            "trace_id": trace_id,
            "engine": "plan_for_pit",
            "model_version": state.prior.model_version if state.prior else "no_prior",
            "prior_source": state.prior_source,
        },
        "tyre_labels": tyre_labels,
    }
    if state.prior_source == "no_prior":
        out["uncertainty_ms"] = float(os.getenv("F1_PLAN_FOR_PIT_NO_PRIOR_UNCERTAINTY_MS", "2500"))
        out["uncertainty_source"] = "no_prior"
    if compound is not None:
        out["requested_compound_name"] = compound_label(int(compound))
    if pit_lap <= state.lap_number:
        out["reason"] = "pit_lap_not_in_future"
        out["trace"]["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return to_jsonable(out)
    if pit_lap >= state.total_laps:
        out["reason"] = "pit_lap_after_finish"
        out["trace"]["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return to_jsonable(out)
    prior = _effective_prior(state)
    plans = enumerate_plans(
        state.live_state,
        prior,
        total_laps=state.total_laps,
        current_compound=state.current_compound,
        used_compounds=state.used_compounds,
        compounds=state.compounds,
        damage=state.damage,
        pit_loss_ms=state.pit_loss_ms,
        stint_models=state.stint_models,
        set_wear=state.set_wear,
        set_life=state.set_life,
        pit_loss_for_lap=state.pit_loss_for_lap,
        compound_rule=state.compound_rule,
        min_stint_laps=state.min_stint_laps,
    )
    if not plans:
        out["reason"] = "no_feasible_plan"
        out["trace"]["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return to_jsonable(out)
    baseline_ms = state.baseline_total_ms if state.baseline_total_ms is not None else plans[0].total_ms
    forced = [p for p in plans if p.stops and int(p.stops[0][0]) == int(pit_lap)]
    if compound is not None:
        forced = [p for p in forced if int(p.stops[0][1]) == int(compound)]
    if not forced:
        explanation: Optional[str] = None
        at_lap = [p for p in plans if p.stops and int(p.stops[0][0]) == int(pit_lap)]
        cap = plan_wear_cap_pct()
        requested_feasible = False
        with_compound: list[Plan] = []
        if compound is not None:
            if not _rule_ok(
                state.used_compounds,
                [int(compound)],
                compound_rule=state.compound_rule,
            ):
                explanation = (
                    f"{compound_label(compound)} violates the two-compound rule "
                    f"({state.compound_rule})."
                )
            else:
                with_compound = [p for p in at_lap if int(p.stops[0][1]) == int(compound)]
                if with_compound:
                    worst = _max_stint_wear_pct(with_compound[0])
                    if worst > cap:
                        explanation = (
                            f"{compound_label(compound)} would exceed wear cap by "
                            f"{worst - cap:.1f}% (cap {cap:.0f}%, cliff {WEAR_CLIFF_PCT:.0f}%)."
                        )
                    else:
                        explanation = f"No feasible plan stops on {compound_label(compound)} at lap {pit_lap}."
                else:
                    explanation = f"No plan uses {compound_label(compound)} at lap {pit_lap}."
            requested_feasible = bool(with_compound) if compound is not None else False
            legal_at = [p for p in at_lap if int(p.stops[0][1]) != int(compound)] if compound is not None else at_lap
            if legal_at:
                rec = min(legal_at, key=lambda p: p.total_ms)
                code = int(rec.stops[0][1])
                delta = rec.total_ms - baseline_ms
                out["best_alternative_compound"] = code
                out["best_alternative_compound_name"] = compound_label(code)
                out["best_alternative_plan"] = rec.to_json()
                out["best_alternative_delta_ms"] = round(delta, 1)
                out["trace"]["cap_penalty_ms"] = float(rec.cap_penalty_ms)
                extra = f" Best alternative is {compound_label(code)}, delta {delta / 1000.0:+.1f} s."
                explanation = (explanation or "Requested compound not feasible at this pit lap.") + extra
        else:
            explanation = explanation or "No plan stops at this pit lap."
        out.update(
            available=True,
            reason="no_legal_plan_at_pit_lap",
            legal=False if compound is not None else None,
            requested_feasible=requested_feasible if compound is not None else None,
            explanation=explanation,
        )
        out["trace"]["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return to_jsonable(out)
    best = min(forced, key=lambda p: p.total_ms)
    rec_code = int(best.stops[0][1])
    wears = [w for w in best.stint_wear_end if w is not None]
    wear_end = max(wears) if wears else None
    remaining_laps = (
        stint_lap_count(state.lap_number, state.total_laps)
        if not best.stops
        else stint_lap_count(int(best.stops[-1][0]), state.total_laps)
    )
    cliff_laps = _cliff_laps(wear_end, state.live_state.wear_rate_pct, remaining_laps)
    delta = best.total_ms - baseline_ms
    target = best.stops[0][0] if best.stops else None
    unc_ms: Optional[float] = None
    if state.window_calibration is not None and target is not None:
        base_target = plans[0].stops[0][0] if plans[0].stops else None
        if base_target is not None:
            unc_ms = state.window_calibration.u(abs(int(pit_lap) - int(base_target)))
            out["uncertainty_source"] = "pit_window_calibration"
    req_ok = compound is None or int(rec_code) == int(compound)
    out.update(
        available=True,
        legal=True,
        requested_feasible=req_ok,
        explanation=f"{compound_label(rec_code)} at lap {pit_lap}: delta {delta / 1000.0:+.1f} s vs baseline.",
        recommended_compound=rec_code,
        recommended_compound_name=compound_label(rec_code),
        plan=best.to_json(),
        stops_remaining=len(best.stops),
        delta_vs_baseline_ms=round(delta, 1),
        delta_vs_baseline_s=round(delta / 1000.0, 3),
        wear_projection_end_pct=wear_end,
        laps_to_worst_cliff=cliff_laps,
        uncertainty_ms=unc_ms,
        manage_notes=_manage_notes(best, state),
    )
    out["trace"]["cap_penalty_ms"] = float(best.cap_penalty_ms)
    out["trace"]["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
    out["trace"]["n_plans_considered"] = len(forced)
    return to_jsonable(out)


def _manage_notes(plan: Plan, state: PlanForPitState) -> list[str]:
    notes: list[str] = []
    if "wear_above_cliff" in plan.flags:
        notes.append("wear_cliff_risk")
    if plan.repair_front_wing:
        notes.append("wing_repair_in_plan")
    if state.wear_worst_end_pct is not None and state.wear_worst_end_pct >= WEAR_CLIFF_PCT * 0.85:
        notes.append("manage_worst_corner_wear")
    w = plan.stint_wear_end[-1] if plan.stint_wear_end else None
    if w is not None and w >= WEAR_CLIFF_PCT * 0.8:
        notes.append("final_stint_wear")
    return notes


def is_real_tyre_stop(previous: LapSnapshot, current: LapSnapshot) -> bool:
    """True when the car is on a new tyre stint (compound change or age reset)."""
    if previous.compound_at_start is not None and current.compound_at_start is not None:
        if int(previous.compound_at_start) != int(current.compound_at_start):
            return True
    if previous.tyre_age_at_start is not None and current.tyre_age_at_start is not None:
        if int(current.tyre_age_at_start) < int(previous.tyre_age_at_start):
            return True
    return False


def build_new_plan_event(
    *,
    lap_number: int,
    compound_at_start: Optional[int],
    strategy: Optional[Mapping[str, Any]],
    sim: Optional[Mapping[str, Any]],
) -> Optional[dict[str, Any]]:
    """Concise payload for the radio layer after an unannounced stop."""
    if not strategy or not strategy.get("available"):
        return None
    if sim is not None and not sim.get("available"):
        return None
    plan = strategy.get("plan")
    stops = []
    best = (sim or {}).get("best") if isinstance(sim, dict) else None
    if isinstance(best, dict):
        stops = best.get("stops") or []
    wear_end = strategy.get("wear_end_pct")
    if wear_end is None and isinstance(sim, dict):
        best_wear = (sim.get("best") or {}).get("stint_wear_end")
        if isinstance(best_wear, list) and best_wear:
            try:
                wear_end = float(best_wear[-1])
            except (TypeError, ValueError):
                wear_end = None
    labels = (sim or {}).get("tyre_labels") if isinstance(sim, dict) else {}
    return to_jsonable(
        {
            "kind": "phase5_new_plan",
            "lap": lap_number,
            "compound": compound_at_start,
            "compound_name": compound_label(compound_at_start),
            "tyre_labels": labels,
            "provisional": bool((sim or {}).get("provisional")),
            "plan_text": plan or plan_text(best),
            "target_lap": strategy.get("target_lap"),
            "stops_remaining": len(stops),
            "call": strategy.get("call"),
            "manage": _manage_notes_from_brief(strategy, sim),
            "wear_projection_end_pct": wear_end,
        }
    )


def _manage_notes_from_brief(strategy: Mapping[str, Any], sim: Optional[Mapping[str, Any]]) -> list[str]:
    notes: list[str] = []
    if strategy.get("mandatory_stop"):
        notes.append("mandatory_stop_pending")
    flags = []
    if isinstance(sim, dict) and isinstance(sim.get("best"), dict):
        flags = list(sim["best"].get("flags") or [])
    if "wear_above_cliff" in flags:
        notes.append("wear_cliff_risk")
    return notes


def new_plan_radio_line(event: Mapping[str, Any], *, labels: Optional[Mapping[Any, Any]] = None) -> str:
    from telemetry.driver_tyre_speech import driver_compound_name, driver_facing_plan_line, resolve_map
    from telemetry.voice_talkback.fast_path import clamp_spoken

    tyre_map = resolve_map(strategy={"cost_basis": {"tyre_labels": labels or {}}})
    if labels:
        tyre_map.ingest_labels(labels)
    actual = event.get("compound")
    try:
        actual_int = int(actual) if actual is not None else None
    except (TypeError, ValueError):
        actual_int = None
    name = driver_compound_name(actual_int, labels=labels, style="speech")
    if not name:
        legacy = event.get("compound_name") or compound_label(event.get("compound"))
        from telemetry.driver_tyre_speech import actual_from_c_label, driver_compound_name as _dcn

        legacy_actual = actual_from_c_label(str(legacy or "")) if legacy else None
        name = _dcn(legacy_actual, labels=labels, style="speech") if legacy_actual else None
    plan_raw = event.get("plan_text") or "updated plan"
    plan = driver_facing_plan_line(plan_raw, labels=labels) if plan_raw != "updated plan" else plan_raw
    prov = " Provisional." if event.get("provisional") else ""
    stops = event.get("stops_remaining")
    wear = event.get("wear_projection_end_pct")
    wanted_raw = event.get("driver_intent_compound")
    wanted = wanted_raw
    if wanted_raw:
        from telemetry.driver_tyre_speech import actual_from_c_label, driver_compound_name as _driver_name

        wanted_actual = actual_from_c_label(str(wanted_raw))
        wanted_name = _driver_name(wanted_actual, labels=labels, style="speech") if wanted_actual else None
        if not wanted_name and str(wanted_raw).lower() in ("soft", "medium", "hard", "softs", "mediums", "hards", "inters", "wets"):
            wanted_name = str(wanted_raw).strip().lower()
        wanted = wanted_name or wanted_raw
    parts = ["Stop confirmed."]
    if wanted and name:
        parts.append(f"As you wanted, {wanted}.")
    elif name:
        parts.append(f"on {name}.")
    if stops == 0 or plan == "no stop":
        parts.append("Run to the end.")
    elif plan and plan != "updated plan":
        parts.append(f"Plan: {plan}.")
    else:
        parts.append("Phase 5 plan updated.")
    if wear is not None:
        try:
            parts.append(f"Stint end wear about {float(wear):.0f}%.")
        except (TypeError, ValueError):
            pass
    if stops is not None and stops > 0:
        parts.append(f"{int(stops)} stop(s) still in plan.")
    line = " ".join(parts) + prov
    return clamp_spoken(line.strip())


def plan_text(plan: Optional[dict[str, Any]]) -> Optional[str]:
    """Spoken-style plan, e.g. "lap 32 C4, lap 51 C4, new wing"."""
    if not plan:
        return None
    if not plan["stops"]:
        return "no stop"
    text = ", ".join(f"lap {s['lap']} {s['compound_name']}" for s in plan["stops"])
    return text + (", new wing" if plan.get("repair_front_wing") else "")


def brief_strategy(sim: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Compact simulator output for the race brief and radio."""
    if not sim or not sim.get("available"):
        return {"available": False, "reason": (sim or {}).get("reason")}
    best = sim["best"]
    stops = best.get("stops") or []
    code = stops[0].get("compound") if stops else None
    labels = sim.get("tyre_labels") if isinstance(sim.get("tyre_labels"), dict) else {}
    spoken = labels.get(str(code)) if code is not None else None
    alt = (sim.get("alternatives") or [None])[0]
    margin = sim.get("margin_to_next_ms")
    box_vs = sim.get("box_now_vs_stay_ms")
    w = sim.get("pit_window") or {}
    basis = sim.get("cost_basis") if isinstance(sim.get("cost_basis"), dict) else {}
    from telemetry.driver_tyre_speech import driver_plan_text
    from telemetry.prerace_strategy import describe_stints
    label_map = labels if isinstance(labels, dict) else {}

    try:
        remaining: Optional[list[dict[str, Any]]] = describe_stints(
            int(sim["lap_number"]),
            int(sim["total_laps"]),
            basis.get("current_compound"),
            [(int(s["lap"]), int(s["compound"])) for s in stops],
        )
    except (KeyError, TypeError, ValueError):
        remaining = None
    return {
        "available": True,
        "lap": sim["lap_number"],
        "total_laps": sim["total_laps"],
        "box_this_lap": bool(sim["box_this_lap"]),
        "call": w.get("call"),
        "call_reason": w.get("reason"),
        "callout": pit_window.callout(w),
        "pit_window": None
        if not w.get("window")
        else {
            "first_lap": w["window"]["first_lap"],
            "last_lap": w["window"]["last_lap"],
            "laps": [int(lap) for lap in (w["window"].get("laps") or [])],
        },
        "target_lap": w.get("target_lap"),
        "recommended_compound": stops[0].get("compound_name") if stops else None,
        "recommended_tyre": spoken,
        "mandatory_stop": w.get("mandatory_stop"),
        "last_feasible_stop_lap": w.get("last_feasible_stop_lap"),
        "delay_cost_s": None if w.get("delay_cost_ms") is None else round(w["delay_cost_ms"] / 1000.0, 1),
        "box_threshold_s": None if w.get("box_threshold_ms") is None else round(w["box_threshold_ms"] / 1000.0, 2),
        "box_threshold_source": w.get("box_threshold_source"),
        "plan": plan_text(best),
        "driver_plan": driver_plan_text(best, labels=label_map),
        "stops": [
            {"lap": s["lap"], "compound": s.get("compound"), "compound_name": s["compound_name"]} for s in best["stops"]
        ],
        # Remaining race from the end of ``lap``: the first entry is only the rest of the current stint.
        "stints": remaining,
        "repair_front_wing": best.get("repair_front_wing", False),
        "alternative": plan_text(alt),
        "driver_alternative": driver_plan_text(alt, labels=label_map) if alt else None,
        "alternative_loss_s": None if margin is None else round(margin / 1000.0, 1),
        "box_now_vs_stay_s": None if box_vs is None else round(box_vs / 1000.0, 1),
        "compound_rule": sim.get("compound_rule"),
        "compound_rule_source": sim.get("compound_rule_source"),
        "min_stint_laps": sim.get("min_stint_laps"),
        "min_stint_role": sim.get("min_stint_role"),
        "if_box_now": plan_text(sim.get("best_if_box_now")),
        "front_wing_pct": (sim.get("damage") or {}).get("front_wing_pct"),
        "pit_loss": sim.get("pit_loss"),
        "inputs": sim.get("inputs"),
        "next_stint_model": sim.get("next_stint_model"),
        "fresh_pace_model": sim.get("fresh_pace_model"),
        "compounds": [c["compound_name"] for c in sim.get("compounds_considered") or []],
        "tyre_sets": sim.get("tyre_sets"),
        "game": sim.get("game"),
        "rejoin": sim.get("rejoin"),
        "cost_basis": sim.get("cost_basis"),
        "wet_crossover": sim.get("wet_crossover"),
    }


def brief_forecast(fc: Optional[dict[str, Any]], total_laps: Optional[int] = None) -> dict[str, Any]:
    """Compact multi-horizon forecast: per horizon lap time, wear, fuel; tyre life and fuel margin."""
    if not fc or not fc.get("available"):
        return {"available": False}
    state = fc["state"]
    out: dict[str, Any] = {"available": True, "lap": fc["lap_number"], "horizons": {}}
    for h, block in fc["horizons"].items():
        out["horizons"][h] = {
            "target_lap": block["target_lap"],
            "mean_lap_s": round(block["mean_lap_ms"] / 1000.0, 3),
            "wear_end_pct": None if block["wear_end_pct"] is None else round(block["wear_end_pct"], 1),
            "fuel_end_kg": None if block["fuel_end_kg"] is None else round(block["fuel_end_kg"], 2),
            "flags": block["flags"],
        }
    wear, rate = state.get("wear_end_pct"), state.get("wear_rate_pct")
    out["tyre_laps_to_cliff"] = (
        int((WEAR_CLIFF_PCT - wear) // rate) if wear is not None and rate and rate > 0 else None
    )
    fuel, burn = state.get("fuel_end_kg"), state.get("fuel_rate_kg")
    out["fuel_laps_left"] = round(fuel / burn, 1) if fuel is not None and burn and burn > 0 else None
    out["fuel_margin_laps"] = (
        None
        if out["fuel_laps_left"] is None or total_laps is None
        else round(out["fuel_laps_left"] - (int(total_laps) - fc["lap_number"]), 1)
    )
    out["slope_ms_per_lap"] = round(state["slope_ms_per_lap"], 1)
    out["wear_rate_pct"] = round(rate, 3) if rate is not None else None
    return out


def _distinct(plans: Sequence[Plan], n: int) -> list[Plan]:
    """Best plan per stop count / compound sequence, so "a lap later" is not an alternative."""
    seen: set[tuple] = set()
    out: list[Plan] = []
    for p in plans:
        key = (len(p.stops), tuple(c for _l, c in p.stops), p.repair_front_wing)
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
        if len(out) >= n:
            break
    return out


# --------------------------------------------------------------------------- damage cost

DAMAGE_FILE = "damage_cost.json"
DAMAGE_OUTLIER_MS = 5000.0

WING_SQL = """
SELECT l.session_uid, l.vehicle_idx, l.lap_number,
       MIN(cd.front_wing_damage), MAX(cd.front_wing_damage)
FROM lap l
JOIN car_damage cd
  ON cd.session_uid = l.session_uid AND cd.vehicle_idx = l.vehicle_idx
 AND cd.session_time BETWEEN l.session_time_start AND l.session_time_end
GROUP BY l.session_uid, l.vehicle_idx, l.lap_number
"""


@dataclass(frozen=True)
class LapWing:
    min_pct: float
    max_pct: float

    @property
    def steady(self) -> bool:
        """Same damage for the whole lap (the incident lap itself is excluded)."""
        return self.min_pct == self.max_pct


def load_lap_wing_damage(session_uid: Optional[int] = None) -> dict[tuple[int, int, int], LapWing]:
    from telemetry.lap_builder import connect

    sql, params = WING_SQL, ()
    if session_uid is not None:
        sql = WING_SQL.replace("GROUP BY", "WHERE l.session_uid = %s\nGROUP BY")
        params = (int(session_uid),)
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
    finally:
        conn.close()
    return {
        (int(uid), int(vid), int(lap)): LapWing(float(lo or 0), float(hi or 0))
        for uid, vid, lap, lo, hi in rows
    }


@dataclass
class DamageCost:
    """Pace cost of front-wing damage, ms per lap per percentage point."""

    ms_per_pct: float
    se_ms_per_pct: Optional[float]
    n_laps: int
    n_damaged_laps: int
    n_identifying_stints: int
    source: str
    train_session_uids: list[str] = field(default_factory=list)

    @property
    def significant(self) -> bool:
        return (
            self.source == "fitted"
            and self.se_ms_per_pct is not None
            and self.ms_per_pct - 2.0 * self.se_ms_per_pct > 0.0
        )

    def effective_ms_per_pct(self) -> float:
        """Fitted value only if clearly above zero (> 2 SE); otherwise the assumption."""
        return self.ms_per_pct if self.significant else DAMAGE_PACE_MS_PER_PCT


def assumed_damage_cost() -> DamageCost:
    return DamageCost(DAMAGE_PACE_MS_PER_PCT, None, 0, 0, 0, "assumed")


def fit_damage_cost(
    snapshots: Sequence[LapSnapshot], wing: dict[tuple[int, int, int], LapWing]
) -> DamageCost:
    """Fixed-effects fit: t_corr = stint level + stint slope * tyre age + beta * wing %.

    beta is identified only by stints where the wing damage changes, i.e.
    damaged vs undamaged laps on the same tyres. Green laps with a steady wing
    value only; laps slower than the stint median + DAMAGE_OUTLIER_MS dropped.
    """
    by_stint: dict[tuple[int, int, int], list[tuple[float, float, float]]] = {}
    for (uid, vid), hist in group_by_car(snapshots).items():
        for s in hist:
            w = wing.get((uid, vid, s.lap_number))
            tc = corrected_time_ms(s)
            if w is None or not w.steady or tc is None or s.stint_id is None:
                continue
            if not is_green_lap(s) or is_start_affected(s, hist) or s.tyre_age_at_start is None:
                continue
            by_stint.setdefault((uid, vid, s.stint_id), []).append((float(s.tyre_age_at_start), tc, w.max_pct))
    stints: list[list[tuple[float, float, float]]] = []
    for rows in by_stint.values():
        med = float(np.median([r[1] for r in rows]))
        kept = [r for r in rows if r[1] <= med + DAMAGE_OUTLIER_MS]
        if len(kept) >= MIN_STINT_LAPS_FOR_SLOPE:
            stints.append(kept)
    identifying = [st for st in stints if len({r[2] for r in st}) > 1]
    uids = sorted({str(s.session_uid) for s in snapshots})
    if not identifying:
        return replace(assumed_damage_cost(), train_session_uids=uids)
    n = sum(len(st) for st in stints)
    k = len(stints)
    X = np.zeros((n, 2 * k + 1))
    y = np.zeros(n)
    i = 0
    for j, st in enumerate(stints):
        ages = np.asarray([r[0] for r in st])
        ages = ages - ages.mean()
        for (_a, tc, pct), age in zip(st, ages):
            X[i, j] = 1.0
            X[i, k + j] = age
            X[i, 2 * k] = pct
            y[i] = tc
            i += 1
    coef, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ coef
    dof = max(1, n - np.linalg.matrix_rank(X))
    sigma2 = float(resid @ resid) / dof
    cov = sigma2 * np.linalg.pinv(X.T @ X)
    beta = float(coef[-1])
    if not math.isfinite(beta):
        return replace(assumed_damage_cost(), train_session_uids=uids)
    return DamageCost(
        ms_per_pct=beta,
        se_ms_per_pct=float(math.sqrt(max(0.0, cov[-1, -1]))),
        n_laps=n,
        n_damaged_laps=sum(1 for st in stints for r in st if r[2] > 0),
        n_identifying_stints=len(identifying),
        source="fitted",
        train_session_uids=uids,
    )


def save_damage_cost(cost: DamageCost, directory: Optional[Path] = None) -> Path:
    payload = {
        **asdict(cost),
        "significant": cost.significant,
        "effective_ms_per_pct": cost.effective_ms_per_pct(),
        "rule": "fitted value used only if ms_per_pct - 2*SE > 0, else DAMAGE_PACE_MS_PER_PCT",
    }
    return write_json((directory or models_dir()) / DAMAGE_FILE, payload)


def load_damage_cost(directory: Optional[Path] = None) -> DamageCost:
    path = (directory or models_dir()) / DAMAGE_FILE
    if not path.exists():
        return assumed_damage_cost()
    raw = json.loads(path.read_text(encoding="utf-8"))
    return DamageCost(**{k: raw[k] for k in DamageCost.__dataclass_fields__ if k in raw})


# --------------------------------------------------------------------------- CLI


def session_total_laps(session_uid: int) -> Optional[int]:
    from telemetry.lap_builder import connect

    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT total_laps_configured FROM session WHERE session_uid = %s", (session_uid,))
            row = cur.fetchone()
    finally:
        conn.close()
    return int(row[0]) if row and row[0] else None


def _describe(plan: dict[str, Any]) -> str:
    if not plan["stops"]:
        return "no stop"
    text = ", ".join(f"L{s['lap']}->{s['compound_name']}" for s in plan["stops"])
    return text + (" +wing" if plan.get("repair_front_wing") else "")


def damage_for(cost: DamageCost, front_wing_pct: float = 0.0) -> Damage:
    return Damage(front_wing_pct=front_wing_pct, ms_per_pct=cost.effective_ms_per_pct())


def _print_damage_cost(cost: DamageCost) -> None:
    se = "—" if cost.se_ms_per_pct is None else f"{cost.se_ms_per_pct:.1f}"
    print(
        f"front-wing cost: {cost.ms_per_pct:.1f} ms/lap per % (SE {se}, {cost.source}); "
        f"{cost.n_damaged_laps} damaged laps, {cost.n_identifying_stints} stints with a damage change, "
        f"{cost.n_laps} laps total -> using {cost.effective_ms_per_pct():.1f} "
        f"({'fitted' if cost.significant else 'assumption, fit not significant'})"
    )


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="PHASE 5 strategy simulator (replay of a stored race).")
    p.add_argument("--session-uid", type=int, default=None)
    p.add_argument("--vehicle-idx", type=int, default=None)
    p.add_argument("--lap", type=int, default=None, help="end of this lap (single decision)")
    p.add_argument("--replay", action="store_true", help="one line per lap")
    p.add_argument("--total-laps", type=int, default=None)
    p.add_argument(
        "--front-wing-damage", type=float, default=None, help="percent at --lap (default: recorded value)"
    )
    p.add_argument("--compounds", type=str, default=None, help="comma-separated codes, e.g. 17,18,19")
    p.add_argument("--fit-damage", action="store_true", help="fit the wing cost on every race and save it")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    snaps = snapshots_from_db()
    wing = load_lap_wing_damage()
    if args.fit_damage:
        cost = fit_damage_cost(snaps, wing)
        _print_damage_cost(cost)
        logger.info("saved %s", save_damage_cost(cost))
        return 0
    if args.session_uid is None:
        logger.error("--session-uid is required (or use --fit-damage)")
        return 1
    race = [s for s in snaps if s.session_uid == args.session_uid]
    if not race:
        logger.error("session %s not found", args.session_uid)
        return 1
    cars = group_by_car(race)
    vid = args.vehicle_idx if args.vehicle_idx is not None else sorted(cars)[0][1]
    hist = sorted(cars[(args.session_uid, vid)], key=lambda s: s.lap_number)
    total = args.total_laps or session_total_laps(args.session_uid) or max(s.lap_number for s in hist)
    others = [s for s in snaps if s.session_uid != args.session_uid]
    prior = fit_prior(others)
    cost = fit_damage_cost(others, wing)
    _print_damage_cost(cost)
    compounds = [int(x) for x in args.compounds.split(",")] if args.compounds else None
    by_lap = {s.lap_number: s for s in hist}
    wing_by_lap = {lap: w.max_pct for (uid, v, lap), w in wing.items() if uid == args.session_uid and v == vid}

    if args.replay:
        actual = [s.lap_number for s in hist if s.pit_this_lap]
        print(f"track={hist[0].track} total_laps={total} actual pit laps={actual}")
        for s in hist:
            r = simulate(
                s,
                hist,
                prior,
                total_laps=total,
                compounds=compounds,
                damage=damage_for(cost, wing_by_lap.get(s.lap_number, 0.0)),
                wing_by_lap=wing_by_lap,
            )
            if not r["available"]:
                print(f"L{s.lap_number:>3}  —  {r['reason']}")
                continue
            margin = r["margin_to_next_ms"]
            fw = r["damage"]["front_wing_pct"]
            print(
                f"L{s.lap_number:>3}  wing={fw:>3.0f}%  box_now={str(r['box_this_lap']):<5}"
                f"  best: {_describe(r['best']):<34}"
                f"  margin={'—' if margin is None else f'{margin / 1000:.1f}s'}"
            )
        return 0

    if args.lap is None or args.lap not in by_lap:
        logger.error("--lap must be a stored lap of this race (or use --replay)")
        return 1
    fw = args.front_wing_damage if args.front_wing_damage is not None else wing_by_lap.get(args.lap, 0.0)
    result = simulate(
        by_lap[args.lap],
        hist,
        prior,
        total_laps=total,
        compounds=compounds,
        damage=damage_for(cost, fw),
        wing_by_lap=wing_by_lap,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
