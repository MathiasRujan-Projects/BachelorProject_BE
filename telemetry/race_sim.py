"""22-car synthetic race used to test shadow strategy without touching real telemetry.

Calibrated from the Singapore race session -4194572955582415123 (read-only):
dry, no safety car, 62 laps, 21 opponents. See
``models/phase8/shadow_undercut_v1/REAL_RACE_CALIBRATION.md``.

Two layers:

* ``CarTruth`` holds the pit plan and the noise draw. That is simulator truth.
* ``observe`` returns only the state after the laps already run, labeled
  ``provenance: synthetic``. It does not include future pit laps.

The model is lap-synchronous: after lap k every car has completed k laps, and
the gap is the difference in cumulative time. That is not a continuous
mid-lap UDP sample.
"""
from __future__ import annotations

import copy
import random
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Measured on non-pit opponent laps at Singapore (descriptive, traffic included).
FIELD_MEDIAN_MS = 97304.0
PLAYER_OFFSET_MS = 96632.0 - FIELD_MEDIAN_MS  # player median vs that field
OFFSET_MIN_MS = -737.0
OFFSET_MAX_MS = 524.0
# Median within-stint slope of lap time on tyre age, opponent laps.
DEGRADATION_MS_PER_LAP = 37.5
# Compound medians minus the C4 median. Confounded with who ran them.
COMPOUND_OFFSET_MS = {16: -908.0, 17: 0.0, 18: 276.0}
# Phase 6 pooled pit loss. Singapore is not in that fit.
PIT_LOSS_MS = 20855.0
# Same 30 ms/kg fuel constant the pace model already uses. Not re-fitted here.
FUEL_EFFECT_MS_PER_KG = 30.0
# Assumptions, not measured on this race.
FUEL_START_KG = 100.0
FUEL_BURN_KG_PER_LAP = 1.4
NOISE_SIGMA_MS = 250.0
NOISE_RHO = 0.35
TRAFFIC_GAP_MS = 800
TRAFFIC_CAP_MS = 700
MIN_STINT = 12
PLAYER_INDEX = 21
N_CARS = 22
SYNTHETIC_UID = 8_100_000_000_000_001
DEFAULT_SEED = 810
DEFAULT_LAPS = 62

# Remove a typical mid-stint age and mid-race fuel from the measured median
# so those terms are not added twice. This base is not a measured zero-fuel lap.
_TYPICAL_AGE = 10.0
_TYPICAL_FUEL_KG = 50.0
BASE_MS = FIELD_MEDIAN_MS - DEGRADATION_MS_PER_LAP * _TYPICAL_AGE - FUEL_EFFECT_MS_PER_KG * _TYPICAL_FUEL_KG


@dataclass
class CarTruth:
    index: int
    is_player: bool
    offset_ms: float
    strategy: str
    pit_laps: Tuple[int, ...]
    compounds: Tuple[int, ...]
    elapsed_ms: float = 0.0
    lap: int = 0
    age: int = 0
    stint: int = 0
    compound: int = 17
    last_lap_ms: int = 0
    pit_status: int = 0
    stops: int = 0
    fuel_kg: float = FUEL_START_KG
    lap_times: List[int] = field(default_factory=list)

    @property
    def driver_id(self) -> int:
        return 10_000 + self.index

    @property
    def team_id(self) -> int:
        return 1 + (self.index % 10)


@dataclass
class RaceSim:
    total_laps: int
    seed: int
    cars: List[CarTruth]
    noise: List[List[float]]
    lap: int = 0
    track_id: int = 12
    track_name: str = "Singapore"
    session_uid: int = SYNTHETIC_UID
    pit_loss_ms: float = PIT_LOSS_MS
    degradation_ms_per_lap: float = DEGRADATION_MS_PER_LAP
    traffic_scale: float = 1.0
    compound_offsets: Dict[int, float] = field(default_factory=lambda: dict(COMPOUND_OFFSET_MS))

    def clone(self) -> "RaceSim":
        return copy.deepcopy(self)

    def player(self) -> CarTruth:
        return self.cars[PLAYER_INDEX]

    def set_player_pits(self, pit_laps: Sequence[int]) -> None:
        """Replace the player's future pit laps. Does not change opponents."""
        car = self.player()
        legal = tuple(sorted(int(p) for p in pit_laps if self.lap < int(p) < self.total_laps))
        car.pit_laps = legal
        # Keep one compound step per remaining stop, starting from the fitted set.
        n_stints = car.stint + 1 + len(legal)
        seq = list(car.compounds[: car.stint + 1])
        while len(seq) < n_stints:
            seq.append(18 if seq[-1] != 18 else 17)
        car.compounds = tuple(seq)
        car.strategy = "counterfactual"


