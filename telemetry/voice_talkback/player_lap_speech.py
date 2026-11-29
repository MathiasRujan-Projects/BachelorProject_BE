"""Spoken answers for own-lap history (rules path)."""
from __future__ import annotations

import re
from typing import Any, Optional

from telemetry.engineer_v2.tools_player_laps import compare_lap_times, player_lap_history
from telemetry.engineer_v2.tools_registry import ToolSession
from telemetry.engineer_v2.tools_race import build_race_field, resolve_driver
from telemetry.voice_talkback.context import _int
from telemetry.voice_talkback.fast_path import clamp_spoken
from telemetry.engineer_v2.grounding_enrich import format_lap_clock_ms
from telemetry.voice_talkback.query import Answer, gap_words, speak_lap_time
from telemetry.voice_talkback.understand import Understanding, _BEHIND, _NUMBERS

_AHEAD = re.compile(r"\b(ahead|in front|car ahead|davanti|quello davanti|macchina davanti)\b", re.I)


def _telemetry(ctx: Any) -> dict:
    snap = getattr(ctx, "telemetry_snapshot", None)
    return dict(snap) if isinstance(snap, dict) else {}


def _brief(ctx: Any) -> dict:
    raw = getattr(ctx, "brief_snapshot", None) or getattr(ctx, "brief", None)
    return dict(raw) if isinstance(raw, dict) else {}


def _parse_rival_lap_count(question: str) -> int:
    folded = question.lower()
    m = re.search(
        r"\blast\s+(one|two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\s*(?:laps?|giri?)\b",
        folded,
    )
    if m:
        token = m.group(1)
        if token.isdigit():
            return max(1, min(8, int(token)))
        return max(1, min(8, _NUMBERS.get(token, 3)))
    m = re.search(r"\b(?:ultimi|negli ultimi)\s+(uno|un|una|due|tre|quattro|\d{1,2})\s*giri?\b", folded)
    if m:
        token = m.group(1)
        if token.isdigit():
            return max(1, min(8, int(token)))
        mapping = {"uno": 1, "un": 1, "una": 1, "due": 2, "tre": 3, "quattro": 4}
        return max(1, min(8, mapping.get(token, _NUMBERS.get(token, 3))))
    m = re.search(r"\bover the last\s+(\d{1,2}|\w+)\s*laps?\b", folded)
    if m:
        token = m.group(1)
        if str(token).isdigit():
            return max(1, min(8, int(token)))
        return max(1, min(8, _NUMBERS.get(str(token), 3)))
    if re.search(r"\blast lap\b", folded) and not re.search(r"\blast\s+\d", folded):
        return 1
    if re.search(r"\b(gain|gained|guadagn|delta chang)\b", folded) and re.search(
        r"\b(laps?|giri?)\b", folded
    ):
        return 3
    return 1


def _lap_history_rows(telem: dict, vehicle_idx: int) -> list[dict[str, Any]]:
    hist = telem.get("session_history_by_car") if isinstance(telem.get("session_history_by_car"), dict) else {}
    block = hist.get(vehicle_idx) or hist.get(str(vehicle_idx))
    rows: list[dict[str, Any]] = []
    if not isinstance(block, dict):
        return rows
    for lap in block.get("laps") or []:
        if not isinstance(lap, dict):
            continue
        ms = _int(lap.get("lap_time_ms"))
        if ms is None or ms < 40000 or ms > 180000:
            continue
        lap_no = _int(lap.get("lap_number"))
        rows.append({"lap_number": lap_no, "lap_time_ms": ms})
    return rows


def _pit_lap_numbers(telem: dict, vehicle_idx: int) -> set[int]:
    hist = telem.get("session_history_by_car") if isinstance(telem.get("session_history_by_car"), dict) else {}
    block = hist.get(vehicle_idx) or hist.get(str(vehicle_idx))
    pits: set[int] = set()
    if not isinstance(block, dict):
        return pits
    for stint in block.get("stints") or []:
        if not isinstance(stint, dict):
            continue
        end = _int(stint.get("end_lap"))
        if end is not None:
            pits.add(int(end))
    return pits


