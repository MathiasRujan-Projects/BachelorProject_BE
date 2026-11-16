"""Offline Phase 5 Build 2.1 replay metrics (no database)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence

from telemetry.race_state import LapSnapshot
from telemetry.replay.processed import real_processed_fixture_to_source
from telemetry.strategy_model import build_state, fit_prior, wear_level_end
from telemetry.strategy_sim import (
    COMPOUND_CHANGE_REQUIRED,
    WEAR_CLIFF_PCT,
    _rule_ok,
    brief_strategy,
    enumerate_plans,
    is_real_tyre_stop,
    plan_wear_cap_pct,
    plan_wear_cliff_margin_pct,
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


def _raw_best_legal(
    sim: dict[str, Any],
    *,
    cur,
    race,
    prior,
    total_laps,
    track_id,
    compound_rule: str = COMPOUND_CHANGE_REQUIRED,
) -> bool:
    """Compound rule on the cheapest plan before wear-cliff margin filtering."""
    if not sim.get("available"):
        return True
    state = build_state(cur, race[: cur.lap_number], prior, total_laps=total_laps, track_id=track_id, allow_provisional=True)
    if state is None:
        return _plan_is_legal(sim)
    compounds = [int(c["compound"]) for c in (sim.get("compounds_considered") or []) if isinstance(c, dict)]
    used = {int(c) for c in (sim.get("compounds_used") or [])}
    rule = compound_rule
    min_stint = int(sim.get("min_stint_laps") or 3)
    import telemetry.strategy_sim as strategy_sim

    noop = strategy_sim._select_plans_wear_cliff

    def _noop(plans, lap_number=0):  # noqa: ARG001
        return plans

    strategy_sim._select_plans_wear_cliff = _noop
    try:
        raw_plans = enumerate_plans(
            state,
            prior,
            total_laps=total_laps,
            current_compound=cur.compound_at_start,
            used_compounds=used,
            compounds=compounds or [16, 17, 18, 19, 20],
            compound_rule=rule,
            min_stint_laps=min_stint,
        )
    finally:
        strategy_sim._select_plans_wear_cliff = noop
    if not raw_plans:
        return True
    best = min(raw_plans, key=lambda p: p.total_ms)
    codes = [code for _, code in best.stops]
    return _rule_ok(used, codes, compound_rule=rule)


def _wear_margin_ok(sim: dict[str, Any]) -> bool:
    if not sim.get("available"):
        return True
    best = sim.get("best") or {}
    if "cliff_exceeded" in (best.get("flags") or []):
        return True
    cap = plan_wear_cap_pct()
    wears = [float(w) for w in (best.get("stint_wear_end_pct") or []) if w is not None]
    return not wears or max(wears) <= cap


def replay_metrics(race: Sequence[LapSnapshot], *, total_laps: int, track_id: int) -> dict[str, Any]:
    prior = fit_prior(race)
    rows: list[LapMetrics] = []
    flips = 0
    prev_call: Optional[str] = None
    not_available = 0
    wear_margin_hits = 0
    raw_legal_hits = 0
    lap16_wear: dict[str, float] = {}
    lap15_predict_16: dict[str, float] = {}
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
        if sim.get("available"):
            if _wear_margin_ok(sim):
                wear_margin_hits += 1
            if _raw_best_legal(
                sim,
                cur=cur,
                race=race,
                prior=prior,
                total_laps=total_laps,
                track_id=track_id,
                compound_rule=COMPOUND_CHANGE_REQUIRED,
            ):
                raw_legal_hits += 1
        if cur.lap_number == 15 and i + 1 < len(race):
            st15 = build_state(cur, race[: i + 1], prior, total_laps=total_laps, track_id=track_id)
            nxt = race[i + 1]
            if st15 is not None and st15.wear_end_pct is not None:
                pred = float(st15.wear_end_pct) + float(st15.wear_rate_pct)
                actual = wear_level_end(nxt)
                lap15_predict_16 = {
                    "predicted_worst_end_pct": round(pred, 3),
                    "actual_worst_end_pct": actual,
                    "error_pct": None if actual is None else round(pred - float(actual), 3),
                    "note": "One-lap-ahead from lap-15 state; fixture injects worst-corner jump at lap 16.",
                }
        if cur.lap_number == 16:
            st = build_state(cur, race[: i + 1], prior, total_laps=total_laps, track_id=track_id)
            if st is not None:
                actual = wear_level_end(cur)
                lap16_wear = {
                    "wear_rate_pct": st.wear_rate_pct,
                    "actual_worst_end_pct": actual,
                    "implied_rate_from_level": None if actual is None else round(float(actual) / 11.0, 3),
                }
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
    n_avail = len(available_rows)
    return {
        "laps": len(rows),
        "plan_legality_rate_available": round(legal_rate, 3),
        "raw_best_plan_legality_rate_available": round(raw_legal_hits / max(1, n_avail), 3),
        "wear_cliff_margin_rate_available": round(wear_margin_hits / max(1, n_avail), 3),
        "lap15_to_16_wear_prediction": lap15_predict_16,
        "lap16_wear_worst_corner": lap16_wear,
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


BASELINE_COMMIT = "7317099"


def _legacy_replay_script(fixture_root: Path) -> str:
    fixture_path = json.dumps(str(fixture_root / "telemetry" / "phase5_monza_fixture.py"))
    return f"""