def _strategies(rng: random.Random, total_laps: int) -> List[Tuple[str, Tuple[int, ...], Tuple[int, ...]]]:
    """21 opponent plans plus the player. Pit laps are reproducible from ``rng``."""
    kinds = ["early_one"] * 4 + ["standard_one"] * 4 + ["late_one"] * 3 + ["two_stop"] * 10
    rng.shuffle(kinds)
    kinds.append("two_stop")  # player, index 21

    def jitter(lap: int) -> int:
        return max(MIN_STINT, min(total_laps - MIN_STINT, lap + rng.randint(-2, 2)))

    out = []
    for kind in kinds:
        if kind == "early_one":
            pits = (jitter(22),)
            compounds = (17, 18)
        elif kind == "standard_one":
            pits = (jitter(31),)
            compounds = (17, 18)
        elif kind == "late_one":
            pits = (jitter(40),)
            compounds = (16, 18)
        else:
            first = jitter(18)
            second = max(first + MIN_STINT, jitter(40))
            if second >= total_laps:
                second = min(total_laps - 2, first + MIN_STINT)
            pits = (first, second)
            compounds = (16, 17, 18) if rng.random() < 0.25 else (17, 17, 18)
        out.append((kind, pits, compounds))
    return out


def _offsets(rng: random.Random) -> List[float]:
    step = (OFFSET_MAX_MS - OFFSET_MIN_MS) / 20.0
    opponents = [OFFSET_MIN_MS + i * step for i in range(21)]
    rng.shuffle(opponents)
    return opponents + [PLAYER_OFFSET_MS]


def build_sim(
    total_laps: int = DEFAULT_LAPS,
    seed: int = DEFAULT_SEED,
    *,
    pit_loss_ms: float = PIT_LOSS_MS,
    degradation_ms_per_lap: float = DEGRADATION_MS_PER_LAP,
    traffic_scale: float = 1.0,
    c3_offset_ms: Optional[float] = None,
) -> RaceSim:
    if total_laps < 20:
        raise ValueError("total_laps must leave room for a legal stop")
    rng = random.Random(seed)
    plans = _strategies(rng, total_laps)
    offsets = _offsets(rng)
    noise: List[List[float]] = []
    for _ in range(N_CARS):
        series = []
        prev = 0.0
        for _lap in range(total_laps):
            prev = NOISE_RHO * prev + rng.gauss(0.0, NOISE_SIGMA_MS)
            series.append(prev)
        noise.append(series)
    cars = []
    for idx in range(N_CARS):
        kind, pits, compounds = plans[idx]
        cars.append(
            CarTruth(
                index=idx,
                is_player=idx == PLAYER_INDEX,
                offset_ms=offsets[idx],
                strategy=kind,
                pit_laps=pits,
                compounds=compounds,
                compound=compounds[0],
            )
        )
    compounds = dict(COMPOUND_OFFSET_MS)
    if c3_offset_ms is not None:
        compounds[18] = float(c3_offset_ms)
    return RaceSim(
        total_laps=total_laps,
        seed=seed,
        cars=cars,
        noise=noise,
        pit_loss_ms=float(pit_loss_ms),
        degradation_ms_per_lap=float(degradation_ms_per_lap),
        traffic_scale=float(traffic_scale),
        compound_offsets=compounds,
    )


def raw_lap_ms(
    car: CarTruth,
    noise_ms: float,
    *,
    degradation_ms_per_lap: float = DEGRADATION_MS_PER_LAP,
    compound_offsets: Optional[Dict[int, float]] = None,
) -> float:
    offsets = compound_offsets or COMPOUND_OFFSET_MS
    return (
        BASE_MS
        + car.offset_ms
        + offsets[car.compound]
        + degradation_ms_per_lap * car.age
        + FUEL_EFFECT_MS_PER_KG * car.fuel_kg
        + noise_ms
    )


