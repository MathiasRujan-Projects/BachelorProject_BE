"""Read-only race-field tools (Block 3): standings, gaps, drivers, rejoin counterfactual.

All numbers come from live telemetry or the Phase 5 brief. OpenAI orchestrates
these tools only; answers must refer to the resolved target car, not the player
by mistake.
"""
from __future__ import annotations

import difflib
import math
import re
import time
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

from telemetry.feature_validator import COMPOUND_NAMES
from telemetry.opponent_field import GAP_OBSERVED, STALE_SECONDS, snapshot_from_telemetry
from telemetry.track_position import Car, cars_from_progress, estimate_rejoin
from telemetry.voice_talkback.context import build_context, _int, _names, _num, _player_row
from telemetry.voice_talkback.v2.contract import ToolReport

_RACE_TOOL_TRACE = "engineer_v2_race_tools_v1"
_VISUAL_COMPOUND = {
    16: "soft",
    17: "medium",
    18: "hard",
    7: "intermediate",
    8: "wet",
}
# F1 UDP team ids (2025/2026 participants packet; see telemetry/parser.py).
_UDP_TEAM_ID = {
    "mercedes": 0,
    "ferrari": 1,
    "red_bull": 2,
    "williams": 3,
    "aston_martin": 4,
    "alpine": 5,
    "rb": 6,
    "haas": 7,
    "mclaren": 8,
    "sauber": 9,
    "my_team": 255,
}
# Longer phrases first so ``rb`` does not match inside unrelated words.
_TEAM_ID_PATTERNS: list[tuple[re.Pattern[str], int]] = [
    (re.compile(r"\bred bull\b"), _UDP_TEAM_ID["red_bull"]),
    (re.compile(r"\baston martin\b"), _UDP_TEAM_ID["aston_martin"]),
    (re.compile(r"\bvisa cash app rb\b|\bracing bulls\b"), _UDP_TEAM_ID["rb"]),
    (re.compile(r"\bmy team\b"), _UDP_TEAM_ID["my_team"]),
    (re.compile(r"\bmercedes\b"), _UDP_TEAM_ID["mercedes"]),
    (re.compile(r"\bferrari\b"), _UDP_TEAM_ID["ferrari"]),
    (re.compile(r"\bwilliams\b"), _UDP_TEAM_ID["williams"]),
    (re.compile(r"\baston\b"), _UDP_TEAM_ID["aston_martin"]),
    (re.compile(r"\balpine\b"), _UDP_TEAM_ID["alpine"]),
    (re.compile(r"\bmclaren\b"), _UDP_TEAM_ID["mclaren"]),
    (re.compile(r"\bhaas\b"), _UDP_TEAM_ID["haas"]),
    (re.compile(r"\bsauber\b|\bkick sauber\b"), _UDP_TEAM_ID["sauber"]),
    (re.compile(r"\brb\b"), _UDP_TEAM_ID["rb"]),
]


def _team_id_from_query(q: str) -> Optional[int]:
    for pattern, team_id in _TEAM_ID_PATTERNS:
        if pattern.search(q):
            return team_id
    return None


def compound_label(code: Optional[int], *, visual: Optional[int] = None) -> Optional[str]:
    if code is None and visual is None:
        return None
    if visual is not None and int(visual) in _VISUAL_COMPOUND:
        return _VISUAL_COMPOUND[int(visual)]
    if code is not None:
        return COMPOUND_NAMES.get(int(code), f"C{int(code)}")
    return None


def _valid_lap_ms(value: Any) -> Optional[int]:
    number = _int(value)
    if number is None or number < 40000 or number > 180000:
        return None
    return number


def _freshness_s(telemetry: Mapping[str, Any], stamp_key: str = "cars_progress_session_time") -> Optional[float]:
    now = _num(telemetry.get("session_time"))
    stamp = _num(telemetry.get(stamp_key))
    if now is None or stamp is None:
        return None
    age = now - stamp
    if age < 0:
        return None
    return round(age, 3)


def _progress_fresh(telemetry: Mapping[str, Any]) -> bool:
    age = _freshness_s(telemetry)
    return age is not None and age <= STALE_SECONDS


@dataclass
class RaceField:
    snapshot: dict[str, Any]
    player_index: Optional[int]
    player_row: dict[str, Any]
    participants: dict[int, dict[str, Any]]
    cars: list[dict[str, Any]]
    progress_fresh: bool
    freshness_s: Optional[float]
    live_lap: Optional[int]
    leader_ms: Optional[int]


def _participant_map(telemetry: Mapping[str, Any]) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {}
    for row in telemetry.get("participants") or []:
        if not isinstance(row, Mapping):
            continue
        idx = _int(row.get("vehicle_idx", row.get("index")))
        if idx is None:
            continue
        out[idx] = dict(row)
    return out


def _progress_name_map(telemetry: Mapping[str, Any]) -> dict[int, str]:
    out: dict[int, str] = {}
    for row in telemetry.get("cars_progress") or []:
        if not isinstance(row, Mapping):
            continue
        idx = _int(row.get("index", row.get("vehicle_idx")))
        nm = " ".join(str(row.get("name") or "").split())
        if idx is not None and nm:
            out[idx] = nm
    return out


def _enrich_with_names(
    cars: list[dict[str, Any]],
    names: dict[int, str],
    parts: dict[int, dict[str, Any]],
    *,
    progress_names: Optional[dict[int, str]] = None,
) -> list[dict[str, Any]]:
    progress_names = progress_names or {}
    out: list[dict[str, Any]] = []
    for car in cars:
        row = dict(car)
        idx = _int(row.get("vehicle_idx", row.get("index")))
        if idx is not None:
            row["vehicle_idx"] = idx
            row["name"] = (
                names.get(idx)
                or parts.get(idx, {}).get("name")
                or progress_names.get(idx)
                or row.get("name")
            )
            part = parts.get(idx) or {}
            row["race_number"] = _int(part.get("race_number"))
            row["team_id"] = _int(part.get("team_id"))
            row["driver_id"] = _int(part.get("driver_id"))
        row["last_lap_time_ms"] = _valid_lap_ms(row.get("last_lap_time_ms"))
        out.append(row)
    return out


