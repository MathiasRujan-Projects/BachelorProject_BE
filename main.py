from __future__ import annotations

import asyncio
import json
import logging
import math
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
from telemetry.parser import session_uid_to_pg
from telemetry.state import TelemetryState
from telemetry.udp_listener import UdpTelemetryListener

_BACKEND_DIR = Path(__file__).resolve().parent
load_dotenv(_BACKEND_DIR / ".env")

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
udp_listener = UdpTelemetryListener(telemetry_state, port=20777, mysql_sink=mysql_sink, pg_sink=pg_sink)


@app.on_event("startup")
async def on_startup() -> None:
    udp_listener.start()


@app.on_event("shutdown")
async def on_shutdown() -> None:
    udp_listener.stop()
    if mysql_sink is not None:
        mysql_sink.stop()
    if pg_sink is not None:
        pg_sink.stop()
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
    return read_live_messages()


@app.get("/api/race-engineer/brief")
async def api_race_engineer_brief() -> dict[str, Any]:
    """Current call and figures. Updated on quiet laps too, so questions stay fresh."""
    return read_brief()


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _publish_exchange(driver: str, engineer: str, *, kind: str, speak: bool) -> dict[str, Any]:
    brief = read_brief()
    lap = int(brief.get("lap") or 0)
    lines = []
    if driver:
        lines.append({"who": "driver", "text": driver})
    if engineer:
        lines.append({"who": "engineer", "text": engineer})
    publish_live_message(
        lap_number=lap,
        live_lap=int(brief.get("live_lap") or lap),
        text=engineer or driver,
        action=brief.get("action"),
        session_uid=brief.get("session_uid"),
        vehicle_idx=brief.get("vehicle_idx"),
        kind=kind,
        speak=speak,
        importance=int(brief.get("importance") or 0),
        lines=lines,
    )
    feed = read_live_messages()
    messages = feed.get("messages") if isinstance(feed.get("messages"), list) else []
    last = messages[-1] if messages else {}
    return {
        "driver": driver,
        "engineer": engineer,
        "lap": lap,
        "emitted_utc": last.get("emitted_utc") if isinstance(last, dict) else None,
    }


@app.post("/api/race-engineer/ask")
async def api_race_engineer_ask(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Driver question. Answered from the current brief, on a quiet lap the same as a loud one."""
    text = _clean_text(payload.get("text"))
    if not text:
        raise HTTPException(status_code=400, detail="text required")
    try:
        brief = await asyncio.to_thread(append_note, text)
        engineer = await asyncio.to_thread(phrase_reply, text, brief)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _publish_exchange(text, engineer, kind="question", speak=True)


@app.post("/api/race-engineer/exchange")
async def api_race_engineer_exchange(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Record a voice turn that the Realtime session already spoke."""
    driver = _clean_text(payload.get("driver"))
    engineer = _clean_text(payload.get("engineer"))
    if not driver and not engineer:
        raise HTTPException(status_code=400, detail="driver or engineer text required")
    if driver:
        await asyncio.to_thread(append_note, driver)
    return _publish_exchange(driver, engineer, kind="voice", speak=False)


@app.get("/api/radio/status")
async def api_radio_status() -> dict[str, Any]:
    """Whether the recorded ElevenLabs radio can play (no API key involved)."""
    return await asyncio.to_thread(radio_clips().status)


@app.post("/api/radio/render")
async def api_radio_render(payload: dict[str, Any] = Body(...)) -> Response:
    """WAV of recorded radio lines: {"plan": [{"message": "PIT_002"}, {"template": "GAP_AHEAD", "values": {"gap": 2.4}}]}."""
    wav = await asyncio.to_thread(render_radio_wav, payload.get("plan"))
    if wav is None:
        raise HTTPException(status_code=404, detail="recorded radio line not available")
    return Response(content=wav, media_type="audio/wav")


@app.post("/api/race-engineer/realtime/connect")
async def api_race_engineer_realtime(request: Request) -> Response:
    """Browser SDP offer in, SDP answer out. The API key stays in Backend/.env."""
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
        return await asyncio.to_thread(run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("preferences save failed")
        raise HTTPException(status_code=503, detail=str(exc)) from exc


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