def traffic_loss_ms(raw_ms: float, gap_to_ahead_ms: Optional[float], ahead_raw_ms: Optional[float]) -> int:
    """Time lost stuck behind a slower car. Zero when the car ahead is faster or far away."""
    if gap_to_ahead_ms is None or ahead_raw_ms is None:
        return 0
    if gap_to_ahead_ms >= TRAFFIC_GAP_MS or gap_to_ahead_ms < 0:
        return 0
    if ahead_raw_ms <= raw_ms:
        return 0
    return int(min(TRAFFIC_CAP_MS, 0.5 * (ahead_raw_ms - raw_ms)))


def _order(cars: Sequence[CarTruth]) -> List[CarTruth]:
    return sorted(cars, key=lambda c: (c.elapsed_ms, c.index))


def run_lap(sim: RaceSim) -> None:
    if sim.lap >= sim.total_laps:
        raise RuntimeError("race already finished")
    lap_idx = sim.lap  # noise row for the lap about to be run
    sim.lap += 1
    raws = {
        c.index: raw_lap_ms(
            c,
            sim.noise[c.index][lap_idx],
            degradation_ms_per_lap=sim.degradation_ms_per_lap,
            compound_offsets=sim.compound_offsets,
        )
        for c in sim.cars
    }
    ordered = _order(sim.cars)
    ahead_of = {}
    for pos, car in enumerate(ordered):
        if pos == 0:
            ahead_of[car.index] = None
        else:
            ahead_of[car.index] = ordered[pos - 1]
    for car in sim.cars:
        ahead = ahead_of[car.index]
        gap = None if ahead is None else car.elapsed_ms - ahead.elapsed_ms
        ahead_raw = None if ahead is None else raws[ahead.index]
        loss = traffic_loss_ms(raws[car.index], gap, ahead_raw) * sim.traffic_scale
        pitting = sim.lap in car.pit_laps
        lap_ms = raws[car.index] + loss + (sim.pit_loss_ms if pitting else 0.0)
        if lap_ms <= 0:
            raise RuntimeError(f"non-positive lap time for car {car.index}")
        car.last_lap_ms = int(round(lap_ms))
        car.elapsed_ms += car.last_lap_ms
        car.fuel_kg = max(0.0, car.fuel_kg - FUEL_BURN_KG_PER_LAP)
        car.lap = sim.lap
        car.lap_times.append(car.last_lap_ms)
        if pitting:
            car.stops += 1
            car.stint += 1
            if car.stint >= len(car.compounds):
                raise RuntimeError(f"car {car.index} has no compound for stint {car.stint}")
            car.compound = car.compounds[car.stint]
            car.age = 0
            car.pit_status = 1
        else:
            car.age += 1
            car.pit_status = 0


def run_race(sim: RaceSim) -> RaceSim:
    while sim.lap < sim.total_laps:
        run_lap(sim)
    return sim