import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location("phase5_monza_fixture", Path({fixture_path}))
mod = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(mod)
race = mod.monza_27_scenario_baseline()

from telemetry.strategy_model import fit_prior
from telemetry.strategy_sim import COMPOUND_CHANGE_REQUIRED, _rule_ok, brief_strategy, simulate
try:
    from telemetry.strategy_sim import is_real_tyre_stop
except ImportError:
    def is_real_tyre_stop(prev, cur):
        return bool(getattr(cur, "pit_this_lap", False)) and (
            prev.compound_at_start != cur.compound_at_start
            or (prev.tyre_age_at_start or 0) > (cur.tyre_age_at_start or 0)
        )

FORCED_RULE = COMPOUND_CHANGE_REQUIRED

def filtered_best_legal(sim):
    if not sim.get("available"):
        return True
    best = sim.get("best") or {{}}
    used = {{int(c) for c in (sim.get("compounds_used") or [])}}
    codes = [int(item["compound"]) for item in (best.get("stops") or []) if isinstance(item, dict)]
    return _rule_ok(used, codes, compound_rule=FORCED_RULE)

def raw_best_legal(cur, race, prior, i):
    if not race[i].lap_number:
        return True
    try:
        from telemetry.strategy_sim import build_state, enumerate_plans
    except ImportError:
        sim = simulate(cur, race[: i + 1], prior, total_laps=27, session_type=15, track_id=11, weather=0)
        return filtered_best_legal(sim)
    sim = simulate(cur, race[: i + 1], prior, total_laps=27, session_type=15, track_id=11, weather=0)
    if not sim.get("available"):
        return True
    try:
        state = build_state(cur, race[: i + 1], prior, total_laps=27, track_id=11, allow_provisional=True)
    except TypeError:
        state = build_state(cur, race[: i + 1], prior)
    if state is None:
        return filtered_best_legal(sim)
    compounds = [int(c["compound"]) for c in (sim.get("compounds_considered") or []) if isinstance(c, dict)]
    used = {{int(c) for c in (sim.get("compounds_used") or [])}}
    min_stint = int(sim.get("min_stint_laps") or 3)
    import telemetry.strategy_sim as ss
    if hasattr(ss, "_select_plans_wear_cliff"):
        noop = ss._select_plans_wear_cliff
        def _passthrough(plans, lap_number=0):
            return plans
        ss._select_plans_wear_cliff = _passthrough
        try:
            raw = enumerate_plans(
                state, prior, total_laps=27,
                current_compound=cur.compound_at_start, used_compounds=used,
                compounds=compounds or [16, 17, 18, 19, 20],
                compound_rule=FORCED_RULE, min_stint_laps=min_stint,
            )
        finally:
            ss._select_plans_wear_cliff = noop
    else:
        raw = enumerate_plans(
            state, prior, total_laps=27,
            current_compound=cur.compound_at_start, used_compounds=used,
            compounds=compounds or [16, 17, 18, 19, 20],
            compound_rule=FORCED_RULE, min_stint_laps=min_stint,
        )
    if not raw:
        return True
    best = min(raw, key=lambda p: p.total_ms)
    codes = [c for _, c in best.stops]
    return _rule_ok(used, codes, compound_rule=FORCED_RULE)

