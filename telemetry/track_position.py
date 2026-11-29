"""
Where the car rejoins after a stop under a safety car / VSC.

``sc_strategy`` prices a stop in seconds. What a stop costs on the track is places. This module
turns the live gaps of every car into an expected rejoin position and a worst case.

Inputs: the ``cars_progress`` rows of the live telemetry (``position``, ``delta_to_leader_ms``,
``pit_status``, ``result_status`` per car) and the cost of the stop in seconds.

Worst case ("nobody else stops"): every car behind that is within ``stop_cost_s`` of the car
passes it. Expected: only the cars that do not stop as well pass it, so the worst case is scaled
by ``1 - OTHERS_PIT_SHARE``. A second worst case for the safety car assumes the field has already
bunched at ``SPACING_SC_S`` per car (``rejoin_closed``); it is reported but not spoken.

Measured in this project's races (opponent laps, 18 stops under a safety car, Baku twice and
Madrid once; the stop is priced at 0.70 of the green loss):
* The worst case held for 18 of 18 stops; the cars that stopped on the same lap did not pass.
* The share of the other cars stopping on the same lap was 0.53 and 0.32 at Baku and 0.0 for a
  stop 15 laps from the end at Madrid, 0.42 on average. ``OTHERS_PIT_SHARE`` = 0.45 gave a mean
  error of 0.9 places (4.3 with no one else stopping) on those 18 stops, which are the same ones
  it was chosen on and come from three safety car periods: a small sample.
* Bunching: the queue of 20 cars goes from about 40 s long to 5-10 s within 2-3 laps of safety
  car; once bunched the mean gap between neighbours is 0.3-0.55 s.
The game's own ``pit_rejoin_position`` is not used: under a safety car it said P5 and P9 where the
car rejoined P1.

Not modelled: lapped cars unlapping, how the share changes with the laps left (late in the race
fewer cars stop), the stop-time spread of the other cars.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional, Sequence

SPACING_SC_S = 0.4
OTHERS_PIT_SHARE = 0.45
ACTIVE_STATUS = 2  # result_status: 2 active
PIT_LANE_STATUSES = (1, 2)  # pit_status: 1 pitting, 2 in pit area
PIT_LANE_STATUS = frozenset(PIT_LANE_STATUSES)


@dataclass(frozen=True)
class Car:
    index: int
    position: int
    gap_s: float
    in_pit: bool


def _num(value: Any) -> Optional[float]:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def cars_from_progress(rows: Optional[Iterable[Mapping[str, Any]]]) -> list[Car]:
    """Cars still racing, with a valid position and gap to the leader, from ``cars_progress``."""
    cars: list[Car] = []
    for r in rows or []:
        if not isinstance(r, Mapping):
            continue
        pos = _num(r.get("position"))
        gap = _num(r.get("delta_to_leader_ms"))
        idx = _num(r.get("index"))
        if pos is None or gap is None or idx is None or pos < 1:
            continue
        status = _num(r.get("result_status"))
        if status is not None and int(status) != ACTIVE_STATUS:
            continue
        pit = _num(r.get("pit_status"))
        cars.append(Car(int(idx), int(pos), gap / 1000.0, pit is not None and int(pit) in PIT_LANE_STATUSES))
    return sorted(cars, key=lambda c: c.position)


def estimate_rejoin(
    cars: Sequence[Car],
    player_index: int,
    stop_cost_s: float,
    *,
    period: str,
    spacing_s: float = SPACING_SC_S,
    others_pit_share: float = OTHERS_PIT_SHARE,
) -> Optional[dict[str, Any]]:
    """Rejoin positions for a stop that costs ``stop_cost_s`` against the field; None without the data."""
    player = next((c for c in cars if c.index == int(player_index)), None)
    if player is None or stop_cost_s is None or not math.isfinite(float(stop_cost_s)) or stop_cost_s < 0:
        return None
    behind = [c for c in cars if c.position > player.position]
    free_behind = [c for c in behind if not c.in_pit]
    in_pit = sum(1 for c in cars if c.in_pit and c.index != player.index)
    others = max(1, len(cars) - 1)
    # Cars already in the pit lane are known stops: the share can only be higher than the default.
    share = min(1.0, max(float(others_pit_share), in_pit / others))
    worst = sum(1 for c in free_behind if c.gap_s - player.gap_s <= float(stop_cost_s))
    expected = int(round(worst * (1.0 - share)))
    if period == "sc" and spacing_s > 0:
        closed = max(worst, min(len(free_behind), int(float(stop_cost_s) // spacing_s)))
    else:
        closed = worst
    return {
        "position_now": player.position,
        "field_size": len(cars),
        "stop_cost_s": round(float(stop_cost_s), 1),
        "cars_behind": len(behind),
        "cars_in_pit": in_pit,
        "others_pit_share": round(share, 2),
        "lost_expected": expected,
        "lost_worst": worst,
        "lost_closed": closed,
        "rejoin_expected": player.position + expected,
        "rejoin_worst": player.position + worst,
        "rejoin_closed": player.position + closed,
        "assumption": (
            "worst case: nobody else stops; expected: about "
            f"{round(share * 100)}% of the field stops too (measured on 18 stops, small sample)"
        ),
    }


def rejoin_with_neighbors(
    cars: Sequence[Car],
    player_index: int,
    stop_cost_s: float,
    *,
    period: str,
    names: Optional[Mapping[int, str]] = None,
) -> Optional[dict[str, Any]]:
    """``estimate_rejoin`` plus named neighbours around the expected slot."""
    est = estimate_rejoin(cars, player_index, stop_cost_s, period=period)
    if est is None:
        return None
    slot = int(est["rejoin_expected"])
    label = names or {}
    ordered = sorted(cars, key=lambda c: c.position)
    neighbours = []
    for car in ordered:
        if abs(car.position - slot) <= 2:
            neighbours.append(
                {
                    "position": car.position,
                    "index": car.index,
                    "name": label.get(car.index),
                    "gap_to_leader_s": round(car.gap_s, 3),
                }
            )
    return {**est, "neighbours": neighbours}


def rejoin_line(positions: Optional[Mapping[str, Any]]) -> Optional[str]:
    """Short radio sentence for the rejoin positions, or None when there is nothing to say."""
    if not positions:
        return None
    expected, worst = positions.get("rejoin_expected"), positions.get("rejoin_worst")
    if expected is None or worst is None:
        return None
    expected, worst = int(expected), int(worst)
    if worst == expected:
        return f"Rejoin P{expected}."
    return f"Rejoin P{expected}, worst P{worst}."
