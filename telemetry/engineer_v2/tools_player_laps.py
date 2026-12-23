"""Read-only player lap history tool (Block 4)."""
from __future__ import annotations

import statistics
from typing import Any, Mapping, Optional

from telemetry.engineer_v2.tools_race import build_race_field, resolve_driver
from telemetry.voice_talkback.context import _int, _player_row
from telemetry.voice_talkback.v2.contract import ToolReport

_LAP_MS_MIN = 40_000
_LAP_MS_MAX = 180_000


def _valid_lap_ms(value: Any) -> Optional[int]:
    ms = _int(value)
    if ms is None or ms < _LAP_MS_MIN or ms > _LAP_MS_MAX:
        return None
    return ms


def _lap_rows_raw(telemetry: Mapping[str, Any], vehicle_idx: int) -> list[dict[str, Any]]:
    hist = telemetry.get("session_history_by_car") if isinstance(telemetry.get("session_history_by_car"), dict) else {}
    block = hist.get(vehicle_idx)
    if block is None:
        block = hist.get(str(vehicle_idx))
    rows: list[dict[str, Any]] = []
    if not isinstance(block, dict):
        return rows
    for lap in block.get("laps") or []:
        if not isinstance(lap, dict):
            continue
        ms = _valid_lap_ms(lap.get("lap_time_ms"))
        if ms is None:
            continue
        rows.append(
            {
                "lap_number": lap.get("lap_number"),
                "lap_time_ms": ms,
                "pit": bool(lap.get("pit") or lap.get("is_inlap") or lap.get("is_outlap")),
            }
        )
    return rows


def _clean_lap_window(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], Optional[str]]:
    if not rows:
        return [], None
    non_pit = [r for r in rows if not r.get("pit")]
    note: Optional[str] = None
    if len(non_pit) < len(rows):
        note = "pit_lap_excluded"
    if not non_pit:
        return [], note
    times = [int(r["lap_time_ms"]) for r in non_pit]
    median = statistics.median(times)
    threshold = median * 1.15
    clean = [r for r in non_pit if int(r["lap_time_ms"]) <= threshold]
    if len(clean) < len(non_pit):
        note = note or "anomaly_lap_excluded"
    if not clean:
        clean = non_pit
    if len(clean) < len(rows):
        note = note or "used_last_clean_lap"
    return clean, note


def _lap_list(telemetry: Mapping[str, Any], vehicle_idx: int) -> list[dict[str, Any]]:
    rows = _lap_rows_raw(telemetry, vehicle_idx)
    clean, _ = _clean_lap_window(rows)
    if clean:
        return [{"lap_number": r.get("lap_number"), "lap_time_ms": int(r["lap_time_ms"])} for r in clean]
    row = _player_row(telemetry) if vehicle_idx == _int(telemetry.get("player_car_index")) else None
    if row and _int(row.get("vehicle_idx", row.get("index"))) == vehicle_idx:
        ms = _valid_lap_ms(row.get("last_lap_time_ms"))
        if ms is not None:
            return [{"lap_number": row.get("current_lap_num"), "lap_time_ms": ms}]
    for prog in telemetry.get("cars_progress") or []:
        if not isinstance(prog, dict):
            continue
        idx = _int(prog.get("index", prog.get("vehicle_idx")))
        if idx == vehicle_idx:
            ms = _valid_lap_ms(prog.get("last_lap_time_ms"))
            if ms is not None:
                return [{"lap_number": prog.get("current_lap_num"), "lap_time_ms": ms}]
    return []


def _last_lap_ms(telemetry: Mapping[str, Any], vehicle_idx: int) -> tuple[Optional[int], Optional[str]]:
    rows = _lap_rows_raw(telemetry, vehicle_idx)
    clean, note = _clean_lap_window(rows)
    if clean:
        return int(clean[-1]["lap_time_ms"]), note
    for row in telemetry.get("cars_progress") or []:
        if not isinstance(row, dict):
            continue
        idx = _int(row.get("index", row.get("vehicle_idx")))
        if idx == vehicle_idx:
            ms = _valid_lap_ms(row.get("last_lap_time_ms"))
            if ms is not None:
                return ms, note
    return None, note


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