def _window_laps(
    telem: dict,
    vehicle_idx: int,
    count: int,
) -> tuple[list[dict[str, Any]], Optional[str]]:
    rows = _lap_history_rows(telem, vehicle_idx)
    if not rows:
        return [], None
    pits = _pit_lap_numbers(telem, vehicle_idx)
    usable = [r for r in rows if r.get("lap_number") not in pits]
    skipped_pit = len(usable) < len(rows[-count:]) and bool(pits & {r.get("lap_number") for r in rows[-count:]})
    window = usable[-count:]
    note = None
    if skipped_pit:
        note = "pit"
    if len(window) < count:
        note = (note + ",short") if note else "short"
    return window, note


def _multi_lap_rival_question(question: str, count: int) -> bool:
    folded = question.lower()
    if count > 1:
        return True
    if re.search(r"\b(gain|gained|guadagn|delta chang|between me and)\b", folded):
        return True
    if re.search(r"\b(?:on|over|against|su)\s+\w+", folded) and re.search(r"\b(verstappen|albon|hadjar)\b", folded):
        return True
    return False


def _lap_spoken_time(ms: int) -> str:
    if ms >= 60_000:
        return format_lap_clock_ms(ms)
    return f"{ms / 1000.0:.3f}".rstrip("0").rstrip(".")


def _valid_opp_ms(car: dict) -> Optional[int]:
    ms = car.get("last_lap_time_ms")
    try:
        val = int(ms)
    except (TypeError, ValueError):
        return None
    if val < 40_000 or val > 180_000:
        return None
    return val


def _single_lap_compare_text(player_ms: int, rival_ms: int, who: str) -> str:
    player_bit = _lap_spoken_time(player_ms)
    rival_bit = _lap_spoken_time(rival_ms)
    name = str(who or "that car").strip()
    if abs(player_ms - rival_ms) < 50:
        return f"You were {player_bit}, {name} {rival_bit}, matched on that lap."
    delta_s = abs(player_ms - rival_ms) / 1000.0
    slower_faster = "slower" if player_ms > rival_ms else "faster"
    return f"You were {player_bit}, {name} {rival_bit}, so {delta_s:.1f} seconds {slower_faster}."


def _lap_rival_hint(dialogue: Any) -> str:
    lr = getattr(dialogue, "last_lap_rival", None) if dialogue is not None else None
    if lr is None:
        return ""
    if lr.race_number is not None:
        return f"car number {lr.race_number}"
    if lr.name:
        return str(lr.name)
    return ""


def _resolve_rival(question: str, field: Any, dialogue: Any = None) -> tuple[Optional[dict], str]:
    folded = question.lower()
    from telemetry.engineer_v2.tools_race import resolve_driver_with_dialogue

    rival, kind, _ = resolve_driver_with_dialogue(question, field, dialogue)
    if rival is not None and kind not in ("missing", "ambiguous", "team_ambiguous"):
        return rival, kind
    hint = _lap_rival_hint(dialogue)
    if hint and not re.search(r"\b(car\s+(?:number\s*)?\d|number\s+\d|macchina\s+\d)\b", folded, re.I):
        rival, kind, _ = resolve_driver_with_dialogue(f"{question} {hint}", field, dialogue)
        if rival is not None and kind not in ("missing", "ambiguous", "team_ambiguous"):
            return rival, kind
    if _BEHIND.search(folded):
        behind, kind, _ = resolve_driver(question, field, to="behind")
        return behind, kind
    if _AHEAD.search(folded):
        ahead, kind, _ = resolve_driver(question, field, to="ahead")
        return ahead, kind
    return rival, kind


