"""Write the small shadow-evaluation summaries. Does not modify PostgreSQL."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from telemetry.opponent_strategy_shadow import evaluate_strategy  # noqa: E402
from telemetry.pit_rejoin_shadow import predict_rejoin  # noqa: E402
from telemetry.race_sim import DEFAULT_SEED, build_sim, observe, run_lap  # noqa: E402
from telemetry.strategy_snapshot import build_snapshot  # noqa: E402

OUT = Path(__file__).resolve().parent
MEXICO = 8855599828151813276


def _snap_from_obs(obs, completed, pit_s, fresh):
    snap = build_snapshot(
        obs,
        completed_lap=completed,
        pit_loss_s=pit_s,
        forecast={
            "source": "simulated_calibration",
            "current_pace_ms": obs["player"]["last_lap_time_ms"],
            "fresh_pace_ms": fresh,
            "degradation_ms_per_lap": 80,
        },
    )
    snap["telemetry_current_lap"] = completed + 1
    return snap


def synthetic() -> dict:
    sim = build_sim(seed=DEFAULT_SEED)
    for _ in range(20):
        run_lap(sim)
    obs = observe(sim)
    fresh = int(obs["player"]["last_lap_time_ms"])
    snap = _snap_from_obs(obs, 20, 20.855, fresh=fresh)
    rejoin = predict_rejoin(
        snap,
        pit_entry_lap=21,
        pit_loss_s=20.855,
        pit_loss_evidence={"source": "synthetic_constant", "reliability": "simulator", "n_stops": 22},
    )
    strategy = evaluate_strategy(snap, pit_loss_s=20.855)
    return {
        "seed": DEFAULT_SEED,
        "laps": 62,
        "completed_lap": 20,
        "note": "The simulator rank is the order at a shared lap boundary, not the moment the car leaves the pit lane. It is not used as pit-exit truth.",
        "fresh_pace_assumption": "fresh pace set equal to the player's last lap; no invented undercut pace",
        "player_position_at_lap_boundary": obs["player"]["position"],
        "rejoin_status": rejoin["status"],
        "predicted_rejoin_position": rejoin["predicted_rejoin_position"],
        "rejoin_position_range": rejoin["rejoin_position_range"],
        "traffic_risk": rejoin["traffic_risk"],
        "evidence_quality": rejoin["evidence_quality"],
        "strategy_recommendation": strategy["recommendation"],
        "outcome_kind": strategy.get("outcome_kind"),
        "target_role": (strategy.get("target") or {}).get("role"),
    }


def mexico() -> dict:
    from telemetry.lap_builder import connect

    conn = connect()
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
    cur.execute(
        "SELECT completed_lap, payload FROM strategy_snapshot WHERE session_uid = %s ORDER BY 1",
        (MEXICO,),
    )
    rows = []
    for lap, payload in cur.fetchall():
        snap = payload if isinstance(payload, dict) else json.loads(payload)
        rejoin = predict_rejoin(
            snap,
            pit_entry_lap=lap + 1,
            pit_loss_s=snap.get("pit_loss_s"),
            pit_loss_evidence=snap.get("pit_loss_evidence"),
        )
        strategy = evaluate_strategy(snap, pit_loss_s=snap.get("pit_loss_s"))
        usable = sum(1 for c in snap.get("opponents") or [] if c.get("gap_source") == "observed_udp" and c.get("gap_usable"))
        rows.append({
            "lap": lap,
            "observed_udp_usable": usable,
            "rejoin_status": rejoin["status"],
            "rejoin_position": rejoin.get("predicted_rejoin_position"),
            "rejoin_range": rejoin.get("rejoin_position_range"),
            "traffic_risk": rejoin.get("traffic_risk"),
            "strategy": strategy["recommendation"],
            "player_position": (snap.get("player") or {}).get("position"),
        })
    cur.close()
    conn.close()
    return {"session_uid": str(MEXICO), "laps": rows}


def main() -> None:
    doc = {"synthetic_singapore": synthetic()}
    try:
        doc["mexico_five_lap"] = mexico()
    except Exception as exc:
        doc["mexico_five_lap"] = {"error": str(exc)}
    (OUT / "eval_summary.json").write_text(json.dumps(doc, indent=2), encoding="utf-8")
    print(json.dumps(doc, indent=2))


if __name__ == "__main__":
    main()
