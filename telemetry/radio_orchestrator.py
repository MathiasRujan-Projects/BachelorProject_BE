"""GPT as the radio orchestrator: which recorded lines say a call, in which order, with which numbers.

    ML + strategy engine  ->  radio rules (a call is due)  ->  THIS  ->  audio assembly  ->  radio

The race rules decide THAT the engineer speaks and what the call is (box, tyres, gap...). GPT
chooses HOW it is said from the recorded library: it may add a line or a number that helps now.
It never writes words and never types a number: a number comes only from the live snapshot, and
every plan is checked before it is played. If there is no key, GPT is slow, or its plan is wrong,
the rule-based lines play instead, so the radio is never silent and never says something unchecked.
Race-control calls (safety car, VSC, red flag) and the strategy call that follows are not delayed
by GPT: they go straight to the recorded lines.
"""
from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Callable, Optional

from telemetry import radio_grow
from telemetry.radio_clips import clips_for, clips_root, shared, window_clips
from telemetry.radio_voice import RadioVoiceError, _post_json, api_key

logger = logging.getLogger("telemetry.radio_orchestrator")

MODEL = "gpt-4.1-mini"
TIMEOUT_S = 4.0
MAX_ITEMS = 4
# Only these kinds go through GPT. Track events must be heard in seconds.
GPT_KINDS = ("lap_radio", "damage")
# Critical calls and the strategy call are the recorded lines. GPT must not delay them.
_RULES_ONLY = {"box", "tyres_limit", "fuel_critical", "pace_hold"}
_CATEGORIES = ("START", "RACE", "PIT", "STRAT", "TYRE", "TEMP", "FUEL", "PACE", "TRAFFIC", "FLAG", "CAR", "COMMS")
FAILURES_BEFORE_PAUSE = 2
PAUSE_S = 300.0

_catalog: Optional[dict[str, Any]] = None
_failures = 0
_paused_until = 0.0


# --------------------------------------------------------------------------- snapshot


def _num(value: Any) -> Optional[float]:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def snapshot_from_brief(brief: dict[str, Any]) -> dict[str, float]:
    """The numbers the engineer may say, by catalog field name. A field with no value is absent."""
    out: dict[str, float] = {}
    gaps = brief.get("gaps") if isinstance(brief.get("gaps"), dict) else {}
    for field, key in (("gap_ahead", "ahead_ms"), ("gap_behind", "behind_ms")):
        ms = _num(gaps.get(key))
        # 0 ms means "no car there" (leading) or no measurement, never a real gap: it is not offered.
        if ms is not None and 0 < ms <= 600_000:
            out[field] = round(ms / 1000.0, 1)
    tyres = brief.get("tyres") if isinstance(brief.get("tyres"), dict) else {}
    wear = _num(tyres.get("wear_avg_end"))
    if wear is not None and 0 <= wear <= 100:
        out["tyre_wear"] = round(wear, 1)
    forecast = brief.get("forecast") if isinstance(brief.get("forecast"), dict) else {}
    if forecast.get("available"):
        for field in ("fuel_laps_left", "fuel_margin_laps"):
            x = _num(forecast.get(field))
            if x is not None:
                out[field] = x
    strategy = brief.get("strategy") if isinstance(brief.get("strategy"), dict) else {}
    lap = _num(brief.get("lap"))
    if strategy.get("available") and lap is not None:
        window = strategy.get("pit_window") if isinstance(strategy.get("pit_window"), dict) else {}
        first = _num(window.get("first_lap"))
        if first is not None and first > lap:
            out["pit_window_open_lap"] = int(first)
        total = _num(strategy.get("total_laps"))
        if total is not None and total - lap >= 1:
            out["laps_remaining"] = int(total - lap)
    return out


# --------------------------------------------------------------------------- catalog


def load_catalog() -> Optional[dict[str, Any]]:
    global _catalog
    if _catalog is None:
        path = clips_root() / "radio_catalog.json"
        try:
            _catalog = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
    return _catalog


def catalog_now() -> Optional[dict[str, Any]]:
    """The recorded catalog plus any lines recorded since (kept in the library for good)."""
    base = load_catalog()
    if base is None:
        return None
    extra = shared().generated_lines()
    if not extra:
        return base
    known = {m["id"] for m in base.get("messages", [])}
    added = [{"id": e["id"], "priority": e["priority"], "text": e["text"]} for e in extra if e["id"] not in known]
    return {**base, "messages": list(base.get("messages", [])) + added}