def build_race_field(snapshot: Mapping[str, Any], brief: Optional[Mapping[str, Any]] = None) -> RaceField:
    tel = dict(snapshot or {})
    snap = snapshot_from_telemetry(tel)
    names = _names(tel)
    parts = _participant_map(tel)
    progress_names = _progress_name_map(tel)
    player = _int(tel.get("player_car_index"))
    player_row = _player_row(tel)
    cars = _enrich_with_names(
        [c for c in snap.get("cars") or [] if isinstance(c, dict)],
        names,
        parts,
        progress_names=progress_names,
    )
    if player is not None:
        p_leader = _int(player_row.get("delta_to_leader_ms"))
        player_car = {
            "vehicle_idx": player,
            "name": names.get(player) or "Player",
            "player": True,
            "position": _int(player_row.get("position")),
            "gap_source": str(player_row.get("delta_source") or "missing"),
            "gap_usable": str(player_row.get("delta_source") or player_row.get("position_source")) == GAP_OBSERVED
            and _progress_fresh(tel),
            "delta_to_leader_ms": p_leader,
            "delta_to_car_in_front_ms": _int(player_row.get("delta_to_car_in_front_ms")),
            "last_lap_time_ms": _valid_lap_ms(player_row.get("last_lap_time_ms")),
            "current_lap_num": _int(player_row.get("current_lap_num")),
            "compound_actual": None,
            "tyre_age_laps": None,
            "num_pit_stops": _int(player_row.get("num_pit_stops")),
            "in_pit": _int(player_row.get("pit_status")) in (1, 2),
            "pit_status": _int(player_row.get("pit_status")),
            "result_status": _int(player_row.get("result_status")),
            "active": True,
        }
        tyres = tel.get("tyre_data") if isinstance(tel.get("tyre_data"), dict) else {}
        player_car["compound_actual"] = _int(tyres.get("tyre_compound_actual") or tyres.get("compound_actual"))
        player_car["tyre_age_laps"] = _int(tyres.get("tyre_age_laps"))
        for idx, row in enumerate(cars):
            if _int(row.get("vehicle_idx")) == player:
                cars[idx] = {**row, **{k: v for k, v in player_car.items() if v is not None}}
                break
        else:
            cars.append(player_car)
    cars.sort(key=lambda c: (_int(c.get("position")) or 999, _int(c.get("vehicle_idx")) or 999))
    ctx = build_context(tel, brief or {})
    leader_ms = _int(player_row.get("delta_to_leader_ms"))
    if leader_ms is None and ctx.position == 1:
        leader_ms = 0
    return RaceField(
        snapshot=snap,
        player_index=player,
        player_row=player_row,
        participants=parts,
        cars=cars,
        progress_fresh=_progress_fresh(tel),
        freshness_s=_freshness_s(tel),
        live_lap=ctx.live_lap,
        leader_ms=leader_ms,
    )


def _fold(text: str) -> str:
    import unicodedata

    lowered = str(text or "").lower()
    decomposed = unicodedata.normalize("NFD", lowered)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    raw = re.sub(r"[^a-z0-9 #]+", " ", stripped)
    folded = " ".join(raw.split())
    for src, dst in (
        ("elbon", "albon"),
        ("hajar", "hadjar"),
        ("elbow", "albon"),
        ("antoneli", "antonelli"),
        ("antonelly", "antonelli"),
        ("bortoletto", "bortoleto"),
        ("berman", "bearman"),
        ("sunoda", "tsunoda"),
        ("hulkenburg", "hulkenberg"),
        ("dohan", "doohan"),
    ):
        folded = re.sub(rf"\b{re.escape(src)}\b", dst, folded)
    return folded


def _name_tokens(name: str) -> list[str]:
    return [part for part in _fold(name).split() if len(part) > 2]


def _edit_distance_at_most_one(a: str, b: str) -> bool:
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la > lb:
        a, b = b, a
        la, lb = lb, la
    i = j = edits = 0
    while i < la and j < lb:
        if a[i] == b[j]:
            i += 1
            j += 1
            continue
        edits += 1
        if edits > 1:
            return False
        if la == lb:
            i += 1
            j += 1
        else:
            j += 1
    return edits + (lb - j) + (la - i) <= 1


def _name_token_in_query(name_token: str, query_tokens: list[str]) -> bool:
    for qt in query_tokens:
        ratio = difflib.SequenceMatcher(a=name_token, b=qt).ratio()
        if ratio >= 0.85:
            return True
        if len(name_token) >= 5 and len(qt) >= 5 and _edit_distance_at_most_one(name_token, qt):
            return True
    return False


_NON_DRIVER_QUERY_WORDS = frozenset(
    {
        "mine",
        "me",
        "my",
        "he",
        "him",
        "his",
        "she",
        "her",
        "they",
        "them",
        "driver",
        "drivers",
        "car",
        "cars",
        "behind",
        "ahead",
        "leader",
        "last",
        "lap",
        "laps",
        "previous",
        "the",
        "was",
        "what",
        "and",
        "than",
        "faster",
        "slower",
    }
)


def _fuzzy_score(query_folded: str, candidate: str) -> float:
    cand = _fold(candidate)
    if not cand:
        return 0.0
    if cand in _NON_DRIVER_QUERY_WORDS:
        return 0.0
    if re.search(rf"\b{re.escape(cand)}\b", query_folded):
        return 1.0
    query_tokens = query_folded.split()
    tokens = _name_tokens(candidate)
    if tokens and all(_name_token_in_query(t, query_tokens) for t in tokens):
        return 0.85
    return difflib.SequenceMatcher(a=query_folded, b=cand).ratio()


ACTIVE_RESULT_STATUS = 2


