"""Read-only player lap history tool (Block 4)."""
from __future__ import annotations

from typing import Any, Mapping

from telemetry.engineer_v2.tools_race import build_race_field, resolve_driver
from telemetry.voice_talkback.context import _int, _player_row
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


def _last_lap_ms(telemetry: Mapping[str, Any], vehicle_idx: int) -> int | None:
    laps = _lap_list(telemetry, vehicle_idx)
    if laps:
        return int(laps[-1]["lap_time_ms"])
    for row in telemetry.get("cars_progress") or []:
        if not isinstance(row, dict):
            continue
        idx = _int(row.get("index", row.get("vehicle_idx")))
        if idx == vehicle_idx:
            ms = _int(row.get("last_lap_time_ms"))
            if ms is not None:
                return ms
    return None


def _best_lap_ms(telemetry: Mapping[str, Any], vehicle_idx: int) -> int | None:
    laps = _lap_list(telemetry, vehicle_idx)
    if not laps:
        return None
    return int(min(laps, key=lambda r: int(r["lap_time_ms"]))["lap_time_ms"])


def _car_brief(car: Mapping[str, Any], lap_ms: int | None, *, best_ms: int | None = None) -> dict[str, Any]:
    name = str(car.get("name") or "").strip()
    title = name.title() if name else "That car"
    out: dict[str, Any] = {
        "vehicle_idx": car.get("vehicle_idx", car.get("index")),
        "race_number": _int(car.get("race_number")),
        "name": title,
        "position": _int(car.get("position")),
    }
    if lap_ms is not None:
        out["last_lap_time_ms"] = lap_ms
        out["last_lap_s"] = round(lap_ms / 1000.0, 3)
    if best_ms is not None:
        out["best_lap_time_ms"] = best_ms
        out["best_lap_s"] = round(best_ms / 1000.0, 3)
    return out


def compare_lap_times(session: Any, args: Mapping[str, Any]) -> ToolReport:
    telem = session.snapshot if isinstance(session.snapshot, dict) else {}
    brief = session.brief if isinstance(session.brief, dict) else {}
    query = str(args.get("query") or getattr(session, "question", "") or "")
    mode = str(args.get("mode") or "last")
    field = build_race_field(telem, brief)
    player_idx = _int(telem.get("player_car_index"))
    basis = {"mode": mode, "query": query, "player_index": player_idx}
    player_row = _player_row(telem) or {}
    if player_idx is None:
        return ToolReport(
            name="compare_lap_times",
            available=False,
            source="missing",
            session_uid=session.race_context().session_uid if hasattr(session, "race_context") else None,
            basis=basis,
            result={},
            error="no_player",
        )
    rival, kind, trace = resolve_driver(query, field)
    if rival is None or kind in ("missing", "ambiguous", "team_ambiguous"):
        return ToolReport(
            name="compare_lap_times",
            available=False,
            source="missing",
            session_uid=session.race_context().session_uid if hasattr(session, "race_context") else None,
            basis={**basis, "resolve": trace},
            result={"resolve_kind": kind},
            error="rival_missing",
        )
    rival_idx = _int(rival.get("vehicle_idx", rival.get("index")))
    rival_key = int(rival_idx) if rival_idx is not None else -1
    if mode == "best":
        player_ms = _best_lap_ms(telem, int(player_idx))
        rival_ms = _best_lap_ms(telem, rival_key) if rival_idx is not None else None
        if rival_ms is None:
            rival_ms = _int(rival.get("best_lap_time_ms"))
    else:
        player_ms = _last_lap_ms(telem, int(player_idx))
        rival_ms = _last_lap_ms(telem, rival_key) if rival_idx is not None else None
        if rival_ms is None:
            rival_ms = _int(rival.get("last_lap_time_ms"))
    if player_ms is None or rival_ms is None:
        return ToolReport(
            name="compare_lap_times",
            available=False,
            source="missing",
            session_uid=session.race_context().session_uid if hasattr(session, "race_context") else None,
            basis={**basis, "resolve": trace},
            result={"resolve_kind": kind},
            error="lap_missing",
        )
    delta_ms = int(player_ms) - int(rival_ms)
    delta_s = round(delta_ms / 1000.0, 3)
    player_part = _car_brief(
        {**player_row, "race_number": player_row.get("race_number"), "name": "You"},
        player_ms,
        best_ms=_best_lap_ms(telem, int(player_idx)) if mode == "last" else None,
    )
    player_part["race_number"] = _int(player_row.get("race_number"))
    rival_part = _car_brief(
        rival, rival_ms, best_ms=_best_lap_ms(telem, rival_key) if rival_idx is not None else None
    )
    sign = "matched"
    if delta_ms > 0:
        sign = "player_slower"
    elif delta_ms < 0:
        sign = "player_faster"
    return ToolReport(
        name="compare_lap_times",
        available=True,
        source="live_udp",
        session_uid=session.race_context().session_uid if hasattr(session, "race_context") else None,
        basis={**basis, "resolve": trace, "resolve_kind": kind},
        result={
            "mode": mode,
            "player": player_part,
            "rival": rival_part,
            "delta_ms": delta_ms,
            "delta_s": delta_s,
            "delta_sign": sign,
            "delta_explanation": "Positive delta_s means the player lap was slower than the rival lap.",
            "spoken_phrases": [
                f"{player_ms / 1000.0:.1f}",
                f"{rival_ms / 1000.0:.1f}",
                f"{abs(delta_s):.1f}",
            ],
        },
        error=None,
    )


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
    player_row = _player_row(telem) or {}
    return ToolReport(
        name="get_player_lap_history",
        available=True,
        source="live_udp",
        session_uid=session.race_context().session_uid if hasattr(session, "race_context") else None,
        basis=basis,
        result={
            "laps": window,
            "deltas": deltas,
            "mode": mode,
            "player_race_number": _int(player_row.get("race_number")),
        },
        error=None,
    )


RACE_TOOL_HANDLERS = {
    "get_player_lap_history": player_lap_history,
    "compare_lap_times": compare_lap_times,
}
PLAYER_LAP_TOOL_NAMES = frozenset(RACE_TOOL_HANDLERS)