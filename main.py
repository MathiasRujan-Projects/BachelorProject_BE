from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from fastapi import Body, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response

from telemetry.analytics_db import (
    compute_corpus_ml_readiness,
    compute_session_ml_readiness,
    compute_summary,
    delete_session,
    get_car_motion,
    get_driver_inputs,
    get_race_events,
    get_race_state,
    get_session_header_meta,
    get_strategy_data,
    get_tyre_data,
    list_sessions,
)
from telemetry.driver_dna import (
    generate_and_write,
    list_eligible_races,
    load_preferences,
    load_profile,
    parse_uid as parse_session_uid,
    public_methodology,
    save_preferences,
)
from telemetry.voice_talkback.access import LocalOnly, assert_local
from telemetry.voice_talkback.client import talkback_request
from telemetry.driver_model_lifecycle import (
    activation_status,
    calibrate as calibrate_driver_model,
    compare_models,
    deselect_model,
    get_model,
    list_models,
    load_model_prior,
    load_snaps_for_uids,
    refuse_activation,
    select_model,
    selected_status,
    traces_for_race,
)
from telemetry.db_admin import delete_test_rows, insert_test_rows
from telemetry.live_message_feed import publish_live_message, read_live_messages
from telemetry.race_brief import append_note, read_brief
from telemetry.radio_clips import render_wav as render_radio_wav, shared as radio_clips
from telemetry.radio_voice import RadioVoiceError, connect_realtime, phrase_reply
from telemetry.test_race import commit_test_lap, public_test_race
from telemetry.mysql_sink import TelemetryMysqlSink, create_mysql_sink_from_env
from telemetry.pg_pool import close_pool
from telemetry.pg_sink import TelemetryPgSink, create_pg_sink_from_env
from telemetry.userdb import UserdbRecorder, create_userdb_recorder_from_env
from telemetry.parser import session_uid_to_pg
from telemetry.replay.capture import (
    CaptureRecorder,
    idle_status,
    recorder_from_env,
    recording_enabled_from_env,
)
from telemetry.state import TelemetryState
from telemetry.udp_listener import UdpTelemetryListener

from telemetry.lap_builder import find_backend_dir

_BACKEND_DIR = find_backend_dir()
load_dotenv(_BACKEND_DIR / ".env")
load_dotenv(_BACKEND_DIR.parent / "ElevenLabs-Radio" / ".env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("app")

app = FastAPI(title="F1 2025 Telemetry Bridge")
TRACK_MODELS_DIR = _BACKEND_DIR / "track-models"
TRACK_IMAGES_DIR = _BACKEND_DIR / "track-images"
TRACK_IMAGE_DIRS = (TRACK_IMAGES_DIR, _BACKEND_DIR.parent / "Frontend" / "TrackImages")
TRACK_MAP_CONFIGS_DIR = _BACKEND_DIR / "track-map-configs"
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

telemetry_state = TelemetryState()
mysql_sink: TelemetryMysqlSink | None = create_mysql_sink_from_env()
pg_sink: TelemetryPgSink | None = create_pg_sink_from_env()
userdb_recorder: UserdbRecorder | None = create_userdb_recorder_from_env()
udp_listener = UdpTelemetryListener(
    telemetry_state,
    port=20777,
    mysql_sink=mysql_sink,
    pg_sink=pg_sink,
    userdb_recorder=userdb_recorder,
)
udp_recorder: CaptureRecorder | None = None


def _ensure_recorder() -> CaptureRecorder:
    global udp_recorder
    if udp_recorder is None:
        status = udp_listener.get_status()
        udp_recorder = recorder_from_env(str(status["host"]), int(status["port"]))
        udp_listener.set_recorder(udp_recorder)
    return udp_recorder


@app.on_event("startup")
async def on_startup() -> None:
    global udp_recorder
    if recording_enabled_from_env():
        udp_recorder = _ensure_recorder()
        udp_recorder.start()
    udp_listener.start()
    from telemetry.engineer_v2.voice_orchestrator import v2_live_enabled

    if v2_live_enabled():
        def publish_intro() -> None:
            try:
                from telemetry.engineer_v2.turn import warm_live_stack

                warm_live_stack()
            except Exception:
                logger.exception("v2 warm-up failed")
            try:
                _v2_turn().announce_intro()
            except Exception:
                logger.exception("v2 intro was not published")

        await asyncio.to_thread(publish_intro)
    from telemetry.engineer_v2.p6_live import start_p6_live

    def telemetry_getter() -> dict[str, Any]:
        latest = telemetry_state.get_latest()
        return latest if isinstance(latest, dict) else {}

    def ptt_down_getter() -> bool:
        try:
            return bool(_v2_turn().orchestrator.arbiter.ptt_down)
        except Exception:
            return False

    await asyncio.to_thread(start_p6_live, telemetry_getter=telemetry_getter, ptt_down_getter=ptt_down_getter)


@app.on_event("shutdown")
async def on_shutdown() -> None:
    from telemetry.engineer_v2.p6_live import stop_p6_live

    await asyncio.to_thread(stop_p6_live)
    udp_listener.stop()
    if udp_recorder is not None:
        udp_recorder.stop(timeout=10.0)
    if mysql_sink is not None:
        mysql_sink.stop()
    if pg_sink is not None:
        pg_sink.stop()
    if userdb_recorder is not None:
        userdb_recorder.stop()
    close_pool()


@app.get("/telemetry")
async def get_telemetry() -> dict[str, Any]:
    return telemetry_state.get_latest()


@app.get("/api/parser-debug")
async def api_parser_debug() -> dict[str, Any]:
    """Latest player-car fields with the byte offset the parser reads."""
    return udp_listener.parser_debug_snapshot()


@app.get("/api/udp/status")
async def api_udp_status() -> dict[str, Any]:
    """UDP listener diagnostics: verify the game is sending packets to this machine."""
    status = udp_listener.get_status()
    latest = telemetry_state.get_latest()
    status["game_data_live"] = int(latest.get("session_uid") or 0) != 0
    status["latest_frame_id"] = int(latest.get("frame_identifier") or 0)
    status["latest_speed"] = int(latest.get("speed") or 0)
    return status


@app.post("/api/recording/start")
async def api_recording_start() -> dict[str, Any]:
    """Start a raw UDP recording. A recording that is already running is unchanged."""
    recorder = _ensure_recorder()
    recorder.start()
    return recorder.status()


@app.post("/api/recording/stop")
async def api_recording_stop() -> dict[str, Any]:
    """Flush and close the raw UDP recording."""
    if udp_recorder is None:
        return idle_status()
    udp_recorder.stop(timeout=10.0)
    return udp_recorder.status()


@app.get("/api/recording/status")
async def api_recording_status() -> dict[str, Any]:
    """Path, record and drop counts, bytes written, and recorder state."""
    if udp_recorder is None:
        return idle_status()
    return udp_recorder.status()


@app.get("/api/db/recording-status")
async def api_db_recording_status() -> dict[str, Any]:
    """Whether live telemetry is currently being written to Postgres (header REC LED)."""
    if pg_sink is None:
        return {"enabled": False, "recording": False, "state": "disabled"}
    status = pg_sink.get_status()
    latest = telemetry_state.get_latest()
    game_live = int(latest.get("session_uid") or 0) != 0
    age = status["last_write_age_s"]
    err_age = status["last_error_age_s"]
    recording = status["connected"] and age is not None and age < 5.0
    if not status["worker_alive"]:
        state = "stopped"
    elif not status["connected"] or (err_age is not None and err_age < 5.0 and not recording):
        state = "error"
    elif recording:
        state = "recording"
    elif game_live:
        state = "stalled"
    else:
        state = "idle"
    status.update({"recording": recording, "state": state, "game_data_live": game_live})
    return status


@app.get("/api/race-engineer/test-race")
async def api_race_engineer_test_race() -> dict[str, Any]:
    """Fifteen scripted laps. The importance gate decides which laps open the radio."""
    return public_test_race()


@app.post("/api/race-engineer/test-race/lap")
async def api_race_engineer_test_lap(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Point the engineer brief at one lap of the 15-lap test."""
    try:
        lap = int(payload.get("lap"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="lap required") from exc
    try:
        return await asyncio.to_thread(commit_test_lap, lap)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/race-engineer/messages")
async def api_race_engineer_messages() -> dict[str, Any]:
    """Latest Live Race Engineer messages (file feed; no DB)."""
    feed = read_live_messages()
    messages = feed.get("messages") if isinstance(feed.get("messages"), list) else []
    visible = []
    for row in messages:
        if not isinstance(row, dict):
            continue
        kind = str(row.get("kind") or "")
        code = str((row.get("context") or {}).get("radio_code") or row.get("radio_code") or "")
        if kind != "talkback_ack" and code.startswith("PHASE9_ACK"):
            continue
        visible.append(row)
    feed = {**feed, "messages": visible}
    return feed


@app.get("/api/race-engineer/brief")
async def api_race_engineer_brief() -> dict[str, Any]:
    """Current call and figures. Updated on quiet laps too, so questions stay fresh."""
    return read_brief()


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _publish_exchange(
    driver: str,
    engineer: str,
    *,
    kind: str,
    speak: bool,
    source: str = "typed",
    turn_id: str | None = None,
    event_id: str | None = None,
    priority: int | None = None,
    inherit_call: bool = True,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    brief = read_brief()
    lap = int(brief.get("lap") or 0)
    lines = []
    if driver:
        lines.append({"who": "driver", "text": driver})
    if engineer:
        lines.append({"who": "engineer", "text": engineer})
    # A driver question must not inherit the current BOX call. That would
    # publish the reply at priority 40 and look like an operational pit call.
    action = brief.get("action") if inherit_call else None
    try:
        importance = int(brief.get("importance") or 0) if inherit_call else 1
    except (TypeError, ValueError):
        importance = 0 if inherit_call else 1
    publish_live_message(
        lap_number=lap,
        live_lap=int(brief.get("live_lap") or lap),
        text=engineer or driver,
        action=action,
        session_uid=brief.get("session_uid"),
        vehicle_idx=brief.get("vehicle_idx"),
        kind=kind,
        speak=speak,
        importance=importance,
        lines=lines,
        source=source,
        playback="skipped" if not speak else "queued",
        event_id=event_id or turn_id,
        turn_id=turn_id,
        priority=priority,
        context=context,
    )
    feed = read_live_messages()
    messages = feed.get("messages") if isinstance(feed.get("messages"), list) else []
    last = messages[-1] if messages else {}
    return {
        "driver": driver,
        "engineer": engineer,
        "lap": lap,
        "emitted_utc": last.get("emitted_utc") if isinstance(last, dict) else None,
        "event_id": last.get("event_id") if isinstance(last, dict) else None,
    }


@app.post("/api/race-engineer/ask")
async def api_race_engineer_ask(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Driver question. Answered from the current brief, on a quiet lap the same as a loud one."""
    text = _clean_text(payload.get("text"))
    if not text:
        raise HTTPException(status_code=400, detail="text required")
    from telemetry.voice_talkback.client import talkback_request

    code, body = await asyncio.to_thread(talkback_request, "POST", "/ask", {"text": text}, 25)
    if code == 200 and isinstance(body, dict) and body.get("text"):
        body["engineer"] = body.get("text")
        body["driver"] = text
        body["speak"] = False
        return body
    from telemetry.race_brief import read_brief
    from telemetry.voice_talkback.context import build_context
    from telemetry.voice_talkback.dialogue_state import load_dialogue, save_dialogue
    from telemetry.voice_talkback.dispatch import complete_offline_turn

    def _local() -> dict[str, Any]:
        brief = append_note(text)
        ctx = build_context(telemetry_state.get_latest(), brief=brief or read_brief())
        previous = load_dialogue(getattr(ctx, "session_uid", None))
        spoken = complete_offline_turn(text, ctx, previous=previous)
        info = (spoken.details or {}).get("understanding") or {}
        block = (spoken.details or {}).get("conversation") or {}
        from telemetry.voice_talkback.understand import Understanding

        save_dialogue(
            getattr(ctx, "session_uid", None),
            Understanding(
                str(info.get("intent") or spoken.intent),
                lap=info.get("lap"),
                compound=info.get("compound"),
                follow_up=bool(info.get("follow_up")),
                source=str(info.get("source") or "rules"),
                pit_now=bool(info.get("pit_now")),
                extend_laps=info.get("extend_laps"),
                two_stop=bool(info.get("two_stop")),
            ),
        )
        delivery = block.get("delivery") if isinstance(block.get("delivery"), dict) else {}
        try:
            reply_priority = int(delivery.get("priority") or 20)
        except (TypeError, ValueError):
            reply_priority = 20
        if reply_priority >= 40:
            reply_priority = 20
        published = _publish_exchange(
            text,
            spoken.text,
            kind="talkback",
            speak=False,
            source="typed",
            turn_id=block.get("turn_id"),
            event_id=delivery.get("event_id") or (None if not block.get("turn_id") else f"talk_{block.get('turn_id')}"),
            priority=reply_priority,
            inherit_call=False,
            context={
                "conversation_version": block.get("version"),
                "turn_id": block.get("turn_id"),
                "input_source": "typed",
                "entry_point": block.get("entry_point"),
                "solicited": True,
                "priority": reply_priority,
            },
        )
        published["engineer"] = spoken.text
        published["playback"] = "skipped"
        published["speak"] = False
        published["conversation_version"] = block.get("version")
        return published

    return await asyncio.to_thread(_local)


@app.post("/api/race-engineer/exchange")
async def api_race_engineer_exchange(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Record a voice turn that the Realtime session already spoke."""
    driver = _clean_text(payload.get("driver"))
    engineer = _clean_text(payload.get("engineer"))
    if not driver and not engineer:
        raise HTTPException(status_code=400, detail="driver or engineer text required")
    if driver:
        await asyncio.to_thread(append_note, driver)
    return _publish_exchange(
        driver,
        engineer,
        kind="voice",
        speak=False,
        source="voice",
        priority=20,
        inherit_call=False,
    )


@app.get("/api/radio/status")
async def api_radio_status() -> dict[str, Any]:
    """Whether the recorded ElevenLabs radio can play (no API key involved)."""
    return await asyncio.to_thread(radio_clips().status)


@app.post("/api/radio/render")
async def api_radio_render(payload: dict[str, Any] = Body(...)) -> Response:
    """WAV of recorded radio lines: {"plan": [{"message": "PIT_002"}, ...]}.

    When ``event_id`` is omitted (build-1 ``race-radio.js`` ``playRecorded``), render is
    legacy and not claim-gated. Pass ``event_id`` + ``owner`` to enforce the active grant.
    """
    event_id = str(payload.get("event_id") or "").strip()
    if event_id:
        from telemetry.voice_talkback.audio_bus import event_claim_block_reason, note_event_render_authorized

        owner = str(payload.get("owner") or "browser")
        token = str(payload.get("claim_token") or "")
        refused = await asyncio.to_thread(event_claim_block_reason, event_id, owner, claim_token=token)
        if refused:
            raise HTTPException(status_code=409, detail=refused)
    wav = await asyncio.to_thread(render_radio_wav, payload.get("plan"))
    if wav is None:
        raise HTTPException(status_code=404, detail="recorded radio line not available")
    if event_id:
        await asyncio.to_thread(note_event_render_authorized, event_id, owner, claim_token=token)
    try:
        from telemetry.voice_talkback.lease import note_playback

        note_playback(wav, payload.get("plan"))
    except Exception:
        logger.warning("radio playback lease was not written")
    return Response(content=wav, media_type="audio/wav")


@app.post("/api/radio/claim")
async def api_radio_claim(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """The browser must hold this claim before it plays engineer audio."""
    from telemetry.voice_talkback.audio_bus import claim

    owner = str(payload.get("owner") or "browser")
    try:
        priority = int(payload.get("priority") or 30)
        seconds = float(payload.get("seconds") or 8)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="invalid claim") from exc
    return await asyncio.to_thread(claim, owner, priority, seconds)


@app.post("/api/radio/release")
async def api_radio_release(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    from telemetry.voice_talkback.audio_bus import release

    await asyncio.to_thread(release, str(payload.get("owner") or "browser"), str(payload.get("generation") or ""))
    return {"ok": True}


@app.get("/api/radio/owner")
async def api_radio_owner() -> dict[str, Any]:
    from telemetry.voice_talkback.audio_bus import snapshot

    return await asyncio.to_thread(snapshot)


@app.post("/api/radio/playback")
async def api_radio_playback(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    from telemetry.live_message_feed import update_playback

    event_id = str(payload.get("event_id") or "")
    status = str(payload.get("playback") or "")
    allowed = {"queued", "playing", "played", "interrupted", "skipped", "failed", "shown"}
    if not event_id or status not in allowed:
        raise HTTPException(status_code=400, detail="event_id and playback required")
    from telemetry.voice_talkback.audio_bus import finish_event

    audit = await asyncio.to_thread(
        finish_event,
        event_id,
        status,
        owner=str(payload.get("owner") or "browser"),
        renderer=str(payload.get("renderer") or ""),
        claim_token=str(payload.get("claim_token") or ""),
    )
    if audit.get("ok") is False:
        return {"ok": False, "feed_updated": False, "reason": str(audit.get("reason") or "claim_refused")}
    updated = await asyncio.to_thread(update_playback, event_id, status)
    if status == "playing":
        kind = str(payload.get("kind") or "")
        if not kind and event_id:
            try:
                from telemetry.live_message_feed import read_live_messages

                feed = await asyncio.to_thread(read_live_messages)
                for row in feed.get("messages") or []:
                    if isinstance(row, dict) and row.get("event_id") == event_id:
                        kind = str(row.get("kind") or "")
                        break
            except Exception:
                kind = ""
        try:
            from telemetry.engineer_v2.voice_latency import note_playback_start

            note_playback_start(event_id, kind=kind)
        except Exception:
            logger.warning("playback start was not logged for latency")
    return {"ok": updated}


@app.post("/api/radio/event")
async def api_radio_event(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """One logical radio event may be claimed by one player."""
    from telemetry.voice_talkback.audio_bus import claim_event, logical_key

    event_id = str(payload.get("event_id") or "")
    feed_logical = str(payload.get("logical_key") or "").strip()
    message = {
        "session_uid": payload.get("session_uid"),
        "lap_number": payload.get("lap_number"),
        "kind": payload.get("kind"),
        "action": payload.get("action"),
        "text": payload.get("text"),
        "event_id": event_id,
        "logical_key": feed_logical or None,
    }
    if not feed_logical and event_id:
        try:
            from telemetry.live_message_feed import read_live_messages

            feed = await asyncio.to_thread(read_live_messages)
            for row in feed.get("messages") or []:
                if isinstance(row, dict) and str(row.get("event_id") or "") == event_id:
                    message = dict(row)
                    feed_logical = str(row.get("logical_key") or "").strip()
                    break
        except Exception:
            pass
    result = await asyncio.to_thread(
        claim_event,
        event_id,
        feed_logical or logical_key(message),
        str(payload.get("owner") or "browser"),
        producer=str(payload.get("producer") or "browser"),
        renderer=str(payload.get("renderer") or ""),
        repeat=bool(payload.get("repeat")),
        dynamic_tts=bool(payload.get("dynamic")),
    )
    return result


@app.post("/api/radio/revalidate")
async def api_radio_revalidate(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    from telemetry.battle_radio import revalidate
    from telemetry.live_message_feed import read_live_messages

    event_id = str(payload.get("event_id") or "")
    feed = await asyncio.to_thread(read_live_messages)
    message = next((row for row in feed.get("messages") or [] if isinstance(row, dict) and row.get("event_id") == event_id), None)
    if message is None and isinstance(payload.get("message"), dict):
        message = payload["message"]
    latest = telemetry_state.get_latest()
    return revalidate(message if isinstance(message, dict) else {}, latest if isinstance(latest, dict) else {})


@app.post("/api/radio/speak")
async def api_radio_speak(payload: dict[str, Any] = Body(...)) -> Response:
    """Dynamic speech in the configured ElevenLabs voice. No other voice is substituted."""
    text = _clean_text(payload.get("text"))
    if not text:
        raise HTTPException(status_code=400, detail="text required")
    from telemetry.voice_talkback.audio_bus import snapshot
    from telemetry.voice_talkback.synth import _api_key, _voice_id

    event_id = str(payload.get("event_id") or "speak")
    from telemetry.engineer_v2.voice_orchestrator import speak_block_reason

    blocked = speak_block_reason(event_id)
    if blocked:
        _log_speak(event_id, {"tts_ms": 0.0, "tts_chars": len(text), "fallback": blocked, "cache_hit": False})
        raise HTTPException(status_code=409, detail=blocked)
    if event_id != "speak":
        from telemetry.voice_talkback.audio_bus import event_claim_block_reason, note_event_speak_authorized

        owner = str(payload.get("owner") or "browser")
        token = str(payload.get("claim_token") or "")
        refused = await asyncio.to_thread(event_claim_block_reason, event_id, owner, claim_token=token)
        if refused:
            _log_speak(
                event_id,
                {"tts_ms": 0.0, "tts_chars": len(text), "fallback": refused, "cache_hit": False},
            )
            raise HTTPException(status_code=409, detail=refused)
    if not _api_key() or not _voice_id():
        _log_speak(event_id, {"tts_ms": 0.0, "tts_chars": len(text), "fallback": "voice_unconfigured", "cache_hit": False})
        raise HTTPException(status_code=409, detail="voice_unconfigured")
    before = snapshot()
    timeout_s, talkback = _speak_render(payload, event_id)

    def render() -> tuple[bytes | None, dict[str, Any]]:
        from telemetry.engineer_v2.voice_orchestrator import render_dynamic

        return render_dynamic(text, "calm", timeout_s, talkback=talkback)

    wav, measured = await asyncio.to_thread(render)
    after = snapshot()
    preempted = int(after.get("priority") or 0) >= 40 and after.get("generation") != before.get("generation")
    if preempted:
        measured = {**measured, "fallback": "preempted", "tts_ms": measured.get("tts_ms")}
        _log_speak(event_id, measured)
        raise HTTPException(status_code=409, detail="preempted")
    _log_speak(event_id, measured)
    if not wav:
        raise HTTPException(status_code=503, detail="engineer voice did not render")
    if event_id != "speak":
        from telemetry.voice_talkback.audio_bus import note_event_speak_authorized

        owner = str(payload.get("owner") or "browser")
        token = str(payload.get("claim_token") or "")
        await asyncio.to_thread(note_event_speak_authorized, event_id, owner, claim_token=token)
    if _V2_TURN is not None:
        try:
            _V2_TURN.note_answer_audio(event_id)
        except Exception:
            logger.warning("answer audio was not marked ready")
    try:
        from telemetry.engineer_v2.voice_latency import complete_driver_turn

        tts_ms = measured.get("tts_ms") if isinstance(measured, dict) else None
        complete_driver_turn(event_id, tts_ms=tts_ms, playback_start_proxy=False)
    except Exception:
        logger.warning("voice latency row was not written")
    return Response(content=wav, media_type="audio/wav")


def _speak_render(payload: dict[str, Any], event_id: str) -> tuple[float, bool]:
    """Talkback uses the configurable cap and the talkback model. Other callers keep 6 seconds."""
    from telemetry.engineer_v2.voice_orchestrator import render_timeout_s
    from telemetry.live_message_feed import read_live_messages

    kind = str(payload.get("kind") or "")
    priority = payload.get("priority")
    dynamic = bool(payload.get("dynamic"))
    if not kind and event_id and event_id != "speak":
        try:
            feed = read_live_messages()
        except Exception:
            feed = {}
        for row in feed.get("messages") or []:
            if isinstance(row, dict) and row.get("event_id") == event_id:
                kind = str(row.get("kind") or "")
                priority = row.get("priority")
                dynamic = bool(row.get("dynamic"))
                break
    talkback = kind == "talkback"
    if not talkback:
        try:
            talkback = bool(dynamic) and int(priority) == 20
        except (TypeError, ValueError):
            talkback = False
    return render_timeout_s(kind, priority, dynamic), talkback


def _log_speak(event_id: str, measured: dict[str, Any]) -> None:
    from telemetry.engineer_v2.voice_orchestrator import scrub_log_fields
    from telemetry.radio_delivery import log_delivery

    fields = scrub_log_fields(dict(measured or {}))
    state = "failed" if fields.get("fallback") else "completed"
    log_delivery(state, event_id, **fields)


_V2_TURN = None
_V2_TURN_LOCK = threading.Lock()


def _v2_turn():
    """One dialogue for typed questions on this API process."""
    global _V2_TURN
    with _V2_TURN_LOCK:
        if _V2_TURN is None:
            from telemetry.engineer_v2.turn import LiveTurn
            from telemetry.race_brief import read_brief

            def snapshot() -> dict[str, Any]:
                latest = telemetry_state.get_latest()
                return latest if isinstance(latest, dict) else {}

            def brief() -> dict[str, Any]:
                try:
                    payload = read_brief()
                except Exception:
                    return {}
                return payload if isinstance(payload, dict) else {}

            _V2_TURN = LiveTurn(snapshot_provider=snapshot, brief_provider=brief, player=None)
        return _V2_TURN


@app.post("/api/race-engineer/talk")
async def api_race_engineer_talk(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Typed question on the V2 turn path. Playback is a feed ticket for the browser."""
    text = _clean_text(payload.get("text") or payload.get("question"))
    if not text:
        raise HTTPException(status_code=400, detail="text required")

    def run() -> dict[str, Any]:
        from telemetry.engineer_v2.voice_latency import extract_client_timing
        from telemetry.engineer_v2.voice_orchestrator import v2_live_enabled

        turn = _v2_turn()
        if v2_live_enabled():
            turn.announce_intro()
        timing = extract_client_timing(payload)
        result = turn.ask_text(text, client_timing=timing or None)
        body = result.public()
        body["voice"] = "elevenlabs" if result.speak else "text"
        return body

    return await asyncio.to_thread(run)


@app.post("/api/race-engineer/ptt")
async def api_race_engineer_ptt(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Button state for the API arbiter. The talkback process does not publish from here."""
    from telemetry.engineer_v2.voice_orchestrator import v2_live_enabled

    if not v2_live_enabled():
        raise HTTPException(status_code=409, detail="engineer v2 live is off")
    down = bool(payload.get("down"))

    def run() -> dict[str, Any]:
        released = _v2_turn().set_ptt(down)
        return {"down": down, "released": len(released or [])}

    return await asyncio.to_thread(run)


@app.get("/api/race-engineer/prerace")
async def api_prerace() -> dict[str, Any]:
    from telemetry.prerace_strategy import handoff, live_spec, load_snapshot
    from telemetry.session_lifecycle import get_lifecycle

    payload = await asyncio.to_thread(load_snapshot)
    current = payload.get("current") if isinstance(payload.get("current"), dict) else {}
    original = payload.get("original") if isinstance(payload.get("original"), dict) else None
    latest = telemetry_state.get_latest()
    live = live_spec(latest)
    lifecycle = get_lifecycle().view()
    draft = latest.get("prerace_frozen") or latest.get("prerace_draft")
    compared = (
        handoff(current, live, lifecycle=lifecycle)
        if current
        else {"status": "unavailable", "reasons": ["No pre-race plan is stored."], "operational_promoted": False}
    )
    return {
        "original": original,
        "current": current or None,
        "provisional_plan": payload.get("provisional_plan"),
        "provisional_plan_note": payload.get("provisional_plan_note"),
        "game_plans": payload.get("game_plans") or [],
        "evolution": payload.get("evolution") or [],
        "handoff": compared,
        "live": live,
        "lifecycle": lifecycle,
        "formation_draft": draft,
        "operational_promoted": False,
    }


@app.post("/api/race-engineer/prerace/calculate")
async def api_prerace_calculate(payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
    from telemetry.prerace_strategy import build_prerace, save_snapshot
    from telemetry.strategy_model import load_prior
    from telemetry.strategy_planner import fresh_live_spec, offline_spec

    body = payload if isinstance(payload, dict) else {}
    mode = str(body.get("mode") or "live")
    prior = await asyncio.to_thread(load_prior)
    if mode == "offline":
        spec = offline_spec(body)
        if spec.get("error"):
            return {"status": "unavailable", "reason": spec["error"], "operational_promoted": False}
        from telemetry.prerace_strategy import store_provisional_plan
        from telemetry.session_lifecycle import select_provisional_circuit

        selected = select_provisional_circuit(
            spec.get("track_id"),
            source="manual",
            track_name=spec.get("track_name"),
        )
        document = await asyncio.to_thread(build_prerace, spec, prior)
        document["config"] = spec
        document["mode"] = "offline"
        document["lifecycle"] = selected.get("lifecycle")
        document["bound_to_session"] = False
        document["operational_promoted"] = False
        phase = (selected.get("lifecycle") or {}).get("phase")
        if isinstance(document.get("session"), dict):
            document["session"]["identity"] = "provisional" if phase == "pre_race_provisional" else phase
            document["session"]["bound_to_session"] = False
        if document.get("status") in ("ready", "provisional") and selected.get("ok"):
            stored = await asyncio.to_thread(store_provisional_plan, document)
            document["stored"] = stored.get("stored")
            document["overwrote_current"] = stored.get("overwrote_current")
        if phase == "mismatch":
            document["identity"] = "mismatch"
            document["identity_note"] = (
                "The selected circuit does not match the live UDP session. The live session was not overwritten."
            )
        return document
    spec = fresh_live_spec(telemetry_state.get_latest(), _packet_age_s())
    if spec.get("stale"):
        return {
            "status": "unavailable",
            "reason": spec.get("reason") or "The live session is not ready for a strategy draft.",
            "stale": True,
            "operational_promoted": False,
        }
    document = await asyncio.to_thread(build_prerace, spec, prior)
    document["config"] = spec
    document["mode"] = "live"
    if document.get("status") in ("ready", "provisional"):
        stored = await asyncio.to_thread(save_snapshot, document)
        document["original_preserved"] = stored.get("original") is not document
    return document


@app.post("/api/race-engineer/prerace/game")
async def api_prerace_game(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    from telemetry.prerace_strategy import add_game_plan

    result = await asyncio.to_thread(add_game_plan, payload)
    if not result.get("ok"):
        errors = result.get("errors") or ["invalid game plan"]
        detail = errors[0] if isinstance(errors, list) and errors else str(errors)
        raise HTTPException(status_code=400, detail=detail)
    return result


def _packet_age_s() -> Optional[float]:
    status = udp_listener.get_status()
    stamp = status.get("last_received_at") if isinstance(status, dict) else None
    if stamp in (None, ""):
        return None
    try:
        return time.time() - float(stamp)
    except (TypeError, ValueError):
        return None


@app.get("/api/race-engineer/prerace/catalog")
async def api_prerace_catalog() -> dict[str, Any]:
    from telemetry.strategy_model import load_prior
    from telemetry.strategy_planner import circuit_catalog
    from telemetry.strategy_sim import PIT_LOSS_MS

    prior = await asyncio.to_thread(load_prior)
    return {
        "circuits": circuit_catalog(prior),
        "assumed_weekend": {"soft": 16, "medium": 17, "hard": 18, "source": "assumed_c5_c4_c3"},
        "weather": "dry_green_flag",
        "wet_supported": True,
        "intermediate_supported": True,
        "default_pit_loss_ms": PIT_LOSS_MS,
        "time_basis_note": "Without a measured pace anchor the result is a strategy-cost difference, not a race clock.",
    }


@app.get("/api/race-engineer/prerace/live")
async def api_prerace_live() -> dict[str, Any]:
    from telemetry.race_brief import read_brief
    from telemetry.strategy_planner import fresh_live_spec

    live = fresh_live_spec(telemetry_state.get_latest(), _packet_age_s())
    brief = read_brief()
    strategy = brief.get("strategy") if isinstance(brief.get("strategy"), dict) else {}
    return {
        "live": live,
        "operational": {
            "plan": strategy.get("plan"),
            "stops": strategy.get("stops"),
            "available": bool(strategy.get("available")),
            "promoted_multistop": False,
            "note": "Phase 5 chooses the pit call. A saved or four-stop plan is not that call.",
        },
    }


@app.post("/api/race-engineer/prerace/evaluate")
async def api_prerace_evaluate(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    from telemetry.strategy_planner import evaluate_plan

    optimized = payload.get("optimized") if isinstance(payload.get("optimized"), dict) else {}
    try:
        stops = [(int(row["lap"]), int(row["compound"])) for row in payload.get("stops") or []]
        reference = None
        if isinstance(payload.get("reference"), list):
            reference = [(int(row["lap"]), int(row["compound"])) for row in payload["reference"]]
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Each stop needs a lap and a compound code.") from exc
    result = evaluate_plan(optimized, stops, reference=reference)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=(result.get("errors") or ["invalid plan"])[0])
    return result


@app.get("/api/race-engineer/prerace/library")
async def api_prerace_library() -> dict[str, Any]:
    from telemetry.strategy_planner import list_strategies

    return {"strategies": await asyncio.to_thread(list_strategies)}


@app.get("/api/race-engineer/prerace/library/{strategy_id}")
async def api_prerace_library_get(strategy_id: str) -> dict[str, Any]:
    from telemetry.strategy_planner import get_strategy

    item = await asyncio.to_thread(get_strategy, strategy_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Strategy not found.")
    return item


@app.post("/api/race-engineer/prerace/library")
async def api_prerace_library_save(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    from telemetry.strategy_planner import save_strategy

    result = await asyncio.to_thread(save_strategy, payload)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "Could not save.")
    return result


@app.post("/api/race-engineer/prerace/library/{strategy_id}/rename")
async def api_prerace_library_rename(strategy_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    from telemetry.strategy_planner import rename_strategy

    result = await asyncio.to_thread(rename_strategy, strategy_id, str(payload.get("name") or ""))
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("error") or "Strategy not found.")
    return result


@app.post("/api/race-engineer/prerace/library/{strategy_id}/copy")
async def api_prerace_library_copy(strategy_id: str) -> dict[str, Any]:
    from telemetry.strategy_planner import copy_strategy

    result = await asyncio.to_thread(copy_strategy, strategy_id)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("error") or "Strategy not found.")
    return result


@app.delete("/api/race-engineer/prerace/library/{strategy_id}")
async def api_prerace_library_delete(strategy_id: str) -> dict[str, Any]:
    from telemetry.strategy_planner import delete_strategy

    result = await asyncio.to_thread(delete_strategy, strategy_id)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("error") or "Strategy not found.")
    return result


@app.post("/api/race-engineer/prerace/library/{strategy_id}/recalculate")
async def api_prerace_library_recalculate(strategy_id: str) -> dict[str, Any]:
    from telemetry.strategy_model import load_prior
    from telemetry.strategy_planner import recalculate_strategy

    prior = await asyncio.to_thread(load_prior)
    result = await asyncio.to_thread(recalculate_strategy, strategy_id, prior)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("error") or "Strategy not found.")
    return result


@app.post("/api/race-engineer/prerace/compatibility")
async def api_prerace_compatibility(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    from telemetry.session_lifecycle import get_lifecycle
    from telemetry.strategy_planner import compatibility, fresh_live_spec

    live = fresh_live_spec(telemetry_state.get_latest(), _packet_age_s())
    return compatibility(
        payload.get("strategy") if isinstance(payload.get("strategy"), dict) else payload,
        live,
        provisional=get_lifecycle().view(),
    )


@app.get("/api/race-engineer/session")
async def api_session_lifecycle() -> dict[str, Any]:
    """Current pre-race / live identity. Idle until a circuit is chosen or UDP names one."""
    from telemetry.session_lifecycle import get_lifecycle

    return get_lifecycle().view()


@app.post("/api/race-engineer/session/provisional")
async def api_session_provisional(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Select a circuit before UDP, or adopt a saved snapshot/strategy that already names one."""
    from telemetry.session_lifecycle import adopt_saved_snapshot, select_provisional_circuit

    source = str(payload.get("source") or "manual")
    if source == "saved_snapshot":
        from telemetry.prerace_strategy import load_snapshot

        document = payload.get("snapshot") if isinstance(payload.get("snapshot"), dict) else None
        if document is None:
            document = await asyncio.to_thread(load_snapshot)
        result = adopt_saved_snapshot(document)
    elif source == "saved_strategy":
        from telemetry.strategy_planner import get_strategy

        item = await asyncio.to_thread(get_strategy, str(payload.get("strategy_id") or ""))
        if item is None:
            raise HTTPException(status_code=404, detail="Strategy not found.")
        config = item.get("config") if isinstance(item.get("config"), dict) else {}
        result = select_provisional_circuit(
            config.get("track_id"),
            source="saved_strategy",
            track_name=config.get("track_name"),
            strategy_id=item.get("id"),
        )
    else:
        result = select_provisional_circuit(
            payload.get("track_id"),
            source="manual",
            track_name=payload.get("track_name"),
        )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "No circuit was assumed.")
    return result


@app.post("/api/race-engineer/session/clear")
async def api_session_clear() -> dict[str, Any]:
    from telemetry.session_lifecycle import get_lifecycle

    return get_lifecycle().clear_provisional()


@app.post("/api/race-engineer/session/interrupted")
async def api_session_interrupted(payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
    """Record that the live session stopped without a final classification. Does not invent a circuit."""
    from telemetry.session_lifecycle import note_race_interrupted

    body = payload if isinstance(payload, dict) else {}
    return note_race_interrupted(reason=str(body.get("reason") or "interrupted"))


@app.get("/api/race-engineer/health")
async def api_race_engineer_health() -> dict[str, Any]:
    def run() -> dict[str, Any]:
        from telemetry.live_message_feed import read_live_messages
        from telemetry.race_brief import read_brief
        from telemetry.voice_talkback.audio_bus import snapshot
        from telemetry.voice_talkback.client import talkback_request
        from telemetry.voice_talkback.versioning import load_conversation_version

        brief = read_brief()
        strategy = brief.get("strategy") if isinstance(brief.get("strategy"), dict) else {}
        messages = [row for row in (read_live_messages().get("messages") or []) if isinstance(row, dict)]
        automatic = [row for row in messages if row.get("source") in (None, "automatic") and row.get("kind") != "talkback"]
        talk = [row for row in messages if row.get("kind") == "talkback" or row.get("source") in ("typed", "voice")]
        code, voice = talkback_request("GET", "/status", None, 0.3)
        udp = udp_listener.get_status()
        latest = telemetry_state.get_latest()
        from telemetry.engineer_v2.voice_orchestrator import credential_status

        flags = credential_status()
        return {
            "udp_listening": bool(udp.get("listening")) if isinstance(udp, dict) else False,
            "udp_packet_count": udp.get("packet_count") if isinstance(udp, dict) else None,
            "udp_bind_error": udp.get("bind_error") if isinstance(udp, dict) else None,
            "game_data_live": int((latest or {}).get("session_uid") or 0) != 0,
            "strategy_available": bool(strategy.get("available")),
            "strategy_plan": strategy.get("plan"),
            "talkback": "online" if code == 200 and isinstance(voice, dict) and voice.get("service") == "online" else "offline",
            "conversation_version": voice.get("conversation_version") if isinstance(voice, dict) and voice.get("conversation_version") else load_conversation_version(),
            "openai_configured": flags["openai_key_configured"],
            "elevenlabs_configured": flags["elevenlabs_key_configured"] and flags["voice_id_configured"],
            "openai_key_configured": flags["openai_key_configured"],
            "elevenlabs_key_configured": flags["elevenlabs_key_configured"],
            "voice_id_configured": flags["voice_id_configured"],
            "engineer_v2_live": flags["engineer_v2_live"],
            "audio_owner": snapshot(),
            "last_automatic_utc": automatic[-1].get("emitted_utc") if automatic else None,
            "last_automatic_playback": automatic[-1].get("playback") if automatic else None,
            "last_talkback_utc": talk[-1].get("emitted_utc") if talk else None,
            "last_talkback_playback": talk[-1].get("playback") if talk else None,
            "note": "A running Python process is not treated as proof that radio playback is healthy.",
        }

    return await asyncio.to_thread(run)


def _last_talkback_event() -> dict[str, Any] | None:
    path = _BACKEND_DIR / "logs" / "voice_talkback" / "events.jsonl"
    if not path.is_file():
        return None
    try:
        tail = path.read_bytes()[-24000:]
    except OSError:
        return None
    for line in reversed(tail.splitlines()):
        if not line.strip():
            continue
        try:
            payload = json.loads(line.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            return payload
    return None


@app.get("/api/race-engineer/live-status")
async def api_race_engineer_live_status() -> dict[str, Any]:
    """Read-only snapshot for the profile page. It does not score a lap."""

    def run() -> dict[str, Any]:
        from telemetry.race_brief import read_brief
        from telemetry.voice_talkback.client import talkback_request
        from telemetry.voice_talkback.versioning import load_conversation_version

        brief = read_brief()
        strategy = brief.get("strategy") if isinstance(brief.get("strategy"), dict) else {}
        window = strategy.get("pit_window") if isinstance(strategy.get("pit_window"), dict) else {}
        basis = strategy.get("cost_basis") if isinstance(strategy.get("cost_basis"), dict) else {}
        track = brief.get("track") if isinstance(brief.get("track"), dict) else {}
        last = _last_talkback_event() or {}
        counter = last.get("counterfactual") if isinstance(last.get("counterfactual"), dict) else {}
        voice_status, voice = talkback_request("GET", "/status", None, 0.3)
        audio = voice.get("audio") if isinstance(voice, dict) else {}
        return {
            "session_uid": brief.get("session_uid"),
            "circuit": track.get("name") or track.get("track_name"),
            "total_laps": strategy.get("total_laps") or basis.get("total_laps"),
            "current_lap": brief.get("live_lap"),
            "completed_lap": brief.get("lap"),
            "tyre": strategy.get("recommended_tyre"),
            "tyre_age": (brief.get("tyres") or {}).get("age") if isinstance(brief.get("tyres"), dict) else None,
            "pit_lap": strategy.get("target_lap"),
            "pit_window": window or None,
            "plan": strategy.get("plan"),
            "fresh": bool(strategy.get("available")),
            "model_version": basis.get("model_version"),
            "candidate_lap": counter.get("requested_lap"),
            "delta_s": counter.get("delta_s"),
            "evaluator_status": counter.get("status"),
            "last_question": last.get("driver") or last.get("transcript"),
            "last_answer": last.get("text"),
            "fallback": last.get("fallback"),
            "fallback_reason": last.get("reason"),
            "voice": "online" if voice_status == 200 and isinstance(voice, dict) and voice.get("service") == "online" else "offline",
            "conversation_version": voice.get("conversation_version") if isinstance(voice, dict) and voice.get("conversation_version") else load_conversation_version(),
            "mic_state": voice.get("mic_state") if isinstance(voice, dict) else None,
            "audio_owner": audio.get("owner") if isinstance(audio, dict) else None,
        }

    return await asyncio.to_thread(run)


@app.post("/api/race-engineer/realtime/connect")
async def api_race_engineer_realtime(request: Request) -> Response:
    """Browser SDP offer in, SDP answer out. The API key stays in Backend/.env."""
    from telemetry.engineer_v2.voice_orchestrator import realtime_disabled

    blocked = realtime_disabled()
    if blocked is not None:
        status, detail = blocked
        raise HTTPException(status_code=status, detail=detail)
    raw = (await request.body()).decode("utf-8", errors="replace")
    sdp = raw
    if raw.lstrip().startswith("{"):
        try:
            body = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail="SDP offer required") from exc
        sdp = str(body.get("sdp") or "") if isinstance(body, dict) else ""
    try:
        answer = await asyncio.to_thread(connect_realtime, sdp)
    except RadioVoiceError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc
    return Response(content=answer, media_type="application/sdp")


@app.post("/api/db/test-insert")
async def api_db_test_insert() -> dict[str, Any]:
    """Insert one dummy row per telemetry table (identifiable session_uid for cleanup)."""

    def run() -> dict[str, Any]:
        ok, message, inserted = insert_test_rows()
        return {"ok": ok, "message": message, "tables": inserted}

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("DB test insert failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/sessions")
async def analytics_list_sessions(limit: int = 50) -> dict[str, Any]:
    """Distinct telemetry sessions (from Timescale session / driver_input) for analytics UI."""

    def run() -> list[dict[str, Any]]:
        return list_sessions(limit=limit)

    try:
        sessions = await asyncio.to_thread(run)
        return {"sessions": sessions}
    except Exception as exc:
        logger.exception("List sessions failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.delete("/sessions/{session_uid}")
async def analytics_delete_session(session_uid: str) -> dict[str, Any]:
    """Delete one stored session and every telemetry row attached to it."""
    uid = _parse_session_uid(session_uid)

    def run() -> dict[str, Any] | None:
        return delete_session(uid)

    try:
        result = await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("Delete session failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return result


def _parse_session_uid(session_uid: str) -> int:
    try:
        # Accept both unsigned F1 wire form and signed BIGINT storage form.
        return session_uid_to_pg(int(session_uid.strip(), 10))
    except ValueError as e:
        raise HTTPException(status_code=400, detail="Invalid session_uid") from e


@app.get("/session/{session_uid}/driver-inputs")
async def session_driver_inputs(
    session_uid: str,
    vehicle_idx: int = Query(
        -1,
        ge=-1,
        le=23,
        description="Car index; -1 = auto (most samples in driver_inputs for this session).",
    ),
    max_points: int = 8000,
    t_min: float | None = Query(None, description="Inclusive session_time lower bound, seconds."),
    t_max: float | None = Query(None, description="Inclusive session_time upper bound, seconds."),
) -> dict[str, Any]:
    uid = _parse_session_uid(session_uid)
    if t_min is not None and t_max is not None and t_min > t_max:
        raise HTTPException(status_code=400, detail="t_min is after t_max")

    def run() -> dict[str, Any]:
        return get_driver_inputs(uid, vehicle_idx, max_points, t_min, t_max)

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("driver-inputs failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/session/{session_uid}/tyre-data")
async def session_tyre_data(
    session_uid: str,
    vehicle_idx: int = Query(-1, ge=-1, le=23),
    max_points: int = 8000,
) -> dict[str, Any]:
    uid = _parse_session_uid(session_uid)

    def run() -> dict[str, Any]:
        return get_tyre_data(uid, vehicle_idx, max_points)

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("tyre-data failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/session/{session_uid}/strategy-data")
async def session_strategy_data(
    session_uid: str,
    vehicle_idx: int = Query(-1, ge=-1, le=23),
    max_points: int = 8000,
) -> dict[str, Any]:
    uid = _parse_session_uid(session_uid)

    def run() -> dict[str, Any]:
        return get_strategy_data(uid, vehicle_idx, max_points)

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("strategy-data failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/session/{session_uid}/race-state")
async def session_race_state(
    session_uid: str,
    vehicle_idx: int = Query(-1, ge=-1, le=23),
    max_points: int = 8000,
) -> dict[str, Any]:
    uid = _parse_session_uid(session_uid)

    def run() -> dict[str, Any]:
        return get_race_state(uid, vehicle_idx, max_points)

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("race-state failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/session/{session_uid}/race-events")
async def session_race_events(
    session_uid: str,
    vehicle_idx: int = Query(-1, ge=-1, le=23),
) -> dict[str, Any]:
    uid = _parse_session_uid(session_uid)

    def run() -> dict[str, Any]:
        return get_race_events(uid, vehicle_idx)

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("race-events failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/session/{session_uid}/car-motion")
async def session_car_motion(
    session_uid: str,
    vehicle_idx: int = Query(-1, ge=-1, le=23),
    max_points: int = 12000,
) -> dict[str, Any]:
    uid = _parse_session_uid(session_uid)

    def run() -> dict[str, Any]:
        return get_car_motion(uid, vehicle_idx, max_points)

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("car-motion failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/session/{session_uid}/summary")
async def session_summary(
    session_uid: str,
    vehicle_idx: int = Query(-1, ge=-1, le=23),
) -> dict[str, Any]:
    uid = _parse_session_uid(session_uid)

    def run() -> dict[str, Any]:
        return compute_summary(uid, vehicle_idx)

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("summary failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/session/{session_uid}/meta")
async def session_meta(session_uid: str) -> dict[str, Any]:
    uid = _parse_session_uid(session_uid)

    def run() -> dict[str, Any]:
        return get_session_header_meta(uid)

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("meta failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/session/{session_uid}/ml-readiness")
async def session_ml_readiness(
    session_uid: str,
    vehicle_idx: int = Query(-1, ge=-1, le=23),
) -> dict[str, Any]:
    """Per-session checks: is the stored telemetry usable for lap-level models?"""
    uid = _parse_session_uid(session_uid)

    def run() -> dict[str, Any]:
        return compute_session_ml_readiness(uid, vehicle_idx)

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("ml-readiness failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/ml-readiness")
async def corpus_ml_readiness(limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    """Corpus coverage across stored sessions (tracks, laps, compounds, pits)."""

    def run() -> dict[str, Any]:
        return compute_corpus_ml_readiness(limit=limit)

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("corpus ml-readiness failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/profile")
async def api_profile() -> dict[str, Any]:
    """Current Driver DNA profile, or available=false if it has not been generated."""

    def run() -> dict[str, Any]:
        return load_profile()

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("profile load failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/profile/races")
async def api_profile_races() -> dict[str, Any]:
    """Real F1 26 races that can be used for Driver DNA. Synthetic sessions are never eligible."""

    def run() -> dict[str, Any]:
        races = list_eligible_races()
        return {"races": races, "min_races": 5, "max_races": 7}

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("profile races failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/profile/generate")
async def api_profile_generate(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Recalculate Driver DNA from 5–7 real session UIDs. Writes local JSON only."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="body must be a JSON object")
    uids = payload.get("session_uids")
    name = payload.get("driver_display_name")
    if not isinstance(uids, list):
        raise HTTPException(status_code=400, detail="session_uids must be a list of 5 to 7 real races")
    if name is not None and not isinstance(name, str):
        raise HTTPException(status_code=400, detail="driver_display_name must be a string")

    def run() -> dict[str, Any]:
        return generate_and_write(uids, driver_display_name=name.strip() if name else None)

    try:
        return await asyncio.to_thread(run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("profile generate failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/profile/methodology")
async def api_profile_methodology() -> dict[str, Any]:
    """Score scales and archetype rules for the Profile page."""
    return public_methodology()


@app.get("/api/profile/preferences")
async def api_profile_preferences() -> dict[str, Any]:
    def run() -> dict[str, Any]:
        return load_preferences()

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("preferences load failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.put("/api/profile/preferences")
async def api_profile_preferences_put(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="body must be a JSON object")

    def run() -> dict[str, Any]:
        return save_preferences(payload)

    try:
        saved = await asyncio.to_thread(run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("preferences save failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if "radio_ptt" in payload:
        _status, body = await asyncio.to_thread(talkback_request, "POST", "/reload", {})
        saved = dict(saved)
        saved["talkback_applied"] = bool(body.get("applied")) if _status == 200 else False
        saved["talkback_pending"] = bool(body.get("pending")) if _status == 200 else False
    return saved


def _radio_guard(request: Request) -> None:
    host = request.client.host if request.client else ""
    try:
        assert_local(host, request.headers.get("origin"))
    except LocalOnly as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.get("/api/talkback/status")
async def api_talkback_status(request: Request) -> dict[str, Any]:
    _radio_guard(request)
    status, body = await asyncio.to_thread(talkback_request, "GET", "/status")
    if status != 200:
        return {
            "service": "offline",
            "detail": "The voice-talkback process is not running.",
            "mic_state": "closed",
            "devices": [],
        }
    return body


@app.get("/api/talkback/devices")
async def api_talkback_devices(request: Request) -> dict[str, Any]:
    _radio_guard(request)
    status, body = await asyncio.to_thread(talkback_request, "GET", "/devices")
    if status != 200:
        return {"service": "offline", "devices": [], "detail": "The voice-talkback process is not running."}
    return body


@app.post("/api/talkback/register/start")
async def api_talkback_register_start(request: Request, payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
    _radio_guard(request)
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="body must be a JSON object")
    status, body = await asyncio.to_thread(talkback_request, "POST", "/register/start", payload or {})
    if status == 0:
        raise HTTPException(status_code=503, detail="The voice-talkback process is not running.")
    if status >= 400:
        raise HTTPException(status_code=status, detail=body.get("error") or "registration failed")
    return body


@app.get("/api/talkback/register")
async def api_talkback_register(request: Request) -> dict[str, Any]:
    _radio_guard(request)
    status, body = await asyncio.to_thread(talkback_request, "GET", "/register")
    if status != 200:
        return {"state": "idle", "service": "offline", "error": "service_offline"}
    return body


@app.post("/api/talkback/register/cancel")
async def api_talkback_register_cancel(request: Request) -> dict[str, Any]:
    _radio_guard(request)
    status, body = await asyncio.to_thread(talkback_request, "POST", "/register/cancel", {})
    if status == 0:
        raise HTTPException(status_code=503, detail="The voice-talkback process is not running.")
    return body


@app.post("/api/talkback/register/finish")
async def api_talkback_register_finish(request: Request) -> dict[str, Any]:
    _radio_guard(request)
    status, body = await asyncio.to_thread(talkback_request, "POST", "/register/finish", {})
    if status == 0:
        raise HTTPException(status_code=503, detail="The voice-talkback process is not running.")
    return body


@app.post("/api/talkback/preview")
async def api_talkback_preview(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _radio_guard(request)
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="body must be a JSON object")
    status, body = await asyncio.to_thread(talkback_request, "POST", "/preview", payload, 15)
    if status == 0:
        raise HTTPException(status_code=503, detail="The voice-talkback process is not running.")
    if status >= 400:
        raise HTTPException(status_code=status, detail=body.get("error") or "preview failed")
    return body


@app.post("/api/profile/models/calibrate")
async def api_profile_models_calibrate(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Calibrate a versioned Personalized Driver Model from 5–7 real races. Local files only."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="body must be a JSON object")
    uids = payload.get("session_uids")
    label = payload.get("label")
    if not isinstance(uids, list):
        raise HTTPException(status_code=400, detail="session_uids must be a list of 5 to 7 real races")
    if label is not None and not isinstance(label, str):
        raise HTTPException(status_code=400, detail="label must be a string")

    def run() -> dict[str, Any]:
        return calibrate_driver_model(uids, label=label.strip() if label else None)

    try:
        return await asyncio.to_thread(run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("driver model calibrate failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/profile/models")
async def api_profile_models() -> dict[str, Any]:
    def run() -> dict[str, Any]:
        return list_models()

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("driver model list failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/profile/models/selected")
async def api_profile_models_selected() -> dict[str, Any]:
    def run() -> dict[str, Any]:
        return selected_status()

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("driver model selected failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/profile/models/active")
async def api_profile_models_active() -> dict[str, Any]:
    return activation_status()


@app.post("/api/profile/models/deactivate")
async def api_profile_models_deactivate() -> dict[str, Any]:
    def run() -> dict[str, Any]:
        return deselect_model()

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("driver model deactivate failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/profile/models/{model_id}/validation")
async def api_profile_models_validation(model_id: str) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        doc = get_model(model_id)
        return {
            "model_id": doc.get("model_id"),
            "quality": doc.get("quality"),
            "parameters": doc.get("parameters"),
            "n_races": doc.get("n_races"),
            "session_uids": doc.get("session_uids"),
            "data_fingerprint": doc.get("data_fingerprint"),
            "activation": doc.get("activation"),
            "validation_status": (doc.get("quality") or {}).get("validation_status"),
            "production_ready": False,
        }

    try:
        return await asyncio.to_thread(run)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("driver model validation failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/profile/models/{model_id}")
async def api_profile_models_get(model_id: str) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        return get_model(model_id)

    try:
        return await asyncio.to_thread(run)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("driver model get failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/profile/models/{model_id}/select")
async def api_profile_models_select(model_id: str) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        return select_model(model_id)

    try:
        return await asyncio.to_thread(run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("driver model select failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/profile/models/{model_id}/activate")
async def api_profile_models_activate(model_id: str) -> dict[str, Any]:
    return refuse_activation(model_id)


@app.get("/api/profile/models/{model_id}/compare")
async def api_profile_models_compare(model_id: str, other: str = Query(..., min_length=4)) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        return compare_models([model_id, other])

    try:
        return await asyncio.to_thread(run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("driver model compare failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/profile/models/{model_id}/trace")
async def api_profile_models_trace(
    model_id: str,
    session_uid: str = Query(...),
    every: int = Query(5, ge=1, le=20),
) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        uid = parse_session_uid(session_uid)
        prior, doc = load_model_prior(model_id)
        if doc.get("kind") != "real":
            raise ValueError("synthetic models cannot be traced on the real API")
        snaps = load_snaps_for_uids([uid])
        if not snaps:
            raise ValueError(f"no telemetry for session {session_uid}")
        traces = traces_for_race(
            snaps,
            prior,
            model_id=model_id,
            prior_source="personalized_driver_model",
            every=every,
        )
        return {
            "model_id": model_id,
            "session_uid": session_uid,
            "n": len(traces),
            "traces": traces,
            "live_strategy_affected": False,
        }

    try:
        return await asyncio.to_thread(run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("driver model trace failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/db/test-delete")
async def api_db_test_delete() -> dict[str, Any]:
    """Remove all rows created for the UI DB test (same session_uid)."""

    def run() -> dict[str, Any]:
        ok, message, counts = delete_test_rows()
        return {"ok": ok, "message": message, "deleted_per_table": counts}

    try:
        return await asyncio.to_thread(run)
    except Exception as exc:
        logger.exception("DB test delete failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


def _slugify_track_name(name: str) -> str:
    return name.lower().replace(" ", "_").replace("(", "").replace(")", "")


def _track_map_config_path(track_slug: str) -> Path:
    return TRACK_MAP_CONFIGS_DIR / f"{track_slug}.json"


def _resolve_track_image_path(track_slug: str, image_file: str | None = None) -> Path | None:
    slug = track_slug.lower()
    title = slug.replace("_", " ").title().replace(" ", "")
    names = [image_file] if image_file else []
    names += [
        f"{slug}.webp",
        f"{slug}.png",
        f"{slug.title()}.webp",
        f"{slug.title()}.png",
        f"{title}.webp",
        f"{title}.png",
    ]
    for directory in TRACK_IMAGE_DIRS:
        for name in names:
            candidate = directory / name
            if candidate.is_file():
                return candidate
    return None


@app.get("/assets/track/imola")
async def get_imola_track_asset() -> FileResponse:
    track_image = TRACK_IMAGES_DIR / "Imola layout.png"
    return FileResponse(track_image)


@app.get("/track-image/{track_slug}")
async def get_track_image(track_slug: str) -> FileResponse:
    slug = _slugify_track_name(track_slug)
    config_path = _track_map_config_path(slug)
    image_file: str | None = None
    if config_path.is_file():
        config = json.loads(config_path.read_text(encoding="utf-8"))
        image_file = str(config.get("image_file") or "").strip() or None

    image_path = _resolve_track_image_path(slug, image_file)
    if image_path is None:
        raise HTTPException(status_code=404, detail="Track image not found")
    return FileResponse(image_path)


@app.get("/track-map-configs")
async def list_track_map_configs() -> dict[str, Any]:
    TRACK_MAP_CONFIGS_DIR.mkdir(parents=True, exist_ok=True)
    tracks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in sorted(TRACK_MAP_CONFIGS_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        slug = str(data.get("track_slug") or path.stem)
        seen.add(slug)
        tracks.append(
            {
                "track_slug": slug,
                "track_name": str(data.get("track_name") or slug),
                "demo_lap_time_ms": int(data.get("demo_lap_time_ms") or 90000),
                "calibrated": bool(data.get("calibrated")),
                "track_length_m": float(data.get("track_length_m") or 0) or None,
            }
        )
    for path in sorted(TRACK_MODELS_DIR.glob("*.json")):
        slug = path.stem
        if slug in seen:
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        tracks.append(
            {
                "track_slug": slug,
                "track_name": str(data.get("track_name") or slug),
                "demo_lap_time_ms": 90000,
                "calibrated": False,
                "track_length_m": float(data.get("track_length_m") or 0) or None,
            }
        )
    return {"tracks": tracks}


@app.get("/track-map-config/{track_slug}")
async def get_track_map_config(track_slug: str) -> dict[str, Any]:
    slug = _slugify_track_name(track_slug)
    path = _track_map_config_path(slug)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Track map config not found")
    config = json.loads(path.read_text(encoding="utf-8"))
    image_path = _resolve_track_image_path(slug, str(config.get("image_file") or "").strip() or None)
    if image_path is not None:
        config["image_url"] = f"/track-image/{slug}"
        config["image_file"] = image_path.name
    return config


@app.put("/track-map-config/{track_slug}")
async def save_track_map_config(track_slug: str, body: dict[str, Any]) -> dict[str, Any]:
    slug = _slugify_track_name(track_slug)
    if not slug:
        raise HTTPException(status_code=400, detail="Invalid track slug")

    TRACK_MAP_CONFIGS_DIR.mkdir(parents=True, exist_ok=True)
    payload = dict(body)
    payload["track_slug"] = slug
    path = _track_map_config_path(slug)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return {"ok": True, "track_slug": slug, "path": str(path)}


@app.post("/track-model/capture/start")
async def start_track_capture() -> dict[str, Any]:
    telemetry_state.start_capture()
    return {"ok": True, "message": "Track model capture started"}


@app.get("/track-model/capture/status")
async def capture_status() -> dict[str, Any]:
    return telemetry_state.get_capture_status()


@app.post("/track-model/capture/stop")
async def stop_track_capture() -> dict[str, Any]:
    samples = telemetry_state.stop_capture()
    latest = telemetry_state.get_latest()
    session = latest.get("session", {})
    track_map = latest.get("track_map", {})
    track_name = str(session.get("track_name", "unknown")).strip() or "unknown"
    track_id = int(session.get("track_id", -1))
    track_length_m = float(session.get("track_length_m", 0) or 0)

    if not samples:
        return {"ok": False, "message": "No samples captured"}

    # Prefer sequential map points (already ordered by drive path) to avoid spider-web crossings.
    seq_points = track_map.get("points", []) if isinstance(track_map, dict) else []
    points: list[dict[str, float]] = []
    best_lap_num = 0
    lap_samples: list[dict[str, float]] = []
    if isinstance(seq_points, list) and len(seq_points) > 120:
        stride = max(1, len(seq_points) // 600)
        simplified = seq_points[::stride]
        if len(simplified) > 2:
            cum_dist = [0.0]
            total = 0.0
            for i in range(1, len(simplified)):
                ax = float(simplified[i - 1]["x"])
                az = float(simplified[i - 1]["z"])
                bx = float(simplified[i]["x"])
                bz = float(simplified[i]["z"])
                seg = math.hypot(bx - ax, bz - az)
                total += seg
                cum_dist.append(total)
            if total > 0:
                points = [
                    {
                        "progress": round(cum_dist[i] / total, 6),
                        "x": round(float(p["x"]), 4),
                        "z": round(float(p["z"]), 4),
                    }
                    for i, p in enumerate(simplified)
                ]

    # Fallback: build from captured samples if sequential map unavailable.
    if not points:
        # Use the densest single lap to avoid spider-web crossings from mixed laps.
        lap_counts: dict[int, int] = {}
        for sample in samples:
            lap_num = int(sample.get("lap_num", 0))
            if lap_num <= 0:
                continue
            lap_counts[lap_num] = lap_counts.get(lap_num, 0) + 1

        if lap_counts:
            best_lap_num = max(lap_counts, key=lap_counts.get)
            lap_samples = [s for s in samples if int(s.get("lap_num", 0)) == best_lap_num]
        else:
            best_lap_num = 0
            lap_samples = samples

        if len(lap_samples) < 50:
            return {"ok": False, "message": "Not enough samples in a single lap"}

        # Bin by progress and average coordinates for a clean ordered centerline.
        bin_count = 600
        bins: list[list[dict[str, float]]] = [[] for _ in range(bin_count)]
        for sample in lap_samples:
            progress = float(sample.get("progress", 0.0))
            x = float(sample.get("x", 0.0))
            z = float(sample.get("z", 0.0))
            if not (math.isfinite(progress) and math.isfinite(x) and math.isfinite(z)):
                continue
            if progress < 0.0 or progress > 1.0:
                continue
            idx = min(bin_count - 1, max(0, int(progress * (bin_count - 1))))
            bins[idx].append({"progress": progress, "x": x, "z": z})

        for idx, bucket in enumerate(bins):
            if not bucket:
                continue
            avg_x = sum(float(s["x"]) for s in bucket) / len(bucket)
            avg_z = sum(float(s["z"]) for s in bucket) / len(bucket)
            points.append(
                {
                    "progress": idx / (bin_count - 1),
                    "x": round(avg_x, 4),
                    "z": round(avg_z, 4),
                }
            )

        if len(points) < 100:
            return {"ok": False, "message": "Model too sparse after cleanup"}

    slug = track_name.lower().replace(" ", "_").replace("(", "").replace(")", "")
    TRACK_MODELS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = TRACK_MODELS_DIR / f"{slug}.json"

    model = {
        "track_name": track_name,
        "track_id": track_id,
        "track_length_m": track_length_m,
        "sample_count": len(samples),
        "selected_lap_num": best_lap_num,
        "selected_lap_sample_count": len(lap_samples),
        "points": points,
    }
    out_path.write_text(json.dumps(model, indent=2), encoding="utf-8")

    return {
        "ok": True,
        "message": "Track model saved",
        "path": str(out_path),
        "track_name": track_name,
        "track_id": track_id,
        "sample_count": len(samples),
        "points_saved": len(points),
    }


@app.get("/track-model/{track_slug}")
async def get_track_model(track_slug: str) -> dict[str, Any]:
    path = TRACK_MODELS_DIR / f"{track_slug}.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Track model not found")
    return json.loads(path.read_text(encoding="utf-8"))


@app.websocket("/ws")
async def ws_telemetry(websocket: WebSocket) -> None:
    await websocket.accept()
    client = f"{websocket.client.host}:{websocket.client.port}" if websocket.client else "unknown"
    logger.info("WebSocket client connected: %s", client)

    try:
        while True:
            payload = telemetry_state.get_latest()
            await websocket.send_text(json.dumps(payload))
            await asyncio.sleep(0.1)
    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected: %s", client)