def _resolve_rival_for_compare(
    query: str,
    field: Any,
    player_pos: Optional[int],
) -> tuple[Optional[dict[str, Any]], str, dict[str, Any], Optional[str]]:
    rival, kind, trace = resolve_driver(query, field)
    leader_note: Optional[str] = None
    if kind == "leader" and player_pos == 1:
        leader_note = "player_is_leader"
        rival = next((c for c in field.cars if _int(c.get("position")) == 2), None)
        kind = "p2_behind_player" if rival is not None else "missing"
        trace = {**trace, "resolved": "p2", "player_leading": True}
    return rival, kind, trace, leader_note


def compare_lap_times(session: Any, args: Mapping[str, Any]) -> ToolReport:
    telem = session.snapshot if isinstance(session.snapshot, dict) else {}
    brief = session.brief if isinstance(session.brief, dict) else {}
    query = str(args.get("query") or getattr(session, "question", "") or "")
    mode = str(args.get("mode") or "last")
    field = build_race_field(telem, brief)
    player_idx = _int(telem.get("player_car_index"))
    basis = {"mode": mode, "query": query, "player_index": player_idx}
    player_row = _player_row(telem) or {}
    player_pos = _int(player_row.get("position"))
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
    rival, kind, trace, leader_note = _resolve_rival_for_compare(query, field, player_pos)
    if kind == "leader" and player_pos == 1 and rival is None:
        return ToolReport(
            name="compare_lap_times",
            available=False,
            source="live_udp",
            session_uid=session.race_context().session_uid if hasattr(session, "race_context") else None,
            basis={**basis, "resolve": trace, "player_leading": True},
            result={"player_leading": True, "resolve_kind": kind},
            error="player_is_leader",
        )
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
    if rival_idx is not None and player_idx is not None and int(rival_idx) == int(player_idx):
        return ToolReport(
            name="compare_lap_times",
            available=False,
            source="missing",
            session_uid=session.race_context().session_uid if hasattr(session, "race_context") else None,
            basis={**basis, "resolve": trace},
            result={"resolve_kind": "self"},
            error="same_car",
        )
    rival_key = int(rival_idx) if rival_idx is not None else -1
    lap_notes: list[str] = []
    if mode == "best":
        player_ms = _best_lap_ms(telem, int(player_idx))
        rival_ms = _best_lap_ms(telem, rival_key) if rival_idx is not None else None
        if rival_ms is None:
            rival_ms = _valid_lap_ms(rival.get("best_lap_time_ms"))
    else:
        player_ms, p_note = _last_lap_ms(telem, int(player_idx))
        rival_ms, r_note = (_last_lap_ms(telem, rival_key) if rival_idx is not None else (None, None))
        for note in (p_note, r_note):
            if note and note not in lap_notes:
                lap_notes.append(note)
        if rival_ms is None:
            rival_ms = _valid_lap_ms(rival.get("last_lap_time_ms"))
        if player_ms is None:
            player_ms = _valid_lap_ms(player_row.get("last_lap_time_ms"))
    if player_ms is None or rival_ms is None:
        return ToolReport(
            name="compare_lap_times",
            available=False,
            source="missing",
            session_uid=session.race_context().session_uid if hasattr(session, "race_context") else None,
            basis={**basis, "resolve": trace},
            result={"resolve_kind": kind, "lap_notes": lap_notes},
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
        basis={**basis, "resolve": trace, "resolve_kind": kind, "leader_note": leader_note},
        result={
            "mode": mode,
            "player": player_part,
            "rival": rival_part,
            "delta_ms": delta_ms,
            "delta_s": delta_s,
            "delta_sign": sign,
            "lap_notes": lap_notes,
            "player_leading_compare_p2": leader_note == "player_is_leader",
            "delta_explanation": "Positive delta_s means the player lap was slower than the rival lap.",
            "spoken_phrases": [
                f"{player_ms / 1000.0:.1f}",
                f"{player_ms / 1000.0:.3f}",
                f"{rival_ms / 1000.0:.1f}",
                f"{rival_ms / 1000.0:.3f}",
                f"{abs(delta_s):.1f}",
                f"{abs(delta_s):.3f}",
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