"""Run the Singapore-calibrated 22-car race and score the shadow undercut.

Synthetic output stays in ``models/phase8/shadow_undercut_v1``. Nothing is
written to Postgres.

    python -m telemetry.shadow_undercut_eval
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from telemetry.race_sim import (
    DEFAULT_LAPS,
    DEFAULT_SEED,
    N_CARS,
    PLAYER_INDEX,
    RaceSim,
    _order,
    build_sim,
    consistency_errors,
    observe,
    run_lap,
)
from telemetry.shadow_undercut import UndercutConfig, evaluate
from telemetry.strategy_snapshot import append_jsonl, build_snapshot, simulated_forecast

HORIZON = 2


def _position(sim: RaceSim, index: int) -> int:
    return next(i for i, car in enumerate(_order(sim.cars), start=1) if car.index == index)


def _branch(sim: RaceSim, pit_lap: int, until: int) -> RaceSim:
    clone = sim.clone()
    clone.set_player_pits([pit_lap])
    while clone.lap < until:
        run_lap(clone)
    return clone


def evaluate_race(sim: RaceSim, config: UndercutConfig | None = None) -> Dict[str, Any]:
    cfg = config or UndercutConfig(horizon_laps=HORIZON)
    if sim.lap != 0:
        raise RuntimeError("evaluate_race starts from the grid")
    laps: List[Dict[str, Any]] = []
    decisions: List[Dict[str, Any]] = []
    snapshots: List[Dict[str, Any]] = []
    while sim.lap < sim.total_laps:
        run_lap(sim)
        ordered = _order(sim.cars)
        laps.append(
            {
                "lap": sim.lap,
                "order": [c.index for c in ordered],
                "gaps_ms": [int(round(ordered[i].elapsed_ms - ordered[i - 1].elapsed_ms)) for i in range(1, N_CARS)],
                "player_position": _position(sim, PLAYER_INDEX),
                "player_compound": sim.player().compound,
                "player_age": sim.player().age,
                "pitting": [c.index for c in sim.cars if c.pit_status == 1],
            }
        )
        obs = observe(sim)
        snap = build_snapshot(
            obs,
            completed_lap=sim.lap,
            pit_loss_s=sim.pit_loss_ms / 1000.0,
            forecast=simulated_forecast(
                obs["player"],
                degradation_ms_per_lap=sim.degradation_ms_per_lap,
                compound_offsets=sim.compound_offsets,
            ),
        )
        snapshots.append(snap)
        if sim.lap < 2 or sim.lap + cfg.horizon_laps >= sim.total_laps:
            continue
        decision = evaluate(snap, cfg)
        ahead_idx = decision.get("ahead_vehicle_idx")
        ahead = next((c for c in sim.cars if c.index == ahead_idx), None)
        unexpected = bool(
            ahead and any(sim.lap < pit <= sim.lap + cfg.horizon_laps for pit in ahead.pit_laps)
        )
        before = _position(sim, PLAYER_INDEX)
        stops_before = sim.player().stops
        box = _branch(sim, sim.lap + 1, sim.lap + cfg.horizon_laps)
        stay = _branch(sim, sim.lap + cfg.horizon_laps, sim.lap + cfg.horizon_laps)
        if box.player().stops != stops_before + 1 or stay.player().stops != stops_before + 1:
            decisions.append(
                {
                    "completed_lap": sim.lap,
                    "recommendation": decision.get("recommendation"),
                    "status": "excluded",
                    "reasons": ["counterfactual pit was not applied on both branches"],
                    "pit_timing_advantage_s": decision.get("pit_timing_advantage_s"),
                    "opponent_undercut_feasibility": decision.get("opponent_undercut_feasibility"),
                    "ahead_vehicle_idx": ahead_idx,
                    "counterfactual": {"included": False, "reason": "pit_not_applied"},
                }
            )
            continue
        pit_only = sim.clone()
        pit_only.set_player_pits([sim.lap + 1])
        run_lap(pit_only)
        predicted = decision.get("predicted_rejoin_position")
        actual_rejoin = _position(pit_only, PLAYER_INDEX)
        box_elapsed = box.player().elapsed_ms
        stay_elapsed = stay.player().elapsed_ms
        margin = cfg.deadband_s * 1000.0
        if box_elapsed < stay_elapsed - margin:
            truth = "box"
        elif stay_elapsed < box_elapsed - margin:
            truth = "stay"
        else:
            truth = "tie"
        rec = decision.get("recommendation")
        decisions.append(
            {
                "completed_lap": sim.lap,
                "recommendation": rec,
                "status": decision.get("status"),
                "reasons": decision.get("reasons"),
                "pit_timing_advantage_s": decision.get("pit_timing_advantage_s"),
                "opponent_undercut_feasibility": decision.get("opponent_undercut_feasibility"),
                "predicted_rejoin_position": predicted,
                "ahead_vehicle_idx": ahead_idx,
                "opponent_pitted_inside_horizon": unexpected,
                "counterfactual": {
                    "included": True,
                    "box_elapsed_ms": int(round(box_elapsed)),
                    "stay_elapsed_ms": int(round(stay_elapsed)),
                    "time_delta_box_minus_stay_ms": int(round(box_elapsed - stay_elapsed)),
                    "box_position": _position(box, PLAYER_INDEX),
                    "stay_position": _position(stay, PLAYER_INDEX),
                    "actual_position_gain": before - _position(box, PLAYER_INDEX),
                    "truth": truth,
                    "opponents_share_pit_plan": all(
                        box.cars[i].pit_laps == stay.cars[i].pit_laps
                        for i in range(N_CARS)
                        if i != PLAYER_INDEX
                    ),
                    "same_noise": box.noise == stay.noise,
                    "rejoin_position_predicted": predicted,
                    "rejoin_position_actual": actual_rejoin,
                    "rejoin_error": None if predicted is None else predicted - actual_rejoin,
                    "rejoin_note": "lap-synchronous rank after the pit lap, not the moment of pit exit",
                },
            }
        )
    errors = consistency_errors(sim)
    return {
        "seed": sim.seed,
        "track_id": sim.track_id,
        "track_name": sim.track_name,
        "total_laps": sim.total_laps,
        "cars": N_CARS,
        "player_index": PLAYER_INDEX,
        "consistency_errors": errors,
        "strategies": [
            {"index": c.index, "strategy": c.strategy, "pit_laps": list(c.pit_laps), "compounds": list(c.compounds), "stops": c.stops}
            for c in sim.cars
        ],
        "laps": laps,
        "snapshots": snapshots,
        "decisions": decisions,
    }


def _summary(result: Dict[str, Any]) -> Dict[str, Any]:
    decisions = [d for d in result["decisions"] if d.get("counterfactual", {}).get("included", True)]
    excluded = [d for d in result["decisions"] if d.get("counterfactual", {}).get("included") is False]

    def count(name: str) -> int:
        return sum(1 for d in decisions if d.get("recommendation") == name)

    calls = [
        d for d in decisions
        if d.get("recommendation") in ("box_shadow", "stay_out_shadow")
        and d.get("counterfactual", {}).get("truth") in ("box", "stay")
    ]

    def side(rec: str) -> str:
        return "box" if rec == "box_shadow" else "stay"

    matrix = {"box_shadow": {"box": 0, "stay": 0, "tie": 0}, "stay_out_shadow": {"box": 0, "stay": 0, "tie": 0}, "near_tie": {"box": 0, "stay": 0, "tie": 0}}
    for d in decisions:
        rec = d.get("recommendation")
        truth = d.get("counterfactual", {}).get("truth")
        if rec in matrix and truth in ("box", "stay", "tie"):
            matrix[rec][truth] += 1
    fp = matrix["box_shadow"]["stay"]
    fn = matrix["stay_out_shadow"]["box"]
    box_calls = sum(matrix["box_shadow"].values())
    stay_calls = sum(matrix["stay_out_shadow"].values())
    deltas = [d["counterfactual"]["time_delta_box_minus_stay_ms"] for d in decisions if "time_delta_box_minus_stay_ms" in d.get("counterfactual", {})]
    deltas_sorted = sorted(deltas)
    regrets = []
    for d in calls:
        delta = d["counterfactual"]["time_delta_box_minus_stay_ms"]
        if d["recommendation"] == "box_shadow":
            regrets.append(max(0, delta))
        else:
            regrets.append(max(0, -delta))
    rejoin = [d["counterfactual"]["rejoin_error"] for d in decisions if d.get("counterfactual", {}).get("rejoin_error") is not None and d.get("recommendation") in ("box_shadow", "stay_out_shadow", "near_tie")]
    feasible = sum(1 for d in decisions if d.get("opponent_undercut_feasibility") == "feasible_in_horizon")
    return {
        "evaluated": len(decisions),
        "excluded_counterfactuals": len(excluded),
        "box_shadow": count("box_shadow"),
        "stay_out_shadow": count("stay_out_shadow"),
        "near_tie": count("near_tie"),
        "insufficient_evidence": count("insufficient_evidence"),
        "decision_coverage": (len(calls) / len(decisions)) if decisions else None,
        "confusion_among_non_tie_truth_only": {
            "box_shadow_and_box_faster": matrix["box_shadow"]["box"],
            "box_shadow_and_stay_faster": fp,
            "stay_out_shadow_and_stay_faster": matrix["stay_out_shadow"]["stay"],
            "stay_out_shadow_and_box_faster": fn,
        },
        "false_positive_rate_among_box_calls": (fp / box_calls) if box_calls else None,
        "false_negative_rate_among_stay_calls": (fn / stay_calls) if stay_calls else None,
        "false_negative_rate_note": "Undefined when there are no stay_out_shadow calls. Near-ties are not false negatives.",
        "near_tie_where_box_was_faster": matrix["near_tie"]["box"],
        "near_tie_where_stay_was_faster": matrix["near_tie"]["stay"],
        "mean_time_delta_box_minus_stay_ms": (sum(deltas) / len(deltas)) if deltas else None,
        "median_time_delta_box_minus_stay_ms": deltas_sorted[len(deltas_sorted) // 2] if deltas_sorted else None,
        "mean_call_regret_ms": (sum(regrets) / len(regrets)) if regrets else None,
        "opponent_undercut_feasible_in_horizon": feasible,
        "mean_rejoin_position_error": (sum(rejoin) / len(rejoin)) if rejoin else None,
        "rejoin_error_definition": "predicted rank after the pit lap minus the lap-synchronous rank. Not pit-exit position.",
        "note": (
            "Calls are early-pit versus a stop two laps later. Agreement with the faster "
            "branch is not overall strategy accuracy and is not an undercut result. "
            "This is the simulator, not an F1 26 race."
        ),
    }


def write_artifacts(root: Path, result: Dict[str, Any]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    summary = _summary(result)
    race = {
        "seed": result["seed"],
        "track_name": result["track_name"],
        "track_id": result["track_id"],
        "total_laps": result["total_laps"],
        "cars": result["cars"],
        "player_index": result["player_index"],
        "consistency_errors": result["consistency_errors"],
        "strategies": result["strategies"],
        "final_order": result["laps"][-1]["order"] if result["laps"] else [],
        "laps": result["laps"],
    }
    (root / "FULL_GRID_RACE_RESULTS.json").write_text(json.dumps(race, indent=2), encoding="utf-8")
    snap_path = root / "STRATEGIC_SNAPSHOTS.jsonl"
    if snap_path.exists():
        snap_path.unlink()
    for snap in result["snapshots"]:
        append_jsonl(snap_path, snap)
    (root / "SHADOW_UNDERCUT_RESULTS.json").write_text(
        json.dumps({"summary": summary, "decisions": result["decisions"]}, indent=2),
        encoding="utf-8",
    )
    (root / "COUNTERFACTUAL_EVALUATION.json").write_text(
        json.dumps(
            {
                "summary": summary,
                "rows": [
                    {
                        "completed_lap": d["completed_lap"],
                        "recommendation": d["recommendation"],
                        "truth": d["counterfactual"]["truth"],
                        "box_elapsed_ms": d["counterfactual"]["box_elapsed_ms"],
                        "stay_elapsed_ms": d["counterfactual"]["stay_elapsed_ms"],
                        "rejoin_error": d["counterfactual"]["rejoin_error"],
                        "opponent_pitted_inside_horizon": d["opponent_pitted_inside_horizon"],
                        "opponents_share_pit_plan": d["counterfactual"]["opponents_share_pit_plan"],
                    }
                    for d in result["decisions"]
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def _shift_opponent_pits(sim: RaceSim, delta: int) -> None:
    if delta == 0:
        return
    for car in sim.cars:
        if car.is_player:
            continue
        shifted = []
        prev = 0
        for pit in car.pit_laps:
            nxt = pit + delta
            if prev and nxt < prev + 12:
                nxt = prev + 12
            if 1 < nxt < sim.total_laps:
                shifted.append(nxt)
                prev = nxt
        car.pit_laps = tuple(shifted)


def sensitivity_grid() -> List[Dict[str, Any]]:
    """Predefined grid. Every row is reported. Nothing is selected for a better score."""
    rows: List[Dict[str, Any]] = []

    def one(label: str, **kw: Any) -> None:
        sim = build_sim(
            DEFAULT_LAPS,
            int(kw.get("seed", DEFAULT_SEED)),
            pit_loss_ms=float(kw.get("pit_loss_ms", 20855)),
            degradation_ms_per_lap=float(kw.get("degradation_ms_per_lap", 37.5)),
            traffic_scale=float(kw.get("traffic_scale", 1.0)),
            c3_offset_ms=kw.get("c3_offset_ms"),
        )
        _shift_opponent_pits(sim, int(kw.get("opponent_pit_shift", 0)))
        result = evaluate_race(sim, UndercutConfig(deadband_s=float(kw.get("deadband_s", 0.5))))
        summary = _summary(result)
        rows.append(
            {
                "label": label,
                "seed": sim.seed,
                "pit_loss_ms": sim.pit_loss_ms,
                "degradation_ms_per_lap": sim.degradation_ms_per_lap,
                "traffic_scale": sim.traffic_scale,
                "c3_offset_ms": sim.compound_offsets.get(18),
                "opponent_pit_shift": int(kw.get("opponent_pit_shift", 0)),
                "deadband_s": float(kw.get("deadband_s", 0.5)),
                "consistent": result["consistency_errors"] == [],
                "box_shadow": summary["box_shadow"],
                "stay_out_shadow": summary["stay_out_shadow"],
                "near_tie": summary["near_tie"],
                "insufficient_evidence": summary["insufficient_evidence"],
                "undercut_feasible": summary["opponent_undercut_feasible_in_horizon"],
                "mean_time_delta_box_minus_stay_ms": summary["mean_time_delta_box_minus_stay_ms"],
                "false_positive_box_calls": summary["confusion_among_non_tie_truth_only"]["box_shadow_and_stay_faster"],
            }
        )

    for pit in (16000, 18855, 20855, 24000, 28000):
        one("pit_loss", pit_loss_ms=pit)
    for deg in (0.0, 20.0, 37.5, 80.0):
        one("degradation", degradation_ms_per_lap=deg)
    for scale in (0.0, 1.0, 2.0):
        one("traffic", traffic_scale=scale)
    for c3 in (0.0, 276.0, 600.0):
        one("c3_offset", c3_offset_ms=c3)
    for shift in (-4, 0, 4):
        one("opponent_pits", opponent_pit_shift=shift)
    for band in (0.25, 0.5, 1.0):
        one("deadband", deadband_s=band)
    for seed in (810, 811, 812):
        one("seed", seed=seed)
    return rows


def main() -> None:
    root = Path(__file__).resolve().parents[1] / "models" / "phase8" / "shadow_undercut_v1"
    sim = build_sim(DEFAULT_LAPS, DEFAULT_SEED)
    result = evaluate_race(sim)
    if result["consistency_errors"]:
        raise SystemExit("inconsistent race: " + "; ".join(result["consistency_errors"]))
    write_artifacts(root, result)
    grid = sensitivity_grid()
    (root / "SENSITIVITY_GRID.json").write_text(json.dumps(grid, indent=2), encoding="utf-8")
    print(json.dumps(_summary(result), indent=2))


if __name__ == "__main__":
    main()
