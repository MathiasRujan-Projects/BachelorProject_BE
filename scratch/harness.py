"""Scratch harness: replay a recorded F1 26 race lap by lap with the live strategy configuration."""
from __future__ import annotations

import sys
from typing import Any, Optional

sys.path.insert(0, '.')

from telemetry.lap_builder import connect
from telemetry.pit_context import load_pit_context
from telemetry import pit_window
from telemetry.pit_loss import (
    f1_26_races,
    load_active_stops,
    load_sessions,
    pit_loss_for,
    profile_as_of,
)
from telemetry.race_state import group_by_car, snapshots_from_db
from telemetry.strategy_model import fit_prior
from telemetry.strategy_sim import (
    DRY_CODES,
    Damage,
    default_compounds,
    enumerate_plans,
    load_lap_wing_damage,
    session_total_laps,
    simulate,
    tyre_choice,
)


class World:
    def __init__(self) -> None:
        self.snaps = snapshots_from_db()
        conn = connect()
        try:
            self.races = sorted(f1_26_races(load_sessions(conn)), key=lambda s: s.first_seen_at)
        finally:
            conn.close()
        self.stops = load_active_stops()
        self.wing = load_lap_wing_damage()
        self._prior: dict[int, Any] = {}

    def race_snaps(self, uid: int):
        return [s for s in self.snaps if s.session_uid == uid]

    def prior_before(self, idx: int):
        if idx not in self._prior:
            earlier = {r.session_uid for r in self.races[:idx]}
            self._prior[idx] = fit_prior([s for s in self.snaps if s.session_uid in earlier])
        return self._prior[idx]

    def pit_loss(self, idx: int) -> dict[str, Any]:
        race = self.races[idx]
        if self.stops is None:
            return pit_loss_for(None, race.track)
        return pit_loss_for(profile_as_of(self.stops, as_of=race.first_seen_at), race.track)


def actual_stops(hist):
    by = {s.lap_number: s for s in hist}
    out = []
    for n in sorted(by):
        s = by[n]
        if not s.pit_this_lap or (n - 1 in by and by[n - 1].pit_this_lap):
            continue
        out.append(n)
    return out
