"""Read-only race timeline for the live pit strategy card.

Completed and active stints come from this session's stored laps (``stint_id``
in lap order). Planned stints come from the Phase 5 brief (``brief_strategy``
``stints``). Nothing here scores a plan or changes a call.

A stint's compound is the one its laps agree on, excluding the in-lap. If the
stored laps are not one unbroken run from lap 1, or a stint is unlabelled, the
history is reported as incomplete and no past stint is shown.
"""
from __future__ import annotations

from typing import Any, Optional, Sequence

from telemetry.strategy_sim import compound_label


def stint_history(snaps: Sequence[Any], completed_lap: int) -> dict[str, Any]:
    """Ordered stints for laps 1..completed_lap. ``complete`` False means do not draw the past."""
    laps = sorted((s for s in snaps if int(s.lap_number) <= int(completed_lap)), key=lambda s: int(s.lap_number))
    numbers = [int(s.lap_number) for s in laps]
    if not laps:
        return {"complete": False, "reason": "no_completed_laps", "stints": []}
    if numbers != list(range(1, int(completed_lap) + 1)):
        return {"complete": False, "reason": "laps_missing_or_duplicated", "stints": []}
    if any(s.stint_id is None for s in laps):
        return {"complete": False, "reason": "stint_id_missing", "stints": []}
    stints: list[dict[str, Any]] = []
    groups: list[list[Any]] = []
    for snap in laps:
        if groups and groups[-1][0].stint_id == snap.stint_id:
            groups[-1].append(snap)
        elif any(g[0].stint_id == snap.stint_id for g in groups):
            return {"complete": False, "reason": "stint_id_not_contiguous", "stints": []}
        else:
            groups.append([snap])
    for index, group in enumerate(groups):
        codes = {int(s.compound_at_start) for s in group if s.compound_at_start is not None and not s.is_inlap}
        if not codes:
            codes = {int(s.compound_at_start) for s in group if s.compound_at_start is not None}
        code = next(iter(codes)) if len(codes) == 1 else None
        stints.append(
            {
                "index": index + 1,
                "stint_id": int(group[0].stint_id),
                "compound": code,
                "compound_name": compound_label(code),
                "start_lap": int(group[0].lap_number),
                "end_lap": int(group[-1].lap_number),
                "laps": len(group),
            }
        )
    return {"complete": True, "reason": None, "stints": stints}


def _entry(
    index: int,
    status: str,
    code: Optional[int],
    start: Optional[int],
    end: Optional[int],
    start_boundary: Optional[str],
    end_boundary: Optional[str],
    labels: dict[str, Any],
) -> dict[str, Any]:
    return {
        "index": index,
        "status": status,
        "compound": code,
        "compound_name": compound_label(code),
        "visual": labels.get(str(code)) if code is not None else None,
        "start_lap": start,
        "end_lap": end,
        "laps": None if start is None or end is None else end - start + 1,
        "start_boundary": start_boundary,
        "end_boundary": end_boundary,
    }


def stint_timeline(
    snaps: Sequence[Any],
    completed_lap: int,
    strategy: Optional[dict[str, Any]],
    *,
    session_uid: Any = None,
    total_laps: Optional[int] = None,
) -> dict[str, Any]:
    """Completed, active and planned stints in race order.

    Boundaries: ``race_start`` and ``observed`` come from stored laps,
    ``planned`` from the Phase 5 stops, ``finish`` is the race distance.
    ``visual`` is the session's own tyre label from ``cost_basis.tyre_labels``
    (softs / mediums / hards / inters / wets) and stays None when unknown.
    """
    strategy = strategy if isinstance(strategy, dict) else {}
    basis = strategy.get("cost_basis") if isinstance(strategy.get("cost_basis"), dict) else {}
    labels = basis.get("tyre_labels") if isinstance(basis.get("tyre_labels"), dict) else {}
    total = strategy.get("total_laps") or total_laps
    history = stint_history(snaps, completed_lap)
    out: dict[str, Any] = {
        "session_uid": None if session_uid is None else str(session_uid),
        "completed_lap": int(completed_lap),
        "total_laps": None if total is None else int(total),
        "history_complete": history["complete"],
        "history_reason": history["reason"],
        "plan_available": bool(strategy.get("available")),
        "finished": bool(total) and int(completed_lap) >= int(total),
        "entries": [],
    }
    past = history["stints"]
    entries: list[dict[str, Any]] = []
    if out["finished"] and history["complete"]:
        for i, st in enumerate(past):
            end_kind = "finish" if i == len(past) - 1 else "observed"
            entries.append(
                _entry(i + 1, "completed", st["compound"], st["start_lap"], st["end_lap"],
                       "race_start" if i == 0 else "observed", end_kind, labels)
            )
        out["entries"] = entries
        return out
    remaining = strategy.get("stints") if out["plan_available"] and isinstance(strategy.get("stints"), list) else []
    current_code = basis.get("current_compound")
    active_hist = past[-1] if past else None
    if active_hist is not None and current_code is not None and active_hist["compound"] not in (None, int(current_code)):
        out.update(history_complete=False, history_reason="history_compound_disagrees_with_plan")
        past, active_hist = [], None
    for i, st in enumerate(past[:-1] if active_hist is not None else []):
        entries.append(
            _entry(len(entries) + 1, "completed", st["compound"], st["start_lap"], st["end_lap"],
                   "race_start" if i == 0 else "observed", "observed", labels)
        )
    if remaining:
        first = remaining[0]
        start = active_hist["start_lap"] if active_hist is not None else None
        start_kind = None if active_hist is None else ("race_start" if active_hist["start_lap"] == 1 else "observed")
        entries.append(
            _entry(len(entries) + 1, "active", first.get("compound", current_code), start, first.get("end_lap"),
                   start_kind, "planned" if first.get("pit_after") else "finish", labels)
        )
        for st in remaining[1:]:
            entries.append(
                _entry(len(entries) + 1, "planned", st.get("compound"), st.get("start_lap"), st.get("end_lap"),
                       "planned", "planned" if st.get("pit_after") else "finish", labels)
            )
    elif active_hist is not None:
        entries.append(
            _entry(len(entries) + 1, "active", active_hist["compound"], active_hist["start_lap"], None,
                   "race_start" if active_hist["start_lap"] == 1 else "observed", None, labels)
        )
    out["entries"] = entries
    return out