def _prompt(radio: dict[str, Any], rule: list[dict[str, Any]], snapshot: dict[str, float], catalog: dict[str, Any]) -> list[dict[str, str]]:
    must = [c["message"] if "message" in c else c["template"] for c in rule]
    rules = list(catalog.get("rules") or []) + [
        "The call below was already decided by race rules and must be said: include every id in must_play.",
        f"You may add at most {MAX_ITEMS - len(rule)} more items, only if they help the driver right now. "
        "A number template is allowed only if each of its fields is in snapshot.",
        "Never play another priority 5 line and never contradict the call.",
        "If no listed line says something the driver needs right now, you may add one new line under "
        "\"propose\" (usually leave it empty). It is recorded for later calls and does not play now. "
        "A new line is a short calm radio sentence of 8 to 90 characters, letters and , . ? ! only, "
        "with no digits and no number or unit in words, unlike every listed line, priority 1 to 4, "
        "category one of " + ", ".join(_CATEGORIES) + ".",
    ]
    reasons = [r.get("code") for r in radio.get("reasons") or [] if isinstance(r, dict)]
    body = {
        "call": {
            "code": radio.get("radio_code"),
            "line": radio.get("radio_line"),
            "importance": radio.get("importance"),
            "action": radio.get("action"),
            "also_true": reasons,
        },
        "must_play": must,
        "snapshot": snapshot,
        "messages": [{"id": m["id"], "priority": m.get("priority"), "text": m.get("text")} for m in catalog.get("messages", [])],
        "templates": [
            {
                "id": t["id"],
                "says": t.get("says"),
                "example": (t.get("example") or {}).get("display"),
                "fields": [
                    {
                        "name": s.get("name"),
                        "from": s.get("from"),
                        "min": s.get("minimum"),
                        "max": s.get("maximum"),
                        "whole": s.get("integer"),
                    }
                    for s in t.get("slots", [])
                ],
                "note": t.get("note"),
            }
            for t in catalog.get("templates", [])
            if t.get("slots")
        ],
    }
    return [
        {"role": "system", "content": str(catalog.get("role", "")) + " " + " ".join(rules)},
        {"role": "user", "content": json.dumps(body, ensure_ascii=True) + '\nReturn JSON only: {"plan": [...], "propose": []}'},
    ]


# --------------------------------------------------------------------------- checking


class PlanRejected(ValueError):
    pass


def _bind_slots(
    template: str,
    mapping: dict[str, Any],
    spec: list[tuple[str, str, str]],
) -> dict[str, Any]:
    """Accept the slot name or the snapshot field as the key.

    The catalog shows both. A plan that says ``{"gap_behind": "gap_behind"}`` for
    GAP_BEHIND is the same instruction as ``{"gap": "gap_behind"}``. Any other key
    is still rejected, and the value must still be the snapshot field.
    """
    names = {name for name, _field, _unit in spec}
    by_field: dict[str, list[str]] = {}
    for name, field, _unit in spec:
        by_field.setdefault(field, []).append(name)
    bound: dict[str, Any] = {}
    for key, raw in mapping.items():
        if key in names:
            bound[key] = raw
            continue
        owners = by_field.get(str(key)) or []
        if len(owners) == 1:
            bound[owners[0]] = raw
            continue
        raise PlanRejected(f"{template} has an unknown slot")
    return bound


def _rules_only(code: str) -> bool:
    if code.startswith(("pit_window:", "repair:", "track:")):
        return True
    return code in _RULES_ONLY


def check_plan(
    raw: Any,
    rule: list[dict[str, Any]],
    snapshot: dict[str, float],
    catalog: dict[str, Any],
    slots: dict[str, list[tuple[str, str, str]]],
) -> list[dict[str, Any]]:
    """GPT's plan as playable items, or PlanRejected. Numbers are taken from ``snapshot`` only."""
    if not isinstance(raw, list) or not raw or len(raw) > MAX_ITEMS:
        raise PlanRejected(f"plan must be 1 to {MAX_ITEMS} items")
    ids = {m["id"] for m in catalog.get("messages", [])}
    urgent = set(catalog.get("urgent") or [])
    must = [c["message"] for c in rule if "message" in c]
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, dict) or set(item) - {"message", "template", "from"}:
            raise PlanRejected(f"item {i} is not a message or template")
        if "message" in item:
            if "template" in item or "from" in item:
                raise PlanRejected(f"item {i} mixes a message and a template")
            mid = item["message"]
            if mid not in ids:
                raise PlanRejected(f"unknown message {mid!r}")
            if mid in urgent and mid not in must:
                raise PlanRejected(f"{mid} is a race-rule line this call does not use")
            if mid in seen:
                raise PlanRejected(f"{mid} twice")
            seen.add(mid)
            items.append({"message": mid})
            continue
        tid = item.get("template")
        spec = slots.get(tid)
        if spec is None:
            raise PlanRejected(f"unknown template {tid!r}")
        mapping = item.get("from") or {}
        if not isinstance(mapping, dict):
            raise PlanRejected(f"{tid} from must be an object")
        mapping = _bind_slots(tid, mapping, spec)
        values: dict[str, float] = {}
        for name, field, _unit in spec:
            if mapping.get(name, field) != field:
                raise PlanRejected(f"{tid} {name} must come from {field}")
            if field not in snapshot:
                raise PlanRejected(f"{tid} needs {field}, which is not available")
            values[name] = snapshot[field]
        key = f"{tid}:{json.dumps(values, sort_keys=True)}"
        if key in seen:
            raise PlanRejected(f"{tid} twice")
        seen.add(key)
        items.append({"template": tid, "values": values})
    # What the call is about is always said: its line, and the number it carries.
    have = {it.get("message") or it.get("template") for it in items}
    owed = [dict(c) for c in rule if (c.get("message") or c.get("template")) not in have]
    if owed:
        items = [c for c in owed if "message" in c] + items + [c for c in owed if "template" in c]
    if len(items) > MAX_ITEMS:
        raise PlanRejected("too many items")
    return items


