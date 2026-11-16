"""Read-only player lap history tool (Block 4)."""
from __future__ import annotations

from typing import Any, Mapping

from telemetry.voice_talkback.context import _int, _num, _player_row
from telemetry.voice_talkback.v2.contract import ToolReport


def _lap_list(telemetry: Mapping[str, Any], player_idx: int) -> list[dict[str, Any]]:
    hist = telemetry.get("session_history_by_car") if isinstance(telemetry.get("session_history_by_car"), dict) else {}
    block = hist.get(player_idx) or hist.get(str(player_idx))
    rows: list[dict[str, Any]] = []
    if isinstance(block, dict):
        for lap in block.get("laps") or []:
            if not isinstance(lap, dict):
                continue
            ms = _int(lap.get("lap_time_ms"))
            if ms is None or ms < 40000 or ms > 180000:
                continue
            rows.append({"lap_number": lap.get("lap_number"), "lap_time_ms": ms})
    if rows:
        return rows
    row = _player_row(telemetry)
    if row:
        ms = _int(row.get("last_lap_time_ms"))
        if ms is not None:
            return [{"lap_number": row.get("current_lap_num"), "lap_time_ms": ms}]
    return []


def player_lap_history(session: Any, args: Mapping[str, Any]) -> ToolReport:
    telem = session.snapshot if isinstance(session.snapshot, dict) else {}
    player_idx = _int(telem.get("player_car_index"))
    mode = str(args.get("mode") or "last")
    count = _int(args.get("count")) or 3
    laps = _lap_list(telem, int(player_idx or -1))
    basis = {"player_index": player_idx, "mode": mode, "count": count}
    if not laps:
        return ToolReport(
            name="get_player_lap_history",
            available=False,
            source="missing",
            session_uid=session.race_context().session_uid if hasattr(session, "race_context") else None,
            basis=basis,
            result={"laps": [], "mode": mode},
            error="no_history",
        )
    window = laps[-max(1, min(8, count)) :]
    if mode == "best":
        best = min(laps, key=lambda r: int(r["lap_time_ms"]))
        window = [best]
    elif mode == "compare_last_three":
        window = laps[-3:]
    elif mode == "last":
        window = [laps[-1]]
    deltas = []
    for i in range(1, len(window)):
        a, b = int(window[i - 1]["lap_time_ms"]), int(window[i]["lap_time_ms"])
        deltas.append({"from_lap_ms": a, "to_lap_ms": b, "delta_ms": b - a})
    return ToolReport(
        name="get_player_lap_history",
        available=True,
        source="live_udp",
        session_uid=session.race_context().session_uid if hasattr(session, "race_context") else None,
        basis=basis,
        result={"laps": window, "deltas": deltas, "mode": mode},
        error=None,
    )


RACE_TOOL_HANDLERS = {"get_player_lap_history": player_lap_history}
PLAYER_LAP_TOOL_NAMES = frozenset(RACE_TOOL_HANDLERS)