def observe(sim: RaceSim) -> Dict[str, Any]:
    """Race Engineer view after ``sim.lap`` completed laps. No future plan, no noise."""
    if sim.lap <= 0:
        raise RuntimeError("no completed lap to observe")
    ordered = _order(sim.cars)
    leader = ordered[0]
    rank = {car.index: pos for pos, car in enumerate(ordered, start=1)}
    ahead = {}
    for pos, car in enumerate(ordered):
        ahead[car.index] = None if pos == 0 else ordered[pos - 1]
    progress = []
    compounds = []
    participants = []
    for car in sim.cars:
        front = ahead[car.index]
        gap_leader = int(round(car.elapsed_ms - leader.elapsed_ms))
        gap_front = 0 if front is None else int(round(car.elapsed_ms - front.elapsed_ms))
        progress.append(
            {
                "index": car.index,
                "position": rank[car.index],
                "position_source": "simulated_observed",
                "delta_to_leader_ms": gap_leader,
                "delta_to_car_in_front_ms": gap_front,
                "delta_source": "simulated_observed",
                "current_lap_num": car.lap + 1 if car.lap < sim.total_laps else car.lap,
                "last_lap_time_ms": car.last_lap_ms,
                "pit_status": car.pit_status,
                "num_pit_stops": car.stops,
                "result_status": 2,
                "total_distance_m": float(car.lap),
                "driver_status": 4,
            }
        )
        compounds.append(
            {
                "index": car.index,
                "tyre_compound_actual": car.compound,
                "tyre_compound_visual": car.compound,
                "tyres_age_laps": car.age,
                "fuel_in_tank": round(car.fuel_kg, 3),
            }
        )
        participants.append(
            {
                "vehicle_idx": car.index,
                "ai_controlled": 0 if car.is_player else 1,
                "driver_id": car.driver_id,
                "team_id": car.team_id,
                "your_telemetry": 1,
                "name": f"sim-{car.index}",
            }
        )
    player = sim.player()
    front = ahead[player.index]
    return {
        "provenance": "synthetic",
        "session_uid": sim.session_uid,
        "session_time": player.elapsed_ms / 1000.0,
        "player_car_index": PLAYER_INDEX,
        "cars_progress_session_time": player.elapsed_ms / 1000.0,
        "cars_compounds_session_time": player.elapsed_ms / 1000.0,
        "participants_session_time": player.elapsed_ms / 1000.0,
        "session": {
            "track_id": sim.track_id,
            "track_name": sim.track_name,
            "total_laps": sim.total_laps,
            "safety_car_status": 0,
            "pit_rejoin_position": None,
        },
        "player": {
            "vehicle_idx": PLAYER_INDEX,
            "position": rank[player.index],
            "compound_actual": player.compound,
            "tyre_age_laps": player.age,
            "last_lap_time_ms": player.last_lap_ms,
            "fuel_in_tank": round(player.fuel_kg, 3),
            "pit_status": player.pit_status,
            "num_pit_stops": player.stops,
            "gap_to_car_in_front_ms": 0 if front is None else int(round(player.elapsed_ms - front.elapsed_ms)),
            "gap_source": "simulated_observed",
            "elapsed_ms": player.elapsed_ms,
        },
        "cars_progress": progress,
        "cars_compounds": compounds,
        "participants": participants,
    }


def consistency_errors(sim: RaceSim) -> List[str]:
    """Empty when the finished (or partial) race is internally consistent."""
    errors: List[str] = []
    if len(sim.cars) != N_CARS:
        errors.append(f"car count {len(sim.cars)}")
    ids = [c.driver_id for c in sim.cars]
    if len(set(ids)) != len(ids):
        errors.append("driver ids are not unique")
    if sum(1 for c in sim.cars if c.is_player) != 1:
        errors.append("player count")
    for car in sim.cars:
        if car.lap != sim.lap:
            errors.append(f"car {car.index} lap {car.lap} != {sim.lap}")
        if len(car.lap_times) != car.lap:
            errors.append(f"car {car.index} history length")
        if any(t <= 0 for t in car.lap_times):
            errors.append(f"car {car.index} non-positive lap")
        if car.age < 0:
            errors.append(f"car {car.index} negative age")
        if car.compound not in COMPOUND_OFFSET_MS:
            errors.append(f"car {car.index} compound")
        prev = 0
        for pit in car.pit_laps:
            if not (1 < pit < sim.total_laps):
                errors.append(f"car {car.index} illegal pit {pit}")
            if pit - prev < MIN_STINT and prev != 0:
                errors.append(f"car {car.index} short stint")
            prev = pit
        # Elapsed time is the sum of that car's lap times.
        if car.lap and abs(car.elapsed_ms - sum(car.lap_times)) > 1:
            errors.append(f"car {car.index} elapsed != sum of laps")
    ordered = _order(sim.cars)
    gaps = []
    for i, car in enumerate(ordered):
        if i == 0:
            continue
        gap = car.elapsed_ms - ordered[i - 1].elapsed_ms
        gaps.append(gap)
        if gap < -1e-6:
            errors.append("negative gap")
    if len({c.index for c in ordered}) != N_CARS:
        errors.append("duplicate car in order")
    return errors
