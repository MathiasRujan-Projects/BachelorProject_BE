"""Offline Phase 5 Build 2.1 replay metrics (no database)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence

from telemetry.race_state import LapSnapshot
from telemetry.replay.processed import real_processed_fixture_to_source
from telemetry.strategy_model import fit_prior
from telemetry.strategy_sim import (
    COMPOUND_CHANGE_REQUIRED,
    _rule_ok,
    brief_strategy,
    is_real_tyre_stop,
    simulate,
)


@dataclass
class LapMetrics:
    lap: int
    available: bool
    provisional: bool
    legal_plan: bool
    n_stops: int
    call: Optional[str]
    reason: Optional[str]
    pit_target_lap: Optional[int]


def _plan_is_legal(sim: dict[str, Any]) -> bool:
    if not sim.get("available"):
        return True
    best = sim.get("best") or {}
    rule = str(sim.get("compound_rule") or COMPOUND_CHANGE_REQUIRED)
    used = {int(c) for c in (sim.get("compounds_used") or [])}
    codes = []
    for item in best.get("stops") or []:
        if isinstance(item, dict) and item.get("compound") is not None:
            codes.append(int(item["compound"]))
    return _rule_ok(used, codes, compound_rule=rule)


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
        target = None
        stops = best.get("stops") or []
        if stops and isinstance(stops[0], dict):
            raw_lap = stops[0].get("lap")
            target = int(raw_lap) if raw_lap is not None else None
        rows.append(
            LapMetrics(
                lap=cur.lap_number,
                available=bool(sim.get("available")),
                provisional=bool(sim.get("provisional")),
                legal_plan=_plan_is_legal(sim),
                n_stops=int(best.get("n_stops") or 0),
                call=call,
                reason=sim.get("reason"),
                pit_target_lap=target,
            )
        )
    unannounced = 0
    for i in range(1, len(race)):
        if is_real_tyre_stop(race[i - 1], race[i]):
            unannounced += 1
    available_rows = [r for r in rows if r.available]
    legal_rate = sum(1 for r in available_rows if r.legal_plan) / max(1, len(available_rows))
    illegal_available = [r for r in available_rows if not r.legal_plan]
    return {
        "laps": len(rows),
        "plan_legality_rate_available": round(legal_rate, 3),
        "not_available_laps": not_available,
        "illegal_when_available": [r.lap for r in illegal_available],
        "call_flips": flips,
        "unannounced_stops": unannounced,
        "per_lap": [r.__dict__ for r in rows],
    }


def replay_real_fixtures(root: Path) -> dict[str, Any]:
    real_dir = root / "tests" / "replay" / "real"
    fixtures: list[dict[str, Any]] = []
    for path in sorted(real_dir.glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        prov = payload.get("provenance") or {}
        source = real_processed_fixture_to_source(payload, path=str(path))
        snaps = list(source.snapshots)
        if not snaps:
            continue
        track_id = int(prov.get("track_id") or payload.get("session", {}).get("track_id") or 0)
        total = source.total_laps or int(prov.get("total_laps") or len(snaps))
        metrics = replay_metrics(snaps, total_laps=total, track_id=track_id)
        fixtures.append(
            {
                "fixture": path.name,
                "track": prov.get("track"),
                "lap_range": prov.get("lap_range"),
                "metrics": metrics,
            }
        )
    return {
        "fixture_kind": "tests/replay/real/*.json (trimmed REAL_PROCESSED slices; not full 100% races in git)",
        "fixture_count": len(fixtures),
        "fixtures": fixtures,
    }


def main() -> None:
    from tests.test_phase5_build21 import _monza_27_scenario

    monza = _monza_27_scenario()
    before = {"note": "synthetic baseline from Build 2.0 audit", "plan_legality_rate_available": 0.55, "not_available_laps": 2}
    after = replay_metrics(monza, total_laps=27, track_id=11)
    root = Path(__file__).resolve().parents[1]
    real = replay_real_fixtures(root)
    out = {
        "before": before,
        "after_monza_synthetic": after,
        "scenario": "monza_27_50pct",
        "real_processed_slices": real,
        "legality_notes": (
            "plan_legality_rate_available counts only laps where simulate.available; "
            "lap 27 (race end) is expected not available when no feasible plan remains."
        ),
    }
    path = root / "docs" / "PHASE5_FIXES_BUILD21.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()