def _is_active(car: Mapping[str, Any]) -> bool:
    status = _int(car.get("result_status"))
    return status in (None, ACTIVE_RESULT_STATUS)


def resolve_driver_with_dialogue(
    query: str,
    field: RaceField,
    dialogue: Any = None,
    *,
    to: Optional[str] = None,
) -> tuple[Optional[dict[str, Any]], str, dict[str, Any]]:
    prior = getattr(dialogue, "last_referent", None) if dialogue is not None else None
    return resolve_driver(query, field, to=to, prior_referent=prior)


def resolve_driver(
    query: str,
    field: RaceField,
    *,
    to: Optional[str] = None,
    prior_referent: Optional[str] = None,
) -> tuple[Optional[dict[str, Any]], str, dict[str, Any]]:
    """Return (car, match_kind, trace). match_kind: player|leader|ahead|behind|position|number|name|ambiguous|missing."""
    trace: dict[str, Any] = {"query": query, "to": to}
    q = _fold(query)
    to_fold = _fold(to or "")
    player = next((c for c in field.cars if c.get("player")), None)
    player_pos = _int(player.get("position")) if player else None

    if to_fold in ("leader", "p1", "first") or re.search(
        r"\b(leader|race leader|in testa|il leader)\b", q
    ) or (
        re.search(r"\b(leader|race leader)\b", q) and re.search(r"\b(last lap|lap time|pace)\b", q)
    ):
        lead = next((c for c in field.cars if _int(c.get("position")) == 1), None)
        return lead, "leader", {**trace, "resolved": "leader"}

    if to_fold in ("ahead", "in_front", "davanti") or re.search(r"\b(car ahead|quello davanti|macchina davanti)\b", q):
        if player_pos is None:
            return None, "missing", trace
        target = player_pos - 1
        car = next((c for c in field.cars if _int(c.get("position")) == target), None)
        return car, "ahead", {**trace, "resolved": "ahead", "position": target}

    if to_fold in ("behind", "dietro") or re.search(r"\b(car behind|quello dietro|macchina dietro)\b", q):
        if player_pos is None:
            return None, "missing", trace
        target = player_pos + 1
        car = next((c for c in field.cars if _int(c.get("position")) == target), None)
        return car, "behind", {**trace, "resolved": "behind", "position": target}

    if re.search(r"\bbehind me\b", q) or re.search(r"\b(drivers?|cars?)\s+behind(\s+me)?\b", q):
        if player_pos is None:
            return None, "missing", trace
        target = player_pos + 1
        car = next((c for c in field.cars if _int(c.get("position")) == target), None)
        return car, "behind", {**trace, "resolved": "behind", "position": target}

    if (
        re.search(r"\b(him|her|lui|lei|he)\b", q)
        and to is None
        and player_pos is not None
        and not re.search(
            r"\b(verstappen|hamilton|leclerc|norris|sainz|russell|piastri|alonso|stroll|albon|gasly|bottas|ocon|hadjar|tsunoda)\b",
            q,
        )
    ):
        from telemetry.engineer_v2.contract import REFERENT_CAR_AHEAD, REFERENT_CAR_BEHIND

        if re.search(r"\b(behind|dietro|car behind)\b", q):
            target = player_pos + 1
            kind = "pronoun_behind"
        elif prior_referent == REFERENT_CAR_BEHIND:
            target = player_pos + 1
            kind = "pronoun_behind"
        elif prior_referent == REFERENT_CAR_AHEAD or prior_referent is None:
            target = player_pos - 1
            kind = "pronoun_ahead"
        else:
            target = player_pos - 1
            kind = "pronoun_ahead"
        car = next((c for c in field.cars if _int(c.get("position")) == target), None)
        if car is not None:
            return car, kind, {**trace, "resolved": kind, "position": target}

    pos_match = (
        re.search(r"\b(?:p|position)\s*(\d{1,2})\b", q)
        or re.search(r"\bon\s+p\s*(\d{1,2})\b", q)
        or re.search(r"\bdriver\s+on\s+p\s*(\d{1,2})\b", q)
    )
    if pos_match:
        pos = int(pos_match.group(1))
        matches = [c for c in field.cars if _int(c.get("position")) == pos]
        if len(matches) == 1:
            return matches[0], "position", {**trace, "resolved": "position", "position": pos}
        if len(matches) > 1:
            return None, "ambiguous", trace

    num_match = re.search(r"\b(?:car\s+)?(?:number|#)\s*(\d{1,2})\b", q) or re.search(r"\bcar\s+(\d{1,2})\b", q)
    if num_match:
        num = int(num_match.group(1))
        matches = [c for c in field.cars if _int(c.get("race_number")) == num]
        if len(matches) == 1:
            return matches[0], "number", {**trace, "resolved": "race_number", "race_number": num}
        if len(matches) > 1:
            return None, "ambiguous", trace

    if re.search(r"\b(where|dove)\b", q) and player is not None and re.search(r"\b(my|our|me|io)\b", q):
        return player, "player", {**trace, "resolved": "player"}

    team_id = _team_id_from_query(q)
    if team_id is not None:
        team_cars = [
            c
            for c in field.cars
            if _int(c.get("team_id")) == team_id and _is_active(c) and not c.get("player")
        ]
        if len(team_cars) == 1:
            return team_cars[0], "team", {**trace, "team_id": team_id}
        if len(team_cars) > 1:
            return None, "team_ambiguous", {**trace, "team_id": team_id, "drivers": [c.get("name") for c in team_cars]}

    scored: list[tuple[float, dict[str, Any]]] = []
    for car in field.cars:
        if car.get("player"):
            continue
        if not _is_active(car) and _int(car.get("position")) is None:
            continue
        name = str(car.get("name") or "")
        if not name:
            continue
        score = max(_fuzzy_score(q, name), _fuzzy_score(q, " ".join(_name_tokens(name))))
        for token in _name_tokens(name):
            score = max(score, _fuzzy_score(q, token))
        if score >= 0.62:
            scored.append((score, car))
    scored.sort(
        key=lambda item: (
            -item[0],
            0 if _is_active(item[1]) else 1,
            _int(item[1].get("position")) or 99,
        )
    )
    if not scored:
        return None, "missing", trace
    top_score = scored[0][0]
    if len(scored) > 1 and top_score - scored[1][0] < 0.08:
        close = [(s, c) for s, c in scored if s >= top_score - 0.08]
        actives = [c for _, c in close if _is_active(c) and _int(c.get("position")) is not None]
        if len(actives) == 1:
            best = actives[0]
            return best, "name", {**trace, "resolved": "name", "score": round(top_score, 3), "active_tiebreak": True}
        return None, "ambiguous", {**trace, "candidates": [c.get("name") for _, c in close[:3]]}
    return scored[0][1], "name", {**trace, "resolved": "name", "score": round(scored[0][0], 3)}


