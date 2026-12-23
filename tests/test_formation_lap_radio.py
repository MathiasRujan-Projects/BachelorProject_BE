"""Formation-lap radio vs race-start cues and frontend formation status."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.formation_hold import REGISTRY  # noqa: E402
from telemetry.live_race_engineer import InLapPulser, _publish_race_cue  # noqa: E402
from telemetry.phase9_radio import RaceCues, formation_lap_pool, start_pool  # noqa: E402
from telemetry.state import TelemetryState  # noqa: E402


def _race_tel(*, safety: int, uid: int = 42) -> dict:
    return {
        "session_uid": uid,
        "player_car_index": 0,
        "lap": {"current_lap_num": 1},
        "session": {"session_type": 15, "total_laps": 71, "safety_car_status": safety},
        "session_data": {"safety_car_status": safety},
        "cars_progress": [{"index": 0, "result_status": 2}],
    }


class FormationLapCueTests(unittest.TestCase):
    def setUp(self) -> None:
        REGISTRY.reset()

    def test_formation_plays_once_not_race_start(self) -> None:
        cues = RaceCues()
        formation_ids = {r["id"] for r in formation_lap_pool()}
        race_ids = {r["id"] for r in start_pool(71)}
        cue = cues.consider(_race_tel(safety=3))
        self.assertIsNotNone(cue)
        assert cue is not None
        self.assertEqual(cue.kind, "formation")
        self.assertIn(cue.clip_id, formation_ids)
        self.assertNotIn(cue.clip_id, race_ids)
        self.assertIsNone(cues.consider(_race_tel(safety=3)))

    def test_lgot_plays_race_start_once_after_formation(self) -> None:
        cues = RaceCues()
        form = cues.consider(_race_tel(safety=3))
        self.assertEqual(form.kind if form else None, "formation")
        start = cues.consider(_race_tel(safety=0))
        self.assertIsNotNone(start)
        assert start is not None
        self.assertEqual(start.kind, "start")
        self.assertIn(start.clip_id, {r["id"] for r in start_pool(71)})
        self.assertIsNone(cues.consider(_race_tel(safety=0)))

    def test_good_start_not_at_live_confirmed_before_formation(self) -> None:
        REGISTRY.reset()
        tel = _race_tel(safety=0)
        tel["session_lifecycle"] = {
            "phase": "live_confirmed",
            "bound_to_session": True,
            "operational_promoted": False,
        }
        self.assertIsNone(RaceCues().consider(tel))

    def test_formation_not_motivational_race_start_wording(self) -> None:
        cue = RaceCues().consider(_race_tel(safety=3))
        self.assertIsNotNone(cue)
        text = (cue.text if cue else "").lower()
        self.assertIn("formation", text)
        self.assertNotIn("good start", text)
        self.assertNotIn("eyes on the lights", text)


class FormationFrontendPayloadTests(unittest.TestCase):
    def test_telemetry_exposes_formation_flags(self) -> None:
        REGISTRY.reset()
        st = TelemetryState()
        st.update(
            {
                "session_uid": 99,
                "player_car_index": 21,
                "packet_id": 1,
                "lap": {"current_lap_num": 1},
                "session": {"session_type": 15, "total_laps": 44, "safety_car_status": 3},
                "session_data": {"safety_car_status": 3, "session_type": 15, "total_laps": 44},
            }
        )
        latest = st.get_latest()
        self.assertTrue(latest.get("formation_lap"))
        self.assertTrue(latest.get("in_formation_hold"))
        self.assertEqual(latest.get("session", {}).get("safety_car_status"), 3)

        st.update(
            {
                "session_uid": 99,
                "player_car_index": 21,
                "packet_id": 1,
                "lap": {"current_lap_num": 1},
                "session": {"session_type": 15, "total_laps": 44, "safety_car_status": 0},
                "session_data": {"safety_car_status": 0, "session_type": 15, "total_laps": 44},
                "events": {"event_type": "LGOT", "timestamp": 2.0},
            }
        )
        green = st.get_latest()
        self.assertFalse(green.get("formation_lap"))
        self.assertFalse(green.get("in_formation_hold"))


class FormationLapPublishTests(unittest.TestCase):
    def test_missing_formation_mp3_uses_dynamic_tts(self) -> None:
        pulser = InLapPulser(interval_s=0.0, fetch=lambda: _race_tel(safety=3))
        published: list[dict] = []

        with (
            mock.patch("telemetry.phase9_radio.load_available", return_value={}),
            mock.patch("telemetry.live_race_engineer.publish_live_message", side_effect=lambda **kw: published.append(kw)),
        ):
            _publish_race_cue(pulser, _race_tel(safety=3))

        self.assertEqual(len(published), 1)
        self.assertTrue(published[0].get("dynamic"))
        self.assertIn("Formation", published[0].get("text") or "")


if __name__ == "__main__":
    unittest.main()