"""Synthetic Monza 27-lap 50% replay slice (shared by tests and backtest)."""
from __future__ import annotations

from telemetry.race_state import LapSnapshot


def _corner_wear_lap(
    uid: int,
    lap: int,
    *,
    compound: int,
    age: int,
    stint: int,
    wear_end_corners: tuple[float, float, float, float],
    wear_rate: float = 3.0,
    pit: bool = False,
) -> LapSnapshot:
    worst = max(wear_end_corners)
    start = worst - wear_rate
    return LapSnapshot(
        session_uid=uid,
        vehicle_idx=21,
        lap_number=lap,
        track="Monza",
        lap_time_ms=79_000,
        compound_at_start=compound,
        tyre_age_at_start=age,
        fuel_at_start_kg=60.0,
        fuel_at_end_kg=58.5,
        fuel_consumed_kg=1.5,
        stint_id=stint,
        lap_in_stint=age + 1,
        wear_avg_start=start,
        wear_avg_end=worst,
        wear_delta_avg=wear_rate,
        wear_worst_start=start,
        wear_worst_end=worst,
        wear_delta_worst=wear_rate,
        pit_this_lap=pit,
        weather=0,
        track_temperature=35,
    )


def _avg_wear_lap(
    uid: int,
    lap: int,
    *,
    compound: int,
    age: int,
    stint: int,
    wear_end: float,
    wear_rate: float = 3.0,
    pit: bool = False,
) -> LapSnapshot:
    """Pre–worst-corner LapSnapshot fields (baseline replay at 7317099)."""
    start = wear_end - wear_rate
    return LapSnapshot(
        session_uid=uid,
        vehicle_idx=21,
        lap_number=lap,
        track="Monza",
        lap_time_ms=79_000,
        compound_at_start=compound,
        tyre_age_at_start=age,
        fuel_at_start_kg=60.0,
        fuel_at_end_kg=58.5,
        fuel_consumed_kg=1.5,
        stint_id=stint,
        lap_in_stint=age + 1,
        wear_avg_start=start,
        wear_avg_end=wear_end,
        wear_delta_avg=wear_rate,
        pit_this_lap=pit,
        weather=0,
        track_temperature=35,
    )


def monza_27_scenario_baseline() -> list[LapSnapshot]:
    """Same stint/compound profile without worst-corner telemetry fields."""
    laps: list[LapSnapshot] = []
    for lap in range(1, 6):
        end = 30 + lap
        laps.append(
            _avg_wear_lap(90, lap, compound=16, age=lap - 1, stint=1, wear_end=float(end), wear_rate=6.9)
        )
    for lap in range(6, 20):
        age = lap - 6
        wear_end = 48.0 if lap in (16, 19) else float(8 + age)
        laps.append(
            _avg_wear_lap(
                90,
                lap,
                compound=18,
                age=age,
                stint=2,
                wear_end=wear_end,
                wear_rate=3.2,
                pit=lap == 19,
            )
        )
    laps.append(_avg_wear_lap(90, 20, compound=19, age=0, stint=3, wear_end=5.0, wear_rate=2.0, pit=True))
    for lap in range(21, 28):
        laps.append(
            _avg_wear_lap(90, lap, compound=19, age=lap - 20, stint=3, wear_end=8.0, wear_rate=2.0)
        )
    return laps


def monza_27_scenario() -> list[LapSnapshot]:
    """C5 laps 1–5, C3 laps 6–19 (stop lap 19), C4 stint from lap 20."""
    laps: list[LapSnapshot] = []
    for lap in range(1, 6):
        laps.append(
            _corner_wear_lap(
                90,
                lap,
                compound=16,
                age=lap - 1,
                stint=1,
                wear_end_corners=(30 + lap, 28 + lap, 27 + lap, 29 + lap),
                wear_rate=6.9,
            )
        )
    for lap in range(6, 20):
        age = lap - 6
        if lap in (16, 19):
            corners = (48, 17, 43, 33)
        else:
            corners = (8 + age, 7 + age, 7 + age, 8 + age)
        laps.append(
            _corner_wear_lap(
                90,
                lap,
                compound=18,
                age=age,
                stint=2,
                wear_end_corners=corners,
                wear_rate=3.2,
                pit=lap == 19,
            )
        )
    laps.append(
        _corner_wear_lap(
            90,
            20,
            compound=19,
            age=0,
            stint=3,
            wear_end_corners=(5, 5, 5, 5),
            wear_rate=2.0,
            pit=True,
        )
    )
    for lap in range(21, 28):
        laps.append(
            _corner_wear_lap(
                90,
                lap,
                compound=19,
                age=lap - 20,
                stint=3,
                wear_end_corners=(8, 8, 7, 8),
                wear_rate=2.0,
            )
        )
    return laps