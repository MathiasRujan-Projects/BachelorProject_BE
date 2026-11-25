"""API handlers enforce event claims (no TestClient — CI has no httpx2)."""
from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_RADIO_PLANNER", "rules")

import main  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from telemetry.voice_talkback.audio_bus import claim_event  # noqa: E402


class RadioClaimApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.claims = Path(self._tmpdir.name) / "claims.json"
        self._patch = mock.patch("telemetry.voice_talkback.audio_bus.claims_path", return_value=self.claims)
        self._patch.start()

    def tearDown(self) -> None:
        self._patch.stop()
        self._tmpdir.cleanup()

    def test_refused_playback_does_not_update_feed(self) -> None:
        ident = "evt_feed_order"
        with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=100.0):
            claim_event(ident, "logic", "browser", path=self.claims, dynamic_tts=True)
        with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=109.0):
            claim_event(ident, "logic", "talkback", path=self.claims, dynamic_tts=True)
        with mock.patch("telemetry.live_message_feed.update_playback", return_value=True) as feed:
            body = asyncio.run(
                main.api_radio_playback(
                    {"event_id": ident, "playback": "playing", "owner": "browser"},
                )
            )
        self.assertFalse(body.get("ok"))
        feed.assert_not_called()

    def test_browser_speak_refused_after_expiry(self) -> None:
        ident = "evt_api_speak"
        with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=100.0):
            claim_event(ident, "logic", "browser", path=self.claims, dynamic_tts=True)
        with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=109.0):
            claim_event(ident, "logic", "browser", path=self.claims, dynamic_tts=True)
        with mock.patch("telemetry.voice_talkback.synth._api_key", return_value="key"):
            with mock.patch("telemetry.voice_talkback.synth._voice_id", return_value="voice"):
                with self.assertRaises(HTTPException) as ctx:
                    asyncio.run(
                        main.api_radio_speak(
                            {"event_id": ident, "text": "Copy.", "owner": "browser"},
                        )
                    )
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.detail, "expired")

    def test_render_gated_when_event_id_present(self) -> None:
        ident = "evt_render"
        with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=100.0):
            claim_event(ident, "logic", "browser", path=self.claims, dynamic_tts=True)
        with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=109.0):
            claim_event(ident, "logic", "browser", path=self.claims, dynamic_tts=True)
        with mock.patch.object(main, "render_radio_wav", return_value=b"RIFF"):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(
                    main.api_radio_render(
                        {"plan": [], "event_id": ident, "owner": "browser"},
                    )
                )
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.detail, "expired")

    def test_active_browser_render_and_playback(self) -> None:
        ident = "evt_ok"
        claim_event(ident, "logic", "browser", path=self.claims)
        with mock.patch("telemetry.live_message_feed.update_playback", return_value=True) as feed:
            body = asyncio.run(
                main.api_radio_playback({"event_id": ident, "playback": "playing", "owner": "browser"}),
            )
        self.assertTrue(body.get("ok"))
        feed.assert_called_once()

    def test_speak_503_then_retry_then_served(self) -> None:
        ident = "evt_speak_retry"
        claim_event(ident, "logic", "browser", path=self.claims, dynamic_tts=True)
        renders = [None, b"RIFF"]

        def fake_render(*_args, **_kwargs):
            return renders.pop(0), {"tts_ms": 1.0}

        with mock.patch("telemetry.voice_talkback.synth._api_key", return_value="key"):
            with mock.patch("telemetry.voice_talkback.synth._voice_id", return_value="voice"):
                with mock.patch(
                    "telemetry.engineer_v2.voice_orchestrator.render_dynamic",
                    side_effect=fake_render,
                ):
                    with self.assertRaises(HTTPException) as first:
                        asyncio.run(
                            main.api_radio_speak(
                                {"event_id": ident, "text": "Stop confirmed.", "owner": "browser"},
                            )
                        )
                    self.assertEqual(first.exception.status_code, 503)
                    body = asyncio.run(
                        main.api_radio_speak(
                            {"event_id": ident, "text": "Stop confirmed.", "owner": "browser"},
                        )
                    )
                    self.assertEqual(body.body, b"RIFF")
                    with self.assertRaises(HTTPException) as third:
                        asyncio.run(
                            main.api_radio_speak(
                                {"event_id": ident, "text": "Stop confirmed.", "owner": "browser"},
                            )
                        )
                    self.assertEqual(third.exception.status_code, 409)
                    self.assertEqual(third.exception.detail, "served")

    def test_recorded_grant_not_handed_to_talkback_after_30s(self) -> None:
        ident = "evt_box_rec"
        with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=0.0):
            claim_event(ident, "logic", "browser", path=self.claims, dynamic_tts=False)
        with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=9.0):
            with mock.patch.object(main, "render_radio_wav", return_value=b"RIFF"):
                asyncio.run(main.api_radio_render({"plan": [{"message": "PIT_002"}]}))
        with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=40.0):
            stolen = claim_event(ident, "logic", "talkback", path=self.claims)
        self.assertFalse(stolen.get("granted"))
        self.assertEqual(stolen.get("reason"), "duplicate_event")

    def test_second_speak_after_served_returns_409(self) -> None:
        from telemetry.voice_talkback.audio_bus import note_event_speak_authorized

        ident = "evt_double_speak"
        claim_event(ident, "logic", "browser", path=self.claims, dynamic_tts=True)
        note_event_speak_authorized(ident, "browser", path=self.claims)
        with mock.patch("telemetry.voice_talkback.synth._api_key", return_value="key"):
            with mock.patch("telemetry.voice_talkback.synth._voice_id", return_value="voice"):
                with self.assertRaises(HTTPException) as ctx:
                    asyncio.run(
                        main.api_radio_speak(
                            {"event_id": ident, "text": "Copy.", "owner": "browser"},
                        )
                    )
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.detail, "served")


if __name__ == "__main__":
    unittest.main()