def _usable_gap_ms(car: Optional[Mapping[str, Any]]) -> Optional[int]:
    if not car:
        return None
    ms = _int(car.get("delta_to_leader_ms"))
    if ms is None:
        return None
    if car.get("gap_usable"):
        return ms
    if str(car.get("delta_source") or car.get("gap_source") or "") in (
        GAP_OBSERVED,
        "observed_udp",
        "observed",
    ):
        return ms
    return None


def _interval_ms(player: Mapping[str, Any], other: Mapping[str, Any]) -> Optional[int]:
    """Signed interval (other minus player on leader clock); prefer gap_to_target_ms for speech."""
    p_gap = _usable_gap_ms(player)
    o_gap = _usable_gap_ms(other)
    if p_gap is None or o_gap is None:
        return None
    return int(o_gap) - int(p_gap)


def gap_to_target_ms(player: Mapping[str, Any], target: Mapping[str, Any]) -> Optional[int]:
    """Positive milliseconds to the target car (ahead or behind on track)."""
    p_pos = _int(player.get("position"))
    t_pos = _int(target.get("position"))
    p_l = _usable_gap_ms(player)
    t_l = _usable_gap_ms(target)
    if p_l is None or t_l is None or p_pos is None or t_pos is None:
        return None
    if t_pos < p_pos:
        return int(p_l) - int(t_l)
    if t_pos > p_pos:
        return int(t_l) - int(p_l)
    return 0


def _resolve_live_lap(telemetry: Mapping[str, Any], brief: Mapping[str, Any], field: RaceField) -> Optional[int]:
    from telemetry.formation_hold import effective_live_race_lap, in_formation_hold

    tel = dict(telemetry) if isinstance(telemetry, dict) else {}
    if in_formation_hold(tel):
        return None
    mapped = effective_live_race_lap(tel)
    if mapped is not None:
        return mapped
    if field.live_lap is not None:
        return int(field.live_lap)
    live = _int(brief.get("live_lap"))
    if live is not None:
        return live
    completed = _int(brief.get("lap"))
    if completed is not None:
        return completed + 1
    race = telemetry.get("race_state") if isinstance(telemetry.get("race_state"), dict) else {}
    return _int(race.get("lap_number"))


def _recent_lap_times_ms(telemetry: Mapping[str, Any], vehicle_idx: int, *, fallback: Optional[int]) -> Optional[int]:
    hist = telemetry.get("session_history_by_car") if isinstance(telemetry.get("session_history_by_car"), dict) else {}
    block = hist.get(vehicle_idx) or hist.get(str(vehicle_idx))
    laps_ms: list[int] = []
    if isinstance(block, dict):
        for row in block.get("laps") or []:
            if isinstance(row, dict):
                if row.get("pit") or row.get("is_inlap") or row.get("is_outlap"):
                    continue
                val = _valid_lap_ms(row.get("lap_time_ms"))
                if val is not None and val < 115_000:
                    laps_ms.append(val)
    if laps_ms:
        recent = laps_ms[-3:]
        return int(sum(recent) / len(recent))
    return fallback


def _gap_closed_ms(history: Sequence[dict[str, Any]], key: str) -> Optional[float]:
    pts = []
    for row in history:
        if not isinstance(row, dict):
            continue
        val = _num(row.get(key))
        if val is not None:
            pts.append(float(val))
    if len(pts) < 2:
        return None
    return pts[0] - pts[-1]


def _gap_history(brief: Mapping[str, Any]) -> list[dict[str, Any]]:
    hist = brief.get("gap_history") if isinstance(brief.get("gap_history"), list) else []
    return [h for h in hist if isinstance(h, dict)]


def pit_loss_s(brief: Mapping[str, Any]) -> tuple[float, str, str]:
    strategy = brief.get("strategy") if isinstance(brief.get("strategy"), dict) else {}
    pit = strategy.get("pit_loss") if isinstance(strategy.get("pit_loss"), dict) else {}
    ms = _num(pit.get("pit_loss_ms"))
    if ms is not None and ms > 0:
        source = str(pit.get("source") or "phase5")
        rel = str(pit.get("reliability") or "").strip()
        if not rel:
            rel = "estimate" if source == "fixed_default" else "published"
        return ms / 1000.0, source, rel
    basis = strategy.get("cost_basis") if isinstance(strategy.get("cost_basis"), dict) else {}
    ms = _num(basis.get("pit_loss_ms"))
    if ms is not None and ms > 0:
        return ms / 1000.0, str(basis.get("pit_loss_source") or "cost_basis"), "published"
    return 18.0, "fixed_default", "estimate"


def _safety_period(snapshot: Mapping[str, Any], brief: Mapping[str, Any]) -> str:
    track = brief.get("track") if isinstance(brief.get("track"), dict) else {}
    phase = str(track.get("phase") or "")
    if phase in ("sc", "vsc"):
        return phase
    session = snapshot.get("session") if isinstance(snapshot.get("session"), dict) else {}
    code = _int(session.get("safety_car_status"))
    return {1: "sc", 2: "vsc"}.get(code, "green")


