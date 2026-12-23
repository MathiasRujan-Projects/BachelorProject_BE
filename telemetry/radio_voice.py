"""Phrasing and Realtime session setup. The Decision Engine stays the authority."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from telemetry.radio_importance import project_margin
from telemetry.tls import context as tls_context

_PROMPT_PATH = Path(__file__).with_name("race_engineer_prompt.txt")

# How this codebase supplies the "system" the prompt is allowed to use.
_BINDING = (
    "\n\n"
    "================================================================================\n"
    "OPERATIONAL BINDING FOR THIS SYSTEM\n"
    "================================================================================\n"
    "The race brief from get_race_brief is the system. Call get_race_brief before every answer.\n"
    "The brief action is the strategy decision. Repeat it only when the driver asks whether to box, stay out, or why.\n"
    "On any other question, answer only that question.\n"
    "Say the draft. Do not add a pit call or a setup change unless those words are already in the draft.\n"
    "If the driver asks for a future gap or margin, the forecast is the answer. Do not reply with the current gap.\n"
    "Use only numbers, repairs, and notes present in that brief or spoken by the driver.\n"
    "The brief track field is race control: phase sc, vsc or red means that period is running. "
    "While it runs there is no box or stay-out call unless the brief action says so. Say Stand by instead.\n"
    "In-race driver controls are only differential, brake balance, and front wing aero angle.\n"
    "Front wing aero angle is a pit-stop change, never an on-track change.\n"
    "Recommend one of those only when the brief contains recommended_adjustment.\n"
    "Otherwise acknowledge the symptom and do not invent a setting change.\n"
    "If a figure is missing, use a standard negative response from this prompt.\n"
    "When asked to say a line verbatim, say that line and nothing else.\n"
    "Spoken radio is plain text. No markdown.\n"
)

_TOOL = {
    "type": "function",
    "name": "get_race_brief",
    "description": "Latest race brief: the stored call, importance, pace, tyres, fuel, gaps, damage, driver controls, driver notes, track (race control: phase green, sc, vsc or red, with since_lap), strategy, and forecast. Driver controls are observed brake bias, differential, and front wing aero. recommended_adjustment is the only allowed setup change, and it is null unless the brief sets it. Front wing aero changes only at a pit stop. strategy is the simulator plan: plan (stop laps and compounds), box_this_lap, callout (pit window line to say as is), pit_window (first_lap, last_lap), target_lap, call_reason (window_closing or mandatory when boxing), alternative with alternative_loss_s, and if_box_now. forecast gives tyre_laps_to_cliff, fuel_margin_laps, and per-horizon mean lap time, wear and fuel. Quote these only when available is true.",
    "parameters": {"type": "object", "properties": {}, "required": []},
}


class RadioVoiceError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def engineer_instructions() -> str:
    """Style guide from race_engineer_prompt.txt, plus the brief-binding for this stack."""
    script = _PROMPT_PATH.read_text(encoding="utf-8").strip()
    return script + _BINDING


def api_key() -> Optional[str]:
    for name in ("OPENAI_API_KEY", "OPEN_AI_API_KEY"):
        raw = os.getenv(name)
        if raw and raw.strip():
            return raw.strip()
    return None


def _secs(ms: Any) -> str:
    try:
        return f"{float(ms) / 1000.0:.1f} seconds"
    except (TypeError, ValueError):
        return "unavailable"


def _named_adjustment(controls: dict[str, Any]) -> Optional[str]:
    rec = controls.get("recommended_adjustment")
    if not isinstance(rec, str):
        return None
    text = " ".join(rec.split())
    if not text or text.upper() in {"NONE", "NULL"}:
        return None
    low = text.lower()
    if not any(word in low for word in ("brake", "bias", "diff", "wing")):
        return None
    return text


def _whole(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _setting_reply(question: str, controls: dict[str, Any]) -> Optional[str]:
    """Report the three in-race controls. Never invent a change."""
    mentions_brake = any(word in question for word in ("brake bias", "brake balance", "break balance", "bias"))
    mentions_diff = "diff" in question
    mentions_wing = any(word in question for word in ("front wing", "wing angle", "aero")) and "damage" not in question
    handling = any(
        word in question
        for word in ("understeer", "oversteer", "locking", "snap", "unstable", "no grip", "washing", "traction")
    )
    asks_change = any(word in question for word in ("change", "adjust", "setup", "recommend"))
    if not (mentions_brake or mentions_diff or mentions_wing or handling or asks_change):
        return None

    rec = _named_adjustment(controls)
    if rec is not None:
        pit = " Next stop." if "wing" in rec.lower() else ""
        return f"Copy. {rec}.{pit}"

    if mentions_brake and not handling:
        bias = _whole(controls.get("brake_bias"))
        if bias is None:
            return "No brake bias figure. No setting recommendation."
        return f"Brake bias {bias}. No setting recommendation."

    if mentions_diff and not handling:
        on = _whole(controls.get("differential_on_throttle"))
        off = _whole(controls.get("differential_off_throttle"))
        if on is None and off is None:
            return "No differential figure. No setting recommendation."
        parts = []
        if on is not None:
            parts.append(f"on throttle {on}")
        if off is not None:
            parts.append(f"off throttle {off}")
        return f"Differential {', '.join(parts)}. No setting recommendation."

    if mentions_wing:
        wing = _whole(controls.get("front_wing_aero"))
        figure = f"Front wing aero {wing}." if wing is not None else "No front wing figure."
        return f"{figure} Change only at the stop. No setting recommendation."

    if handling:
        if "understeer" in question or "washing" in question:
            symptom = "Understeer"
        elif "locking" in question:
            symptom = "Locking"
        elif "traction" in question:
            symptom = "Traction"
        else:
            symptom = "Rear instability"
        return f"Copy. {symptom}. No setting recommendation."

    return "No setting recommendation."


_TRACK_WORDS = ("safety", "vsc", "virtual", "flag", "restart", "yellow", "track status")
_TRACK_SENTENCE = {
    "sc": "Safety car is out.",
    "vsc": "Virtual safety car.",
    "red": "Red flag.",
}


def _track_phase(brief: dict[str, Any]) -> Optional[str]:
    track = brief.get("track") if isinstance(brief.get("track"), dict) else {}
    phase = track.get("phase")
    return str(phase) if isinstance(phase, str) and phase else None


def _track_active(brief: dict[str, Any]) -> bool:
    return _track_phase(brief) in _TRACK_SENTENCE


def _track_reply(question: str, brief: dict[str, Any]) -> Optional[str]:
    """Race-control status from the brief. None when the question is not about it."""
    if not any(word in question for word in _TRACK_WORDS):
        return None
    phase = _track_phase(brief)
    if phase in _TRACK_SENTENCE:
        return _TRACK_SENTENCE[phase]
    if phase == "green":
        return "Green flag."
    return "No safety car or flag called."


def _laps_word(laps: int) -> str:
    words = ("", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
    if 1 <= laps <= 10:
        return words[laps]
    return str(laps)


def margin_sentence(projection: dict[str, Any]) -> str:
    """Radio line for a future gap. The number is the projection, not the current gap."""
    if projection.get("current_ms") is None or projection.get("close_per_lap_ms") is None:
        return "No reliable gap projection."
    lead = "Estimated" if int(projection.get("samples") or 0) >= 2 else "Possible"
    horizon = _laps_word(int(projection["horizon_laps"]))
    if projection.get("caught"):
        if projection.get("side") == "ahead":
            return f"{lead}. We catch the car ahead inside {horizon} laps."
        return f"{lead}. Car behind catches us inside {horizon} laps."
    seconds = float(projection["projected_ms"]) / 1000.0
    side = "behind" if projection.get("side") != "ahead" else "ahead"
    return f"{lead} gap {side} in {horizon} laps, {seconds:.1f} seconds."


def local_reply(question: str, brief: dict[str, Any]) -> str:
    """Answer from the brief alone. Used as the draft, and when the API is down."""
    q = " ".join(str(question or "").lower().split())
    action = str(brief.get("action") or "NO CALL").replace("_", " ")
    reason = str(brief.get("decision_reason") or "").strip()
    gaps = brief.get("gaps") if isinstance(brief.get("gaps"), dict) else {}
    tyres = brief.get("tyres") if isinstance(brief.get("tyres"), dict) else {}
    fuel = brief.get("fuel") if isinstance(brief.get("fuel"), dict) else {}
    repairs = brief.get("repairs") if isinstance(brief.get("repairs"), list) else []
    controls = brief.get("driver_controls") if isinstance(brief.get("driver_controls"), dict) else {}
    strategy = brief.get("strategy") if isinstance(brief.get("strategy"), dict) else {}
    outlook = brief.get("forecast") if isinstance(brief.get("forecast"), dict) else {}
    call = f"The call is {action}."
    if reason:
        from telemetry.decision_reason_speech import decision_reason_is_internal

        if not decision_reason_is_internal(reason):
            call = f"{call} {reason}."
    plan = f" Plan is {strategy['plan']}." if strategy.get("available") and strategy.get("plan") else ""

    setting = _setting_reply(q, controls)
    if setting is not None:
        return setting

    projection = project_margin(q, brief)
    if projection is not None:
        return margin_sentence(projection)

    track = _track_reply(q, brief)
    if track is not None:
        return track

    red = strategy.get("red") if isinstance(strategy, dict) else None
    if isinstance(red, dict) and any(
        word in q
        for word in (
            "box",
            "pit",
            "stop",
            "stay",
            "plan",
            "strategy",
            "window",
            "risk",
            "chance",
            "percent",
            "position",
            "recover",
            "hold",
            "tyre",
            "compound",
        )
    ):
        if strategy.get("callout"):
            return str(strategy["callout"])

    if _track_active(brief) and any(
        word in q for word in ("box", "pit", "stop", "stay", "plan", "strategy", "window")
    ):
        # The green-lap call is stale and no track-status call exists yet.
        return f"{_TRACK_SENTENCE[_track_phase(brief)]} Stand by."

    if any(word in q for word in ("box", "pit", "stop", "stay", "plan", "strategy", "window")):
        window = f" {strategy['callout']}" if strategy.get("available") and strategy.get("callout") else ""
        return call + window + plan
    if "behind" in q:
        if gaps.get("behind_ms") is None:
            return "No gap behind yet."
        return f"Car behind is {_secs(gaps.get('behind_ms'))}."
    if "ahead" in q or "gap" in q or "leader" in q:
        if "leader" in q and gaps.get("leader_ms") is not None:
            return f"Gap to the leader is {_secs(gaps.get('leader_ms'))}."
        if gaps.get("ahead_ms") is None:
            return "No gap ahead yet."
        return f"Gap ahead is {_secs(gaps.get('ahead_ms'))}."
    if any(word in q for word in ("tyre", "tire", "wear", "deg")):
        wear = tyres.get("wear_delta_avg")
        age = tyres.get("tyre_age_at_start")
        if wear is None and age is None:
            return f"{call} No tyre figure yet."
        bits = []
        if age is not None:
            bits.append(f"age {int(float(age))}")
        if wear is not None:
            bits.append(f"wear plus {float(wear):.1f} a lap")
        life = outlook.get("tyre_laps_to_cliff") if outlook.get("available") else None
        tail = f" Good for about {int(life)} more laps." if life is not None else ""
        return f"{call} Tyres: {', '.join(bits)}.{tail}"
    if "fuel" in q:
        used = fuel.get("fuel_consumed_kg")
        if used is None:
            return f"{call} No fuel figure yet."
        margin = outlook.get("fuel_margin_laps") if outlook.get("available") else None
        if margin is None:
            tail = ""
        elif float(margin) >= 0:
            tail = f" Fuel good to the flag, {float(margin):.1f} laps spare."
        else:
            tail = f" Fuel short by {abs(float(margin)):.1f} laps."
        return f"{call} Using {float(used):.2f} kilos a lap.{tail}"
    if any(word in q for word in ("wing", "damage", "broken")):
        if repairs:
            after = strategy.get("if_box_now") if strategy.get("available") else None
            tail = f" Plan if we box now: {after}." if after else ""
            return "Box this lap. " + ". ".join(str(r) for r in repairs) + "." + tail
        return f"{call} No repair flagged."
    line = str(brief.get("radio_line") or "").strip()
    if line:
        return f"{call} {line}"
    return call


def _post_json(url: str, body: dict[str, Any], key: str, timeout: float = 12.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=tls_context()) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RadioVoiceError(502, f"OpenAI request failed ({exc.code})") from None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        raise RadioVoiceError(502, "OpenAI request failed") from None
    if not isinstance(payload, dict):
        raise RadioVoiceError(502, "OpenAI request failed")
    return payload


def _asks_for_call(question: str) -> bool:
    q = " ".join(str(question or "").lower().split())
    return any(word in q for word in ("box", "pit", "stop", "stay", "why", "plan", "strategy"))


def phrase_snapshot(question: str, brief: dict[str, Any], draft: str) -> dict[str, Any]:
    """Strategy fields go out only when the driver asked for the call."""
    controls = brief.get("driver_controls") if isinstance(brief.get("driver_controls"), dict) else {}
    snapshot: dict[str, Any] = {
        "importance": brief.get("importance"),
        "gaps": brief.get("gaps"),
        "tyres": brief.get("tyres"),
        "fuel": brief.get("fuel"),
        "repairs": brief.get("repairs"),
        "driver_controls": controls,
        "driver_notes": brief.get("driver_notes"),
        "track": brief.get("track"),
        "draft": draft,
    }
    if _asks_for_call(question):
        snapshot["action"] = brief.get("action")
        snapshot["decision_reason"] = brief.get("decision_reason")
        snapshot["radio_line"] = brief.get("radio_line")
        snapshot["strategy"] = brief.get("strategy")
    outlook = brief.get("forecast") if isinstance(brief.get("forecast"), dict) else {}
    if outlook.get("available"):
        snapshot["outlook"] = {
            "tyre_laps_to_cliff": outlook.get("tyre_laps_to_cliff"),
            "fuel_margin_laps": outlook.get("fuel_margin_laps"),
        }
    projection = project_margin(question, brief)
    if projection is not None:
        snapshot.pop("gaps", None)
        snapshot["forecast"] = {
            "side": projection.get("side"),
            "horizon_laps": projection.get("horizon_laps"),
            "projected_ms": projection.get("projected_ms"),
            "caught": projection.get("caught"),
            "close_per_lap_ms": projection.get("close_per_lap_ms"),
            "pace_model_delta_ms": projection.get("pace_delta_ms"),
            "sentence": margin_sentence(projection),
        }
    return snapshot


def keep_phrased(reply: str, draft: str, question: str, brief: dict[str, Any]) -> str:
    """Drop a reply that adds a pit call or a setup change the draft does not contain."""
    spoken = " ".join(str(reply or "").split())
    if not spoken:
        return draft
    reply_l = spoken.lower()
    draft_l = draft.lower()
    if "box" in reply_l and "box" not in draft_l and not _asks_for_call(question):
        return draft
    controls = brief.get("driver_controls") if isinstance(brief.get("driver_controls"), dict) else {}
    if _named_adjustment(controls) is None:
        for token in ("plus", "minus", "forward", "rearward", "next stop"):
            if token in reply_l and token not in draft_l:
                return draft
    projection = project_margin(question, brief)
    if projection is not None and projection.get("close_per_lap_ms") is not None:
        if projection.get("caught"):
            if "catch" not in reply_l:
                return draft
        else:
            seconds = f"{float(projection['projected_ms']) / 1000.0:.1f}"
            if seconds not in spoken:
                return draft
    return spoken


def phrase_reply(question: str, brief: dict[str, Any]) -> str:
    """One or two radio sentences. Falls back to the brief draft if the key or the call fails."""
    draft = local_reply(question, brief)
    key = api_key()
    if not key:
        return draft
    snapshot = phrase_snapshot(question, brief, draft)
    forecast_rule = ""
    if snapshot.get("forecast"):
        forecast_rule = "The driver asked for a future margin. Say the forecast. Do not answer with the current gap. "
    try:
        payload = _post_json(
            "https://api.openai.com/v1/chat/completions",
            {
                "model": "gpt-4.1-mini",
                "temperature": 0.3,
                "max_tokens": 80,
                "messages": [
                    {"role": "system", "content": engineer_instructions()},
                    {
                        "role": "user",
                        "content": (
                            "Say the draft as team radio. "
                            + forecast_rule
                            + "Do not add a pit call or a setup change unless those words are already in the draft. "
                            "Do not add numbers that are not in the draft or the brief.\n"
                            + json.dumps(snapshot, ensure_ascii=True)
                            + "\nDriver: "
                            + question
                        ),
                    },
                ],
            },
            key,
            timeout=8.0,
        )
    except RadioVoiceError:
        return draft
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return draft
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    text = message.get("content") if isinstance(message, dict) else None
    if not isinstance(text, str) or not text.strip():
        return draft
    return keep_phrased(text, draft, question, brief)


def session_body() -> dict[str, Any]:
    return {
        "expires_after": {"anchor": "created_at", "seconds": 3600},
        "session": {
            "type": "realtime",
            "model": "gpt-realtime",
            "instructions": engineer_instructions(),
            "audio": {
                "input": {
                    "transcription": {"model": "gpt-4o-mini-transcribe"},
                    "turn_detection": None,
                },
                # Interactive OpenAI session only. Race-radio playback does not
                # use this voice and does not fall back to it when a clip or
                # the configured ElevenLabs voice is missing.
                "output": {"voice": "alloy"},
            },
            "tools": [_TOOL],
            "tool_choice": "auto",
        },
    }


def _secret_value(payload: dict[str, Any]) -> str:
    if isinstance(payload.get("value"), str) and payload["value"]:
        return payload["value"]
    nested = payload.get("client_secret")
    if isinstance(nested, dict) and isinstance(nested.get("value"), str) and nested["value"]:
        return nested["value"]
    raise RadioVoiceError(502, "OpenAI did not return a client secret")


def connect_realtime(offer_sdp: str) -> str:
    """Exchange a browser SDP offer. The long-lived key stays on the server."""
    offer = str(offer_sdp or "").strip()
    if not offer:
        raise RadioVoiceError(400, "SDP offer required")
    key = api_key()
    if not key:
        raise RadioVoiceError(503, "Set OPENAI_API_KEY or OPEN_AI_API_KEY in Backend/.env")
    created = _post_json(
        "https://api.openai.com/v1/realtime/client_secrets",
        session_body(),
        key,
        timeout=15.0,
    )
    secret = _secret_value(created)
    req = urllib.request.Request(
        "https://api.openai.com/v1/realtime/calls",
        data=offer.encode("utf-8"),
        headers={
            "Authorization": f"Bearer {secret}",
            "Content-Type": "application/sdp",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20.0, context=tls_context()) as resp:
            answer = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise RadioVoiceError(502, f"Realtime connect failed ({exc.code})") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise RadioVoiceError(502, "Realtime connect failed") from None
    if "v=0" not in answer:
        raise RadioVoiceError(502, "Realtime connect failed")
    return answer
