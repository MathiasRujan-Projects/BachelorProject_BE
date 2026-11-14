"""E0: Phase 5 forecast vs lap-to-lap persistence (ORCHESTRATOR_P6_DESIGN §7.3)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from telemetry.lap_builder import find_backend_dir
from telemetry.replay.processed import ProcessedSource, load_processed
from telemetry.strategy_model import evaluate_loro, write_json

DEFAULT_REPLAY_SOURCES: tuple[str, ...] = (
    "models/phase6/synthetic_race_barcelona/v2/scenario_A_normal.jsonl",
    "models/phase6/synthetic_race_barcelona/v2/scenario_B_aggressive.jsonl",
    "models/phase6/synthetic_race_barcelona/v2/scenario_C_smooth.jsonl",
    "models/phase6/synthetic_race_barcelona/v2/scenario_D_unpredictable.jsonl",
)

E0_WEAR_HORIZON = 1


def _snapshots_from_sources(sources: Sequence[str], *, root: Optional[Path] = None) -> tuple[list[Any], list[str]]:
    root = root or find_backend_dir()
    snaps: list[Any] = []
    labels: list[str] = []
    for rel in sources:
        path = str((root / rel).resolve()) if not Path(rel).is_absolute() else rel
        source: ProcessedSource = load_processed(path)
        snaps.extend(source.snapshots)
        labels.append(path)
    return snaps, labels


def _laps_evaluated(evaluation: dict[str, Any], horizon: int = E0_WEAR_HORIZON) -> int:
    block = evaluation.get("aggregate", {}).get(str(horizon), {}).get("wear_end_pct", {})
    return int(block.get("n") or 0)


def _beats_persistence(evaluation: dict[str, Any], horizon: int = E0_WEAR_HORIZON) -> bool:
    block = evaluation.get("aggregate", {}).get(str(horizon), {}).get("wear_end_pct", {})
    beats = block.get("phase5_beats_naive_last")
    return beats is True


def build_e0_forecast_report(
    sources: Optional[Sequence[str]] = None,
    *,
    root: Optional[Path] = None,
) -> dict[str, Any]:
    """Score Phase 5 vs ``naive_last`` on tyre wear at horizon 1."""
    paths = tuple(sources) if sources else DEFAULT_REPLAY_SOURCES
    snapshots, resolved = _snapshots_from_sources(paths, root=root)
    if not snapshots:
        raise ValueError("no replay snapshots for E0")
    evaluation = evaluate_loro(snapshots, horizons=[E0_WEAR_HORIZON])
    wear = evaluation.get("aggregate", {}).get(str(E0_WEAR_HORIZON), {}).get("wear_end_pct", {})
    return {
        "schema": "phase5_forecast_vs_persistence_v1",
        "beats_persistence": _beats_persistence(evaluation),
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "laps_evaluated": _laps_evaluated(evaluation),
        "sources": resolved,
        "horizon": E0_WEAR_HORIZON,
        "target": "wear_end_pct",
        "protocol": evaluation.get("protocol"),
        "n_folds": evaluation.get("n_folds"),
        "wear_end_pct": wear,
    }


def e0_report_path(*, root: Optional[Path] = None) -> Path:
    return (root or find_backend_dir()) / "reports" / "phase5_forecast_vs_persistence.json"


def write_e0_forecast_report(
    payload: dict[str, Any],
    *,
    path: Optional[Path] = None,
) -> Path:
    target = path or e0_report_path()
    write_json(target, payload)
    return target


def load_e0_forecast_report(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("E0 report must be a JSON object")
    if "beats_persistence" not in data:
        raise ValueError("E0 report missing beats_persistence")
    return data


__all__ = [
    "DEFAULT_REPLAY_SOURCES",
    "build_e0_forecast_report",
    "e0_report_path",
    "load_e0_forecast_report",
    "write_e0_forecast_report",
]