def evaluate_rejoin_projection(
    telemetry: Mapping[str, Any],
    brief: Mapping[str, Any],
    *,
    pit_lap: Optional[int] = None,
) -> dict[str, Any]:
    """Traffic-based rejoin; ignores game pit_rejoin_position."""
    field = build_race_field(telemetry, brief)
    player_idx = field.player_index
    if player_idx is None:
        return {"status": "missing", "reason": "player index", "trace_module": _RACE_TOOL_TRACE}
    rows = telemetry.get("cars_progress") if isinstance(telemetry.get("cars_progress"), list) else []
    cars = cars_from_progress(rows)
    loss_s, loss_source, loss_rel = pit_loss_s(brief)
    estimate_only = loss_rel in ("fallback", "estimate") or loss_source == "fixed_default"
    period = _safety_period(telemetry, brief)
    est = estimate_rejoin(cars, int(player_idx), float(loss_s), period=period)
    game = None
    session = telemetry.get("session") if isinstance(telemetry.get("session"), dict) else {}
    game_pos = _int(session.get("pit_rejoin_position"))
    if game_pos:
        game = game_pos
    if est is None:
        return {
            "status": "missing",
            "reason": "rejoin inputs",
            "pit_loss_s": loss_s,
            "pit_loss_source": loss_source,
            "pit_loss_reliability": loss_rel,
            "pit_loss_is_estimate": estimate_only,
            "game_pit_rejoin_position": game,
            "trace_module": _RACE_TOOL_TRACE,
        }
    rejoin_pos = int(est["rejoin_expected"])
    neighbors = []
    sorted_cars = sorted(field.cars, key=lambda c: _int(c.get("position")) or 999)
    for car in sorted_cars:
        pos = _int(car.get("position"))
        if pos is None:
            continue
        if abs(pos - rejoin_pos) <= 2:
            neighbors.append(
                {
                    "name": car.get("name"),
                    "position": pos,
                    "gap_to_leader_ms": _usable_gap_ms(car),
                    "interval_to_player_ms": _interval_ms(
                        next(c for c in field.cars if c.get("player")),
                        car,
                    )
                    if car.get("player") is not True
                    else 0,
                    "race_number": car.get("race_number"),
                }
            )
    return {
        "status": "ok",
        "pit_lap": pit_lap or field.live_lap,
        "position_now": est.get("position_now"),
        "rejoin_expected": rejoin_pos,
        "rejoin_worst": est.get("rejoin_worst"),
        "rejoin_closed": est.get("rejoin_closed"),
        "lost_expected": est.get("lost_expected"),
        "pit_loss_s": loss_s,
        "pit_loss_source": loss_source,
        "pit_loss_reliability": loss_rel,
        "pit_loss_is_estimate": estimate_only,
        "game_pit_rejoin_position": game,
        "traffic_neighbors": neighbors,
        "assumption": est.get("assumption"),
        "data_freshness_s": field.freshness_s,
        "trace_module": _RACE_TOOL_TRACE,
    }


def evaluate_overtake_strategy(telemetry: Mapping[str, Any], brief: Mapping[str, Any]) -> dict[str, Any]:
    """Simple documented heuristic: tyres ahead + pit window vs pass now."""
    field = build_race_field(telemetry, brief)
    player = next((c for c in field.cars if c.get("player")), None)
    if player is None:
        return {"status": "missing", "trace_module": _RACE_TOOL_TRACE}
    pos = _int(player.get("position"))
    if pos is None:
        return {"status": "missing", "trace_module": _RACE_TOOL_TRACE}
    ahead_cars = [c for c in field.cars if _int(c.get("position")) is not None and _int(c.get("position")) < pos]
    ahead_cars.sort(key=lambda c: _int(c.get("position")) or 0, reverse=True)
    cluster = ahead_cars[:3]
    rows = []
    for car in cluster:
        age = _int(car.get("tyre_age_laps"))
        compound = car.get("compound_actual")
        visual = car.get("compound_visual")
        last = _valid_lap_ms(car.get("last_lap_time_ms"))
        idx = _int(car.get("vehicle_idx"))
        recent = _recent_lap_times_ms(telemetry, idx or -1, fallback=last)
        player_last = _valid_lap_ms(player.get("last_lap_time_ms"))
        pace_delta = None if recent is None or player_last is None else int(recent) - int(player_last)
        stop_heuristic = None
        if isinstance(age, int):
            stop_heuristic = age + max(0, 22 - age)
        rows.append(
            {
                "name": car.get("name"),
                "position": car.get("position"),
                "tyre_age_laps": age,
                "compound": compound_label(compound, visual=_int(visual) if visual is not None else None),
                "recent_lap_time_ms": recent,
                "pace_delta_vs_player_ms": pace_delta,
                "projected_stop_lap_heuristic": stop_heuristic,
            }
        )
    old_ahead = [c for c in cluster if isinstance(_int(c.get("tyre_age_laps")), int) and _int(c.get("tyre_age_laps")) >= 18]
    slower_cluster = [r for r in rows if isinstance(r.get("pace_delta_vs_player_ms"), int) and r["pace_delta_vs_player_ms"] > 500]
    recommendation = "wait_for_their_stops"
    reasons = []
    if not cluster:
        recommendation = "no_cars_ahead"
    elif old_ahead or slower_cluster:
        recommendation = "wait_for_their_stops"
        if old_ahead:
            reasons.append(f"{len(old_ahead)} car(s) ahead on tyre age 18+ laps (heuristic stop soon)")
        if slower_cluster:
            reasons.append(f"{len(slower_cluster)} ahead slower on recent pace")
    else:
        recommendation = "consider_passing"
        reasons.append("no aged tyres directly ahead and pace cluster is not slower")
    return {
        "status": "ok",
        "recommendation": recommendation,
        "reasons": reasons,
        "cars_ahead": rows,
        "heuristic": "tyre age >=18 + recent pace vs player; per-car stop lap heuristic age+remaining-life",
        "decision_fresh": bool(brief.get("action")),
        "data_freshness_s": field.freshness_s,
        "trace_module": _RACE_TOOL_TRACE,
    }