def _answer_multi_lap_rival_delta(ctx: Any, question: str, count: int) -> Answer:
    telem = _telemetry(ctx)
    brief = _brief(ctx)
    field = build_race_field(telem, brief)
    rival, kind = _resolve_rival(question, field)
    if rival is None or kind in ("missing", "ambiguous", "team_ambiguous"):
        if kind == "ambiguous":
            text = "More than one driver matches that name."
        else:
            text = "That driver is not in this session."
        return Answer(text, "RIVAL_LAP_DELTA", ["live_udp"], "unavailable")
    player_idx = _int(telem.get("player_car_index"))
    rival_idx = _int(rival.get("vehicle_idx"))
    if player_idx is None or rival_idx is None:
        return Answer("Not enough lap history yet.", "RIVAL_LAP_DELTA", ["missing"], "unavailable")
    player_laps, player_note = _window_laps(telem, player_idx, count)
    rival_laps, rival_note = _window_laps(telem, rival_idx, count)
    if not player_laps or not rival_laps:
        return Answer("Not enough completed laps to compare yet.", "RIVAL_LAP_DELTA", ["missing"], "unavailable")
    used = min(len(player_laps), len(rival_laps))
    player_laps = player_laps[-used:]
    rival_laps = rival_laps[-used:]
    paired: list[tuple[int, int, int]] = []
    for p_row, r_row in zip(player_laps, rival_laps):
        p_ln = _int(p_row.get("lap_number"))
        r_ln = _int(r_row.get("lap_number"))
        lap_no = p_ln if p_ln is not None else r_ln
        paired.append((int(lap_no or 0), int(p_row["lap_time_ms"]), int(r_row["lap_time_ms"])))
    player_sum = sum(p[1] for p in paired)
    rival_sum = sum(p[2] for p in paired)
    net_ms = player_sum - rival_sum
    who = str(rival.get("name") or "that car")
    n_word = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}.get(used, str(used))
    lap_label = "lap" if used == 1 else "laps"
    if net_ms < 0:
        net_phrase = f"gained {gap_words(abs(net_ms))}"
    elif net_ms > 0:
        net_phrase = f"lost {gap_words(net_ms)}"
    else:
        net_phrase = "matched"
    prefix = f"Over the last {n_word} {lap_label} you {net_phrase} on {who}"
    if used < count:
        prefix += f" (using {used} completed {lap_label})"
    if player_note == "pit" or rival_note == "pit":
        prefix += "; pit-stop laps excluded"
    splits: list[str] = []
    for lap_no, p_ms, r_ms in paired:
        lap_delta = p_ms - r_ms
        if abs(lap_delta) < 50:
            continue
        if lap_delta < 0:
            splits.append(f"gained {gap_words(abs(lap_delta))} on lap {lap_no}")
        else:
            splits.append(f"lost {gap_words(lap_delta)} on lap {lap_no}")
    if splits:
        text = f"{prefix}: " + ", ".join(splits) + "."
    else:
        text = f"{prefix}."
    return Answer(
        clamp_spoken(text),
        "RIVAL_LAP_DELTA",
        ["live_udp", "get_player_lap_history", "get_driver"],
        "informational",
        details={"paired_laps": paired, "net_ms": net_ms, "used_laps": used},
    )


def answer_rival_lap_delta(
    ctx: Any, question: str, understood: Understanding, *, dialogue: Any = None
) -> Answer:
    count = _parse_rival_lap_count(question)
    if _multi_lap_rival_question(question, count):
        return _answer_multi_lap_rival_delta(ctx, question, count)
    compare_q = question
    hint = _lap_rival_hint(dialogue)
    if hint and not re.search(
        r"\b(car\s+(?:number\s*)?\d|number\s+\d|macchina\s+\d)\b", question.lower(), re.I
    ):
        compare_q = f"{question} {hint}".strip()
    session = ToolSession(snapshot=_telemetry(ctx), brief=_brief(ctx), question=compare_q)
    compare = compare_lap_times(session, {"mode": "last", "query": compare_q})
    field = build_race_field(_telemetry(ctx), _brief(ctx))
    rival, kind = _resolve_rival(compare_q, field, dialogue)
    if compare.error == "player_is_leader" and not compare.available:
        return Answer(
            "You are leading.",
            "RIVAL_LAP_DELTA",
            ["live_udp"],
            "informational",
        )
    if compare.error == "rival_missing":
        telem = _telemetry(ctx)
        player_row = next(
            (c for c in (telem.get("cars_progress") or []) if _int(c.get("index")) == _int(telem.get("player_car_index"))),
            telem.get("player") if isinstance(telem.get("player"), dict) else None,
        )
        if _int((player_row or {}).get("position")) == 1:
            return Answer(
                "You are leading.",
                "RIVAL_LAP_DELTA",
                ["live_udp"],
                "informational",
            )
    if compare.available:
        res = compare.result or {}
        player_ms = (res.get("player") or {}).get("last_lap_time_ms")
        rival_ms = (res.get("rival") or {}).get("last_lap_time_ms")
        who = (res.get("rival") or {}).get("name") or "that car"
        if isinstance(player_ms, int) and isinstance(rival_ms, int):
            text = _single_lap_compare_text(player_ms, rival_ms, who)
            if res.get("player_leading_compare_p2"):
                text = f"You are leading. {text}"
            notes = res.get("lap_notes") or []
            if "pit_lap_excluded" in notes:
                text += " Pit lap excluded."
            return Answer(
                clamp_spoken(text),
                "RIVAL_LAP_DELTA",
                ["live_udp", "compare_lap_times", "get_driver"],
                "informational",
                details=res,
            )
    behind = rival
    if behind is None or kind in ("missing", "ambiguous", "team_ambiguous"):
        return Answer(
            "I don't have that rival's last lap yet.",
            "RIVAL_LAP_DELTA",
            ["missing"],
            "unavailable",
        )
    report = player_lap_history(session, {"mode": "last", "count": 1})
    player_ms = None
    if report.available:
        laps = (report.result or {}).get("laps") or []
        if laps:
            player_ms = laps[-1].get("lap_time_ms")
    opp_ms = _valid_opp_ms(behind)
    if not isinstance(player_ms, int) or not isinstance(opp_ms, int):
        return Answer(
            "Not enough data on the last laps yet.",
            "RIVAL_LAP_DELTA",
            ["missing"],
            "unavailable",
        )
    who = behind.get("name") or ("the car ahead" if _AHEAD.search(question.lower()) else "that car")
    text = _single_lap_compare_text(player_ms, opp_ms, who)
    return Answer(
        clamp_spoken(text),
        "RIVAL_LAP_DELTA",
        ["live_udp", "get_player_lap_history", "get_driver", "compare_lap_times"],
        "informational",
    )


def answer_player_lap_history(ctx: Any, question: str, understood: Understanding) -> Answer:
    telem = getattr(ctx, "telemetry_snapshot", None) or {}
    snap = getattr(ctx, "brief_snapshot", None)
    if isinstance(snap, dict) and snap:
        brief = dict(snap)
    else:
        raw = getattr(ctx, "brief", None)
        brief = dict(raw) if isinstance(raw, dict) else {}
    session = ToolSession(snapshot=dict(telem), brief=brief, question=question)
    mode = "last"
    count = 3
    folded = question.lower()
    if re.search(r"\bcompare\b", folded) and re.search(r"\b(two|2)\s+before\b", folded):
        mode = "compare_last_three"
        count = 3
    elif re.search(r"\b(previous|last)\b", folded) and "lap" in folded:
        mode = "last"
        count = 1
    elif re.search(r"\bbest\b", folded):
        mode = "best"
    report = player_lap_history(session, {"mode": mode, "count": count})
    if not report.available:
        return Answer("No lap times for you yet.", "PLAYER_LAP_HISTORY", ["missing"], "unavailable")
    res = report.result or {}
    laps = res.get("laps") or []
    if mode == "best" and laps:
        best = min(laps, key=lambda row: int(row.get("lap_time_ms") or 999999999))
        text = f"Your best lap is {speak_lap_time(int(best['lap_time_ms']))}."
        return Answer(
            clamp_spoken(text),
            "PLAYER_LAP_HISTORY",
            ["live_udp", "get_player_lap_history"],
            "informational",
            details=res,
        )
    if mode == "compare_last_three" and len(laps) >= 2:
        last = laps[-1]
        last_ms = int(last.get("lap_time_ms") or 0)
        compare_bits: list[str] = []
        labels = ((2, "lap before"), (3, "two laps ago"))
        for offset, label in labels:
            if len(laps) < offset:
                continue
            prev_ms = int(laps[-offset].get("lap_time_ms") or 0)
            delta = last_ms - prev_ms
            compare_bits.append(
                f"{abs(delta) / 1000:.1f}s {'faster' if delta < 0 else 'slower'} than {label}"
            )
        text = f"Last lap {speak_lap_time(last_ms)}, " + ", ".join(compare_bits)
        return Answer(
            clamp_spoken(text),
            "PLAYER_LAP_HISTORY",
            ["live_udp", "get_player_lap_history"],
            "informational",
            details=res,
        )
    if laps:
        last = laps[-1]
        text = f"Your last lap was {speak_lap_time(int(last['lap_time_ms']))}."
        return Answer(
            clamp_spoken(text),
            "PLAYER_LAP_HISTORY",
            ["live_udp", "get_player_lap_history"],
            "informational",
            details=res,
        )
    return Answer("No lap times for you yet.", "PLAYER_LAP_HISTORY", ["missing"], "unavailable")