prior = fit_prior(race)
rows = []
flips = prev_call = not_available = raw_hits = 0
for i in range(len(race)):
    cur = race[i]
    sim = simulate(cur, race[: i + 1], prior, total_laps=27, session_type=15, track_id=11, weather=0)
    brief = brief_strategy(sim)
    call = brief.get("call")
    if call and prev_call and call != prev_call:
        flips += 1
    if not sim.get("available"):
        not_available += 1
    else:
        if raw_best_legal(cur, race, prior, i):
            raw_hits += 1
    prev_call = call
    rows.append({{
        "lap": cur.lap_number,
        "available": bool(sim.get("available")),
        "legal_plan": filtered_best_legal(sim),
        "call": call,
    }})
unannounced = sum(
    1 for i in range(1, len(race)) if is_real_tyre_stop(race[i - 1], race[i])
)
avail = [r for r in rows if r["available"]]
legal_rate = sum(1 for r in avail if r["legal_plan"]) / max(1, len(avail))
print(json.dumps({{
    "laps": len(rows),
    "plan_legality_rate_available": round(legal_rate, 3),
    "raw_best_plan_legality_rate_available": round(raw_hits / max(1, len(avail)), 3),
    "not_available_laps": not_available,
    "illegal_when_available": [r["lap"] for r in avail if not r["legal_plan"]],
    "call_flips": flips,
    "unannounced_stops": unannounced,
}}))
"""


def _metrics_in_worktree(wt: Path, fixture_root: Path) -> dict[str, Any]:
    script = _legacy_replay_script(fixture_root)
    env = {
        **os.environ,
        "F1_RADIO_PLANNER": "rules",
        "F1_PG_ENABLED": "0",
        "PYTHONPATH": str(wt),
    }
    out = subprocess.check_output(
        [sys.executable, "-c", script],
        cwd=wt,
        env=env,
        text=True,
        stderr=subprocess.DEVNULL,
    )
    return json.loads(out.strip())


def _baseline_via_worktree(commit: str, root: Path) -> dict[str, Any]:
    wt = Path(tempfile.mkdtemp(prefix="phase5-baseline-", dir=root))
    subprocess.check_call(
        ["git", "worktree", "add", "--detach", str(wt), commit],
        cwd=root,
        stderr=subprocess.DEVNULL,
    )
    try:
        return _metrics_in_worktree(wt, root)
    finally:
        subprocess.call(["git", "worktree", "remove", "--force", str(wt)], cwd=root)


def main() -> None:
    from telemetry.phase5_monza_fixture import monza_27_scenario

    parser = argparse.ArgumentParser()
    parser.add_argument("--metrics-only", action="store_true", help="Print monza metrics JSON only")
    args = parser.parse_args()
    monza = monza_27_scenario()
    after = replay_metrics(monza, total_laps=27, track_id=11)
    if args.metrics_only:
        print(json.dumps(after))
        return
    root = Path(__file__).resolve().parents[1]
    try:
        before = _baseline_via_worktree(BASELINE_COMMIT, root)
    except (subprocess.CalledProcessError, OSError, json.JSONDecodeError) as exc:
        before = {"error": f"baseline at {BASELINE_COMMIT} failed: {exc}"}
    real = replay_real_fixtures(root)
    out = {
        "baseline_commit": BASELINE_COMMIT,
        "before_monza_synthetic": before,
        "after_monza_synthetic": after,
        "scenario": "monza_27_50pct",
        "real_processed_slices": real,
        "legality_notes": (
            "plan_legality_rate_available uses filtered best plan vs compound rule; "
            "raw_best_plan_legality_rate_available evaluates the cheapest plan before wear-cliff filter. "
            "lap 27 (race end) may be not available when no feasible plan remains."
        ),
    }
    path = root / "docs" / "PHASE5_FIXES_BUILD21.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()