def compute_target_lap_time(
    telemetry: Mapping[str, Any],
    brief: Mapping[str, Any],
    *,
    target: Optional[dict[str, Any]] = None,
    laps_remaining: Optional[int] = None,
) -> dict[str, Any]:
    field = build_race_field(telemetry, brief)
    player = next((c for c in field.cars if c.get("player")), None)
    if player is None or target is None:
        return {"status": "missing", "trace_module": _RACE_TOOL_TRACE}
    gap_ms = gap_to_target_ms(player, target)
    if gap_ms is None:
        return {"status": "missing", "reason": "gap", "trace_module": _RACE_TOOL_TRACE}
    total = _int(brief.get("total_laps")) or _int((brief.get("strategy") or {}).get("total_laps"))
    live = _resolve_live_lap(telemetry, brief, field)
    if laps_remaining is None and total is not None and live is not None:
        laps_remaining = max(1, int(total) - int(live) + 1)
    if laps_remaining is None or laps_remaining <= 0:
        return {"status": "missing", "reason": "laps_remaining", "trace_module": _RACE_TOOL_TRACE}
    idx = _int(target.get("vehicle_idx"))
    opp_pace = _recent_lap_times_ms(telemetry, idx or -1, fallback=_valid_lap_ms(target.get("last_lap_time_ms")))
    if opp_pace is None:
        return {"status": "missing", "reason": "opponent_pace", "trace_module": _RACE_TOOL_TRACE}
    player_pace = _recent_lap_times_ms(
        telemetry,
        _int(player.get("vehicle_idx")) or -1,
        fallback=_valid_lap_ms(player.get("last_lap_time_ms")),
    )
    t_pos = _int(target.get("position"))
    p_pos = _int(player.get("position"))
    mode = "catch" if t_pos is not None and p_pos is not None and t_pos < p_pos else "hold"
    if mode == "catch" and gap_ms > 0:
        required_ms = int(opp_pace - (gap_ms / laps_remaining))
    elif mode == "hold" and gap_ms > 0:
        required_ms = int(opp_pace + (gap_ms / laps_remaining))
    else:
        required_ms = int(opp_pace)
    pace_delta = None
    if player_pace is not None:
        pace_delta = int(opp_pace) - int(player_pace)
    laps_to_catch = None
    if gap_ms > 0 and pace_delta is not None and pace_delta < 0:
        laps_to_catch = int(math.ceil(gap_ms / max(1, abs(pace_delta))))
    feasible = True
    if player_pace is not None and mode == "catch" and required_ms + 1 < player_pace:
        feasible = False
    uncertainty_ms = int(abs(gap_ms) * 0.05 + 150)
    return {
        "status": "ok",
        "target_name": target.get("name"),
        "target_race_number": target.get("race_number"),
        "target_position": target.get("position"),
        "gap_ms": gap_ms,
        "mode": mode,
        "laps_remaining": laps_remaining,
        "laps_to_catch_at_current_delta": laps_to_catch,
        "opponent_recent_lap_ms": opp_pace,
        "player_recent_lap_ms": player_pace,
        "required_lap_time_ms": required_ms,
        "feasible_with_current_pace": feasible,
        "uncertainty_ms": uncertainty_ms,
        "units": {"gap": "ms", "lap_time": "ms"},
        "data_freshness_s": field.freshness_s,
        "trace_module": _RACE_TOOL_TRACE,
    }


def _orch_basis(session: Any, field: RaceField) -> dict[str, Any]:
    ctx = session.race_context()
    return {
        "session_uid": getattr(ctx, "session_uid", None),
        "live_lap": getattr(ctx, "live_lap", None),
        "completed_lap": getattr(ctx, "completed_lap", None),
        "decision_fresh": getattr(ctx, "decision_fresh", None),
        "data_freshness_s": field.freshness_s,
        "progress_fresh": field.progress_fresh,
        "trace_module": _RACE_TOOL_TRACE,
    }


def _report(session: Any, name: str, field: RaceField, *, result: dict[str, Any], available: bool, error: Optional[str]) -> ToolReport:
    return ToolReport(
        name=name,
        available=available,
        source="live_udp" if field.progress_fresh else "stale",
        session_uid=session.race_context().session_uid,
        basis=_orch_basis(session, field),
        result=result,
        error=error,
    )


def tool_get_standings(session: Any) -> ToolReport:
    field = build_race_field(session.snapshot, session.brief)
    rows = []
    leader_gap = _int(next((c for c in field.cars if _int(c.get("position")) == 1), {}).get("delta_to_leader_ms"))
    for car in field.cars:
        pos = _int(car.get("position"))
        leader_ms = _usable_gap_ms(car)
        ahead_ms = _int(car.get("delta_to_car_in_front_ms"))
        rows.append(
            {
                "vehicle_idx": car.get("vehicle_idx"),
                "name": car.get("name"),
                "race_number": car.get("race_number"),
                "position": pos,
                "gap_to_leader_ms": leader_ms,
                "interval_ms": ahead_ms,
                "last_lap_time_ms": car.get("last_lap_time_ms"),
                "compound": compound_label(car.get("compound_actual")) if car.get("compound_actual") is not None else None,
                "tyre_age_laps": car.get("tyre_age_laps"),
                "num_pit_stops": car.get("num_pit_stops"),
                "in_pit": car.get("in_pit"),
                "player": bool(car.get("player")),
                "gap_source": car.get("gap_source"),
            }
        )
    return _report(
        session,
        "get_standings",
        field,
        available=bool(rows) and field.progress_fresh,
        error=None if rows and field.progress_fresh else "standings unavailable",
        result={
            "cars": rows,
            "leader_reference_ms": leader_gap,
            "units": {"gap": "ms", "lap_time": "ms", "age": "laps"},
            "data_freshness_s": field.freshness_s,
        },
    )


