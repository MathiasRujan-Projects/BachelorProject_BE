"""Record per-lap strategy evaluation into the user SQLite store."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Mapping, Optional


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fingerprint(strategy: Mapping[str, Any]) -> tuple[Any, ...]:
    stops = strategy.get("stops")
    stop_laps: tuple[Any, ...] = ()
    if isinstance(stops, list):
        stop_laps = tuple(
            sorted(
                (
                    row.get("lap"),
                    row.get("compound"),
                    row.get("compound_name"),
                )
                for row in stops
                if isinstance(row, dict)
            )
        )
    return (
        strategy.get("available"),
        strategy.get("call"),
        strategy.get("target_lap"),
        strategy.get("recommended_compound"),
        strategy.get("recommended_tyre"),
        bool(strategy.get("repair_front_wing")),
        stop_laps,
    )


def _summary_text(strategy: Mapping[str, Any]) -> str:
    parts = []
    call = strategy.get("call")
    if call:
        parts.append(str(call))
    target = strategy.get("target_lap")
    if target is not None:
        parts.append(f"stop lap {target}")
    tyre = strategy.get("recommended_tyre") or strategy.get("recommended_compound")
    if tyre:
        parts.append(str(tyre))
    stops = strategy.get("stops")
    if isinstance(stops, list) and stops:
        plan = ", ".join(
            f"L{row.get('lap')} {row.get('compound_name') or row.get('compound')}"
            for row in stops
            if isinstance(row, dict) and row.get("lap") is not None
        )
        if plan:
            parts.append(plan)
    if not parts:
        return json.dumps(strategy, sort_keys=True, default=str)[:220]
    return ". ".join(parts)


def record_strategy_brief_update(
    payload: Mapping[str, Any],
    *,
    previous: Optional[Mapping[str, Any]] = None,
) -> None:
    strategy = payload.get("strategy")
    if not isinstance(strategy, dict) or not strategy.get("available"):
        return
    prev = None
    if isinstance(previous, dict):
        prev = previous.get("strategy")
    fp = _fingerprint(strategy)
    if isinstance(prev, dict) and prev.get("available") and _fingerprint(prev) == fp:
        return
    session_uid = payload.get("session_uid")
    if session_uid in (None, ""):
        return
    try:
        lap = int(payload.get("lap") or payload.get("live_lap") or 0)
    except (TypeError, ValueError):
        lap = 0
    from telemetry.userdb.hooks import get_recorder

    rec = get_recorder()
    if rec is None:
        return
    try:
        rec.offer_strategy(
            {
                "text": _summary_text(strategy),
                "kind": "strategy",
                "lap_number": lap,
                "emitted_utc": payload.get("updated_utc") or _utc_now(),
                "source": "race_brief",
                "event_id": f"brief_strategy_l{lap}_{abs(hash(fp)) & 0xFFFFFF:06x}",
                "strategy": dict(strategy),
            },
            session_uid=session_uid,
        )
    except Exception:
        pass