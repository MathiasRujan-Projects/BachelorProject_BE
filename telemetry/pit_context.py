"""
PHASE 6 item 2 — what the game tells us about the next pit stop (F1 26).

At the end of lap L the strategy simulator may use:

tyre sets (packet 12, ``tyre_set``)            telemetry
    which sets can still be fitted, their compound and wear. Replaces the
    "current compound +-1" assumption and limits plans to sets that exist.
game estimates (``tyre_set``, ``session_condition``)  game_estimate
    lap_delta_ms per set, life span / usable life, pit window ideal / latest
    lap, predicted rejoin position. Shown next to the engineer's own numbers
    and stored for later validation; they do not change plan costs.

Only rows recorded at or before the end of lap L are read (no lookahead).
Races recorded before database/10_pit_tyre_sets.sql have none of this; the
simulator then falls back to its assumptions and says so.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

logger = logging.getLogger("telemetry.pit_context")

# Provenance of every strategy input, as reported to the engineer.
TELEMETRY = "telemetry"
GAME_ESTIMATE = "game_estimate"
LEARNED = "learned"
ASSUMPTION = "assumption"


@dataclass(frozen=True)
class TyreSet:
    set_idx: int
    compound: int
    visual_compound: int
    wear_pct: float
    available: bool
    fitted: bool
    life_span_laps: Optional[int] = None
    usable_life_laps: Optional[int] = None
    lap_delta_ms: Optional[int] = None


@dataclass
class PitContext:
    """Game data at the end of one lap. Every field may be missing."""

    tyre_sets: list[TyreSet] = field(default_factory=list)
    tyre_sets_time: Optional[float] = None
    pit_window_ideal_lap: Optional[int] = None
    pit_window_latest_lap: Optional[int] = None
    rejoin_position: Optional[int] = None
    pit_speed_limit_kph: Optional[int] = None

    @property
    def has_tyre_sets(self) -> bool:
        return bool(self.tyre_sets)

    def spare_sets(self, dry_codes: Sequence[int]) -> dict[int, list[TyreSet]]:
        """Dry sets that can still be fitted (not the fitted one), freshest first, per compound."""
        out: dict[int, list[TyreSet]] = {}
        for s in self.tyre_sets:
            if s.available and not s.fitted and s.compound in dry_codes:
                out.setdefault(s.compound, []).append(s)
        for sets in out.values():
            sets.sort(key=lambda s: (s.wear_pct, s.set_idx))
        return out

    def fitted_set(self) -> Optional[TyreSet]:
        return next((s for s in self.tyre_sets if s.fitted), None)


TYRE_SET_SQL = """
SELECT set_idx, actual_compound, visual_compound, wear_pct, available, fitted,
       life_span_laps, usable_life_laps, lap_delta_ms, session_time
FROM tyre_set
WHERE session_uid = %(uid)s AND vehicle_idx = %(vid)s
  AND session_time = (
      SELECT MAX(session_time) FROM tyre_set
      WHERE session_uid = %(uid)s AND vehicle_idx = %(vid)s AND session_time <= %(t)s
  )
ORDER BY set_idx
"""

SESSION_PIT_SQL = """
SELECT pit_window_ideal_lap, pit_window_latest_lap, pit_rejoin_position, pit_speed_limit_kph
FROM session_condition
WHERE session_uid = %(uid)s AND session_time <= %(t)s
  AND (pit_window_ideal_lap IS NOT NULL OR pit_rejoin_position IS NOT NULL OR pit_speed_limit_kph IS NOT NULL)
ORDER BY session_time DESC
LIMIT 1
"""

LAP_END_SQL = """
SELECT session_time_end FROM lap
WHERE session_uid = %s AND vehicle_idx = %s AND lap_number = %s
"""


def tyre_sets_from_rows(rows: Sequence[Sequence[Any]]) -> tuple[list[TyreSet], Optional[float]]:
    sets = [
        TyreSet(
            set_idx=int(r[0]),
            compound=int(r[1]),
            visual_compound=int(r[2]),
            wear_pct=float(r[3]),
            available=bool(r[4]),
            fitted=bool(r[5]),
            life_span_laps=None if r[6] is None else int(r[6]),
            usable_life_laps=None if r[7] is None else int(r[7]),
            lap_delta_ms=None if r[8] is None else int(r[8]),
        )
        for r in rows
    ]
    return sets, (float(rows[0][9]) if rows else None)


def load_pit_context(conn: Any, session_uid: int, vehicle_idx: int, lap_number: int) -> Optional[PitContext]:
    """Game data as of the end of ``lap_number``; None when the lap end is unknown."""
    with conn.cursor() as cur:
        cur.execute(LAP_END_SQL, (session_uid, vehicle_idx, lap_number))
        row = cur.fetchone()
        if not row or row[0] is None:
            return None
        params = {"uid": session_uid, "vid": vehicle_idx, "t": float(row[0])}
        cur.execute(TYRE_SET_SQL, params)
        sets, t = tyre_sets_from_rows(cur.fetchall())
        cur.execute(SESSION_PIT_SQL, params)
        pit = cur.fetchone()
    ctx = PitContext(tyre_sets=sets, tyre_sets_time=t)
    if pit:
        ctx.pit_window_ideal_lap, ctx.pit_window_latest_lap, ctx.rejoin_position, ctx.pit_speed_limit_kph = (
            None if v is None else int(v) for v in pit
        )
    return ctx
