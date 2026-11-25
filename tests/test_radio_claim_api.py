"""HTTP-level claim enforcement for /api/radio/speak and /api/radio/playback."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_RADIO_PLANNER", "rules")

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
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
        ident = "evt_http_playback"
        with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=100.0):
            browser = claim_event(ident, "logic", "browser", path=self.claims)
        with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=108.1):
            talkback = claim_event(ident, "logic", "talkback", path=self.claims)
        self.assertTrue(talkback.get("granted"))

        client = TestClient(main.app)
        with mock.patch("telemetry.live_message_feed.update_playback", return_value=True):
            res = client.post(
                "/api/radio/playback",
                json={"event_id": ident, "playback": "playing", "owner": "browser"},
            )
        body = res.json()
        self.assertFalse(body.get("ok"))
        self.assertEqual(body.get("reason"), "different_owner")

    def test_active_owner_playback_accepted(self) -> None:
        ident = "evt_http_active"
        claim_event(ident, "logic", "talkback", path=self.claims)
        client = TestClient(main.app)
        with mock.patch("telemetry.live_message_feed.update_playback", return_value=True):
            res = client.post(
                "/api/radio/playback",
                json={
                    "event_id": ident,
                    "playback": "playing",
                    "owner": "talkback",
                },
            )
        self.assertTrue(res.json().get("ok"))

    def test_stale_browser_speak_refused_after_reclaim(self) -> None:
        ident = "evt_http_speak"
        with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=100.0):
            claim_event(ident, "logic", "browser", path=self.claims)
        with mock.patch("telemetry.voice_talkback.audio_bus.time.time", return_value=108.1):
            claim_event(ident, "logic", "talkback", path=self.claims)

        client = TestClient(main.app)
        with mock.patch("telemetry.voice_talkback.synth._api_key", return_value="key"):
            with mock.patch("telemetry.voice_talkback.synth._voice_id", return_value="voice"):
                with mock.patch(
                    "telemetry.engineer_v2.voice_orchestrator.render_dynamic",
                    return_value=(b"RIFF", {"tts_ms": 1.0}),
                ):
                    res = client.post(
                        "/api/radio/speak",
                        json={"event_id": ident, "text": "Copy.", "owner": "browser"},
                    )
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json().get("detail"), "superseded")


if __name__ == "__main__":
    unittest.main()