def tool_get_driver(session: Any, args: Mapping[str, Any]) -> ToolReport:
    query = str(args.get("query") or session.question or "")
    field = build_race_field(session.snapshot, session.brief)
    car, kind, trace = resolve_driver(query, field)
    if car is None:
        return _report(session, "get_driver", field, available=False, error=kind, result={"match": kind, **trace})
    damage_visible = None
    idx = _int(car.get("vehicle_idx"))
    dmg_rows = session.snapshot.get("cars_damage") if isinstance(session.snapshot.get("cars_damage"), list) else []
    for row in dmg_rows:
        if isinstance(row, dict) and _int(row.get("index")) == idx:
            damage_visible = {k: row.get(k) for k in row if k.startswith(("front_wing", "rear_wing", "floor", "sidepod"))}
            break
    return _report(
        session,
        "get_driver",
        field,
        available=True,
        error=None,
        result={
            "match_kind": kind,
            "driver": {
                "name": car.get("name"),
                "race_number": car.get("race_number"),
                "position": car.get("position"),
                "team_id": car.get("team_id"),
                "last_lap_time_ms": car.get("last_lap_time_ms"),
                "compound": compound_label(car.get("compound_actual")) if car.get("compound_actual") is not None else None,
                "tyre_age_laps": car.get("tyre_age_laps"),
                "num_pit_stops": car.get("num_pit_stops"),
                "in_pit": car.get("in_pit"),
                "gap_to_leader_ms": _usable_gap_ms(car),
                "damage": damage_visible,
            },
            "trace": trace,
            "units": {"gap": "ms", "lap_time": "ms"},
        },
    )


def tool_get_gap(session: Any, args: Mapping[str, Any]) -> ToolReport:
    to = str(args.get("to") or "")
    if not to:
        from telemetry.engineer_v2.race_prefetch import infer_get_gap_args

        hinted = infer_get_gap_args(session.question or "")
        to = str((hinted or {}).get("to") or "ahead")
    query = str(args.get("query") or session.question or "")
    field = build_race_field(session.snapshot, session.brief)
    player = next((c for c in field.cars if c.get("player")), None)
    if player is None:
        return _report(session, "get_gap", field, available=False, error="no player", result={})

    if to == "leader":
        ms = _usable_gap_ms(player)
        if player.get("position") == 1:
            ms = 0
        return _report(
            session,
            "get_gap",
            field,
            available=ms is not None,
            error=None if ms is not None else "leader gap missing",
            result={
                "to": "leader",
                "gap_ms": ms,
                "gap_s": None if ms is None else round(ms / 1000.0, 3),
                "units": {"gap": "ms"},
                "data_freshness_s": field.freshness_s,
            },
        )

    target, kind, trace = resolve_driver(query, field, to=to if to not in ("ahead", "behind", "leader") else to)
    if to in ("ahead", "behind"):
        target, kind, trace = resolve_driver(query, field, to=to)
    elif to.startswith("position:"):
        try:
            pos = int(to.split(":", 1)[1])
            target = next((c for c in field.cars if _int(c.get("position")) == pos), None)
            kind = "position"
        except (TypeError, ValueError):
            target = None

    if target is None:
        return _report(session, "get_gap", field, available=False, error=kind, result={"to": to, "trace": trace})

    if target.get("player"):
        return _report(
            session,
            "get_gap",
            field,
            available=True,
            error=None,
            result={"to": "player", "gap_ms": 0, "gap_s": 0.0, "note": "target is player"},
        )

    if _int(target.get("position")) == 1 and kind == "leader":
        ms = _usable_gap_ms(player)
        return _report(
            session,
            "get_gap",
            field,
            available=ms is not None,
            error=None if ms is not None else "gap missing",
            result={"to": "leader", "gap_ms": ms, "gap_s": None if ms is None else round(ms / 1000.0, 3), "trace": trace},
        )

    interval = gap_to_target_ms(player, target)
    return _report(
        session,
        "get_gap",
        field,
        available=interval is not None,
        error=None if interval is not None else "gap not measured",
        result={
            "to": kind,
            "target_name": target.get("name"),
            "target_race_number": target.get("race_number"),
            "target_position": target.get("position"),
            "gap_ms": interval,
            "gap_s": None if interval is None else round(abs(interval) / 1000.0, 3),
            "trace": trace,
            "units": {"gap": "ms"},
            "data_freshness_s": field.freshness_s,
        },
    )


def tool_get_gap_trend(session: Any, args: Mapping[str, Any]) -> ToolReport:
    from telemetry.engineer_v2.race_prefetch import infer_gap_trend_target

    target = str(args.get("target") or infer_gap_trend_target(session.question or "") or "")
    if not target:
        field = build_race_field(session.snapshot, session.brief)
        return _report(
            session,
            "get_gap_trend",
            field,
            available=False,
            error="target not specified",
            result={},
        )
    laps = _int(args.get("laps")) or 3
    laps = max(2, min(8, int(laps)))
    field = build_race_field(session.snapshot, session.brief)
    brief = session.brief if isinstance(session.brief, dict) else {}
    hist = _gap_history(brief)
    key = "ahead_ms" if target in ("ahead", "in_front", "davanti") else "behind_ms"
    pts = [h for h in hist if _num(h.get(key)) is not None][-laps:]
    if len(pts) < 2:
        return _report(
            session,
            "get_gap_trend",
            field,
            available=False,
            error="insufficient gap history",
            result={"target": target, "samples": len(pts), "laps_requested": laps},
        )
    delta = _gap_closed_ms(pts, key)
    if target in ("ahead", "in_front", "davanti"):
        # Shrinking ahead gap -> closing / gaining on car ahead.
        gaining = delta is not None and delta > 0
        trend = "closing" if gaining else "opening"
    else:
        # Shrinking behind gap -> they gain on you (losing); growing behind gap -> you pull away.
        gaining = delta is not None and delta < 0
        trend = "pulling_away" if gaining else "losing"
    return _report(
        session,
        "get_gap_trend",
        field,
        available=True,
        error=None,
        result={
            "target": target,
            "laps_sampled": len(pts),
            "delta_ms": delta,
            "delta_s": None if delta is None else round(float(delta) / 1000.0, 3),
            "gaining_on_target": gaining,
            "trend": trend,
            "history": pts,
            "units": {"gap": "ms"},
            "data_freshness_s": field.freshness_s,
        },
    )


