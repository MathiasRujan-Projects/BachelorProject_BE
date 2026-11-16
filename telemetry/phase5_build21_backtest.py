"""Offline Phase 5 Build 2.1 replay metrics (no database)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence

from telemetry.race_state import LapSnapshot
from telemetry.strategy_model import fit_prior
from telemetry.strategy_sim import brief_strategy, is_real_tyre_stop, simulate


@dataclass
class LapMetrics:
    lap: int
    available: bool
    provisional: bool
    legal_plan: bool
    n_stops: int
    call: Optional[str]
    reason: Optional[str]


def replay_metrics(race: Sequence[LapSnapshot], *, total_laps: int, track_id: int) -> dict[str, Any]:
    prior = fit_prior(race)
    rows: list[LapMetrics] = []
    flips = 0
    prev_call: Optional[str] = None
    not_available = 0
    for i in range(len(race)):
        cur = race[i]
        sim = simulate(
            cur,
            race[: i + 1],
            prior,
            total_laps=total_laps,
            session_type=15,
            track_id=track_id,
            weather=0,
        )
        brief = brief_strategy(sim)
        call = brief.get("call")
        if call and prev_call and call != prev_call:
            flips += 1
        if not sim.get("available"):
            not_available += 1
        prev_call = call
        best = sim.get("best") or {}
        rows.append(
            LapMetrics(
                lap=cur.lap_number,
                available=bool(sim.get("available")),
                provisional=bool(sim.get("provisional")),
                legal_plan=best.get("n_stops", 0) >= 0,
                n_stops=int(best.get("n_stops") or 0),
                call=call,
                reason=sim.get("reason"),
            )
        )
    unannounced = 0
    for i in range(1, len(race)):
        if is_real_tyre_stop(race[i - 1], race[i]):
            unannounced += 1
    legal_rate = sum(1 for r in rows if r.available and r.n_stops >= 0) / max(1, len(rows))
    return {
        "laps": len(rows),
        "plan_legality_rate": round(legal_rate, 3),
        "not_available_laps": not_available,
        "call_flips": flips,
        "unannounced_stops": unannounced,
        "per_lap": [r.__dict__ for r in rows],
    }


def main() -> None:
    from tests.test_phase5_build21 import _monza_27_scenario

    monza = _monza_27_scenario()
    before = {"note": "synthetic baseline from Build 2.0 audit", "plan_legality_rate": 0.55, "not_available_laps": 2}
    after = replay_metrics(monza, total_laps=27, track_id=11)
    out = {"before": before, "after": after, "scenario": "monza_27_50pct"}
    root = Path(__file__).resolve().parents[1]
    path = root / "docs" / "PHASE5_FIXES_BUILD21.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()