# --------------------------------------------------------------------------- orchestration


def _gpt_enabled(*, clock: Callable[[], float] = time.monotonic) -> bool:
    # ``clock`` defaults to time.monotonic. Replay passes a session clock.
    return os.getenv("F1_RADIO_PLANNER", "gpt").strip().lower() != "rules" and clock() >= _paused_until


def _note_failure(why: str, *, clock: Callable[[], float] = time.monotonic) -> None:
    global _failures, _paused_until
    _failures += 1
    logger.warning("radio planner: GPT unavailable (%s); rule lines play", why)
    if _failures >= FAILURES_BEFORE_PAUSE:
        _paused_until = clock() + PAUSE_S
        _failures = 0
        logger.warning("radio planner: GPT paused for %.0f s", PAUSE_S)


def _finish(radio: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    try:
        from telemetry.radio_delivery import log_delivery

        code = str(radio.get("radio_code") or "")
        lap = radio.get("lap")
        log_delivery(
            "generated",
            f"{lap}:{code}" if code else f"lap-{lap}",
            planner=result.get("planner"),
            session_uid=radio.get("session_uid"),
            lap=lap,
            code=code,
        )
    except Exception:
        logger.debug("radio delivery log was not written", exc_info=True)
    return result


def orchestrate(
    radio: dict[str, Any],
    *,
    kind: str,
    post: Optional[Callable[..., dict[str, Any]]] = None,
    key: Optional[str] = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """{"clips", "text", "planner"} for a radio call that is due. Never raises.

    ``clips`` is None when no recorded line says the call (the text voice takes over).
    """
    global _failures
    code, line = radio.get("radio_code"), radio.get("radio_line")
    if str(code or "").startswith("pit_window:"):
        rule = window_clips(radio)
        text = line
        try:
            spoken = shared().describe(rule) if rule else None
            if spoken:
                text = spoken
        except Exception:
            logger.exception("pit window radio could not be described")
        return _finish(radio, {"clips": rule, "text": text, "planner": "rules"})
    rule = clips_for(code, line)
    result: dict[str, Any] = {"clips": rule, "text": None, "planner": "rules"}
    if not rule:
        return _finish(radio, result)
    try:
        result["text"] = shared().describe(rule)
        if _rules_only(str(code or "")) or kind not in GPT_KINDS or not _gpt_enabled(clock=clock):
            return _finish(radio, result)
        key = key or api_key()
        catalog = catalog_now()
        slots = shared().template_slots()
        if not key or catalog is None or not slots:
            return _finish(radio, result)
        snapshot = snapshot_from_brief(radio)
        send = post or _post_json
        try:
            reply = send(
                "https://api.openai.com/v1/chat/completions",
                {
                    "model": MODEL,
                    "temperature": 0.2,
                    "max_tokens": 260,
                    "response_format": {"type": "json_object"},
                    "messages": _prompt(radio, rule, snapshot, catalog),
                },
                key,
                timeout=TIMEOUT_S,
            )
        except RadioVoiceError as exc:
            _note_failure(exc.message, clock=clock)
            return _finish(radio, result)
        choices = reply.get("choices") if isinstance(reply, dict) else None
        content = choices[0].get("message", {}).get("content") if isinstance(choices, list) and choices else None
        try:
            data = json.loads(content)
            if isinstance(data, dict) and data.get("propose"):
                radio_grow.request(
                    data["propose"],
                    catalog_texts=[str(m.get("text", "")) for m in catalog.get("messages", [])],
                    reason=str(radio.get("radio_code") or ""),
                )
            plan = check_plan(data["plan"], rule, snapshot, catalog, slots)
        except (TypeError, KeyError, ValueError) as exc:
            logger.warning("radio planner: GPT plan refused (%s); rule lines play", exc)
            return _finish(radio, result)
        text = shared().describe(plan)
        if text is None:  # a line or a number the recorded radio cannot say
            logger.warning("radio planner: GPT plan cannot be played; rule lines play")
            return _finish(radio, result)
        _failures = 0
        return _finish(radio, {"clips": plan, "text": text, "planner": "gpt"})
    except Exception:
        logger.exception("radio planner failed; rule lines play")
        return _finish(radio, result)
