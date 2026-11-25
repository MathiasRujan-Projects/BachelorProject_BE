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

    def test_stale_browser_playback_refused_after_reclaim(self) -> None:
        ident = "evt_api_playback"
        with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=100.0):
            claim_event(ident, "logic", "browser", path=self.claims)
        with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=108.1):
            talkback = claim_event(ident, "logic", "talkback", path=self.claims)
        self.assertTrue(talkback.get("granted"))

        with mock.patch("telemetry.live_message_feed.update_playback", return_value=True):
            body = asyncio.run(
                main.api_radio_playback(
                    {"event_id": ident, "playback": "playing", "owner": "browser"},
                )
            )
        self.assertFalse(body.get("ok"))
        self.assertEqual(body.get("reason"), "different_owner")

    def test_active_owner_playback_accepted(self) -> None:
        ident = "evt_api_active"
        claim_event(ident, "logic", "talkback", path=self.claims)
        with mock.patch("telemetry.live_message_feed.update_playback", return_value=True):
            body = asyncio.run(
                main.api_radio_playback(
                    {"event_id": ident, "playback": "playing", "owner": "talkback"},
                )
            )
        self.assertTrue(body.get("ok"))

    def test_stale_browser_speak_refused_after_reclaim(self) -> None:
        ident = "evt_api_speak"
        with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=100.0):
            claim_event(ident, "logic", "browser", path=self.claims)
        with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=108.1):
            claim_event(ident, "logic", "talkback", path=self.claims)

        with mock.patch("telemetry.voice_talkback.synth._api_key", return_value="key"):
            with mock.patch("telemetry.voice_talkback.synth._voice_id", return_value="voice"):
                with mock.patch(
                    "telemetry.engineer_v2.voice_orchestrator.render_dynamic",
                    return_value=(b"RIFF", {"tts_ms": 1.0}),
                ):
                    with self.assertRaises(HTTPException) as ctx:
                        asyncio.run(
                            main.api_radio_speak(
                                {"event_id": ident, "text": "Copy.", "owner": "browser"},
                            )
                        )
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.detail, "superseded")


if __name__ == "__main__":
    unittest.main()