def tool_get_target_lap_time(session: Any, args: Mapping[str, Any]) -> ToolReport:
    query = str(args.get("target") or args.get("query") or session.question or "")
    field = build_race_field(session.snapshot, session.brief)
    to_hint = str(args.get("to") or "").strip() or None
    car, kind, trace = resolve_driver(query, field, to=to_hint)
    if car is None and to_hint in ("ahead", "behind"):
        car, kind, trace = resolve_driver(query, field, to=to_hint)
    if car is None and re.search(r"\b(ahead|davanti|in front|macchina davanti)\b", _fold(query)):
        car, kind, trace = resolve_driver(query, field, to="ahead")
    elif car is None and re.search(r"\b(behind|dietro|macchina dietro)\b", _fold(query)):
        car, kind, trace = resolve_driver(query, field, to="behind")
    elif car is None and re.search(r"\b(target lap|tempo obiettivo)\b", _fold(query)):
        car, kind, trace = resolve_driver(query, field, to="ahead")
    laps = _int(args.get("laps_remaining"))
    payload = compute_target_lap_time(session.snapshot, session.brief if isinstance(session.brief, dict) else {}, target=car, laps_remaining=laps)
    ok = payload.get("status") == "ok"
    return _report(session, "get_target_lap_time", field, available=ok, error=None if ok else str(payload.get("reason") or "missing"), result={**payload, "match_kind": kind, "trace": trace})


def tool_evaluate_rejoin(session: Any, args: Mapping[str, Any]) -> ToolReport:
    pit = args.get("pit_lap")
    mode = str(args.get("pit_lap_mode") or "").strip().lower()
    pit_lap: Optional[int]
    if mode == "now" or pit in (None, "", "now"):
        ctx = session.race_context()
        pit_lap = _int(getattr(ctx, "live_lap", None))
    elif mode == "next" and pit is None:
        ctx = session.race_context()
        live = _int(getattr(ctx, "live_lap", None))
        pit_lap = None if live is None else live + 1
    else:
        try:
            pit_lap = int(pit)
        except (TypeError, ValueError):
            pit_lap = None
    brief = session.brief if isinstance(session.brief, dict) else {}
    payload = evaluate_rejoin_projection(session.snapshot, brief, pit_lap=pit_lap)
    ok = payload.get("status") == "ok"
    return _report(
        session,
        "evaluate_rejoin",
        build_race_field(session.snapshot, brief),
        available=ok,
        error=None if ok else str(payload.get("reason") or "missing"),
        result=payload,
    )


def tool_evaluate_overtake_strategy(session: Any) -> ToolReport:
    brief = session.brief if isinstance(session.brief, dict) else {}
    payload = evaluate_overtake_strategy(session.snapshot, brief)
    ok = payload.get("status") == "ok"
    field = build_race_field(session.snapshot, brief)
    return _report(session, "evaluate_overtake_strategy", field, available=ok, error=None if ok else "missing", result=payload)


RACE_TOOL_HANDLERS = {
    "get_standings": tool_get_standings,
    "get_driver": tool_get_driver,
    "get_gap": tool_get_gap,
    "get_gap_trend": tool_get_gap_trend,
    "get_target_lap_time": tool_get_target_lap_time,
    "evaluate_rejoin": tool_evaluate_rejoin,
    "evaluate_overtake_strategy": tool_evaluate_overtake_strategy,
}

RACE_TOOL_NAMES = frozenset(RACE_TOOL_HANDLERS)


def race_session_best_laps(
    snapshot: Mapping[str, Any],
    brief: Optional[Mapping[str, Any]] = None,
) -> list[dict[str, Any]]:
    """Per-car best lap time from session history, else last completed lap."""
    field = build_race_field(snapshot, brief)
    hist = snapshot.get("session_history_by_car") if isinstance(snapshot.get("session_history_by_car"), dict) else {}
    out: list[dict[str, Any]] = []
    for car in field.cars:
        idx = _int(car.get("vehicle_idx"))
        best_ms: Optional[int] = None
        if idx is not None:
            block = hist.get(idx) or hist.get(str(idx))
            if isinstance(block, dict):
                laps_ms = [_valid_lap_ms(row.get("lap_time_ms")) for row in block.get("laps") or [] if isinstance(row, dict)]
                laps_ms = [ms for ms in laps_ms if ms is not None]
                if laps_ms:
                    best_ms = min(laps_ms)
        if best_ms is None:
            best_ms = _valid_lap_ms(car.get("last_lap_time_ms"))
        if best_ms is None:
            continue
        out.append(
            {
                "name": car.get("name"),
                "position": car.get("position"),
                "vehicle_idx": idx,
                "best_lap_time_ms": best_ms,
                "player": bool(car.get("player")),
            }
        )
    return out


__all__ = [
    "RACE_TOOL_HANDLERS",
    "RACE_TOOL_NAMES",
    "build_race_field",
    "compute_target_lap_time",
    "evaluate_overtake_strategy",
    "evaluate_rejoin_projection",
    "resolve_driver",
    "_interval_ms",
    "gap_to_target_ms",
    "tool_evaluate_rejoin",
    "tool_get_driver",
    "tool_get_gap",
    "tool_get_gap_trend",
    "tool_get_standings",
    "tool_get_target_lap_time",
    "race_session_best_laps",
]