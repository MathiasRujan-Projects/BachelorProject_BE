"""Desktop push-to-talk for the race engineer.

From the Backend directory:

    python -m telemetry.voice_talkback
    python -m telemetry.voice_talkback --discover
    python -m telemetry.voice_talkback --ask "How are my tyres?"
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time

from dotenv import load_dotenv

from telemetry.lap_builder import find_backend_dir
from telemetry.voice_talkback.config import load_config
from telemetry.voice_talkback.devices import discover, listen_for_button
from telemetry.voice_talkback.service import TalkbackService


def _load_env() -> None:
    backend = find_backend_dir()
    load_dotenv(backend / ".env")
    load_dotenv(backend.parent / "ElevenLabs-Radio" / ".env")


def main(argv: list[str] | None = None) -> int:
    _load_env()
    _arm_fault_log()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    parser = argparse.ArgumentParser(description="F1 26 race-engineer push-to-talk")
    parser.add_argument("--discover", action="store_true", help="List microphones and controller buttons")
    parser.add_argument("--listen-button", type=float, default=0.0, help="Seconds to wait for a wheel button press")
    parser.add_argument("--wheel-api", default="", help="winmm or xinput, used with --listen-button")
    parser.add_argument("--wheel-index", type=int, default=-1, help="Controller index from --discover")
    parser.add_argument("--ask", default="", help="Answer one typed question and exit")
    args = parser.parse_args(argv)
    if args.discover:
        print(json.dumps(discover(), indent=2))
        return 0
    if args.listen_button > 0:
        api = args.wheel_api or "winmm"
        index = args.wheel_index
        if index < 0:
            print("Pass --wheel-index from --discover. No button index is assumed.")
            return 2
        found = listen_for_button(api, index, args.listen_button)
        if found is None:
            print("No button press was detected.")
            return 1
        print(f"Button {found}. Set TALKBACK_WHEEL_API={api} TALKBACK_WHEEL_INDEX={index} TALKBACK_WHEEL_BUTTON={found}")
        return 0
    config = load_config()
    if args.ask:
        from telemetry.voice_talkback.arbiter import SilentPlayer
        from telemetry.voice_talkback.stt import UnavailableRecognizer
        from telemetry.voice_talkback.synth import RadioSynthesizer

        service = TalkbackService(
            config,
            recognizer=UnavailableRecognizer("text question"),
            synthesizer=RadioSynthesizer(config.tts_timeout_s, config.tts_model),
            player=SilentPlayer(),
        )
        result = service.ask_text(args.ask)
        print(result.get("text") or "")
        return 0
    from telemetry.voice_talkback.capture import WindowsMicrophone
    from telemetry.voice_talkback.devices import WindowsPoller
    from telemetry.voice_talkback.feedback import FeedbackBank
    from telemetry.voice_talkback.profile_radio import apply_profile
    from telemetry.voice_talkback.stt import build_recognizer
    from telemetry.voice_talkback.synth import RadioSynthesizer

    player = _player()
    config = load_config()
    apply_profile(config)
    service = TalkbackService(
        config,
        recognizer=build_recognizer(
            config.stt,
            config.stt_model,
            config.stt_device,
            config.stt_compute,
            config.stt_min_confidence,
            config.language,
            config.stt_timeout_s,
        ),
        synthesizer=RadioSynthesizer(config.tts_timeout_s, config.tts_model),
        player=player,
        poller=WindowsPoller(config.wheel_api, config.wheel_index if config.wheel_button else None),
        capture=WindowsMicrophone(config.mic_device, config.sample_rate),
        feedback=FeedbackBank(),
        feed_reader=_feed,
        log_path=find_backend_dir() / "logs" / "voice_talkback" / "events.jsonl",
    )
    import os

    from telemetry.voice_talkback.llm_intent import build_interpreter

    port = int(os.getenv("TALKBACK_CONTROL_PORT", "8765") or "8765")
    service.interpreter = build_interpreter()
    service.publish_turns = True
    if player is None:
        from telemetry.voice_talkback.arbiter import WindowsPlayer

        service.cue_player = WindowsPlayer()
    if not service.start(control_port=port):
        logging.getLogger("telemetry.voice_talkback").error(
            "talkback did not start; control port %s is already in use", port
        )
        return 1
    logging.getLogger("telemetry.voice_talkback").info(
        "talkback listening key=%s mode=%s wheel_button=%s wheel=%s feedback=%s/%s style=%s",
        config.ptt_key,
        config.mode,
        config.wheel_button,
        config.wheel_name or config.wheel_api,
        int(config.feedback_open),
        int(config.feedback_close),
        config.resolved_style(),
    )
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        service.stop()
    return 0


def _player():
    import os

    if (os.getenv("F1_ENGINEER_V2_LIVE") or "").strip().lower() in {"1", "true", "yes", "on"}:
        # The browser is the only renderer. This process must not open winsound.
        return None
    from telemetry.voice_talkback.arbiter import WindowsPlayer

    return WindowsPlayer()


def _feed() -> dict:
    from telemetry.live_message_feed import read_live_messages

    return read_live_messages()


def _arm_fault_log() -> None:
    """Keep a native traceback if the talkback process is killed by an access violation."""
    import faulthandler

    path = find_backend_dir() / "logs" / "voice_talkback" / "faulthandler.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(path, "a", encoding="utf-8")
    except OSError:
        faulthandler.enable(all_threads=True)
        return
    faulthandler.enable(handle, all_threads=True)
    # The handle has to stay open for the life of the process.
    globals()["_FAULT_LOG"] = handle


if __name__ == "__main__":
    sys.exit(main())
