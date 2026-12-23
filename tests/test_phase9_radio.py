"""Phase 9.1 clip selection. No network and no audio files required."""
from __future__ import annotations

import unittest

from telemetry.phase9_radio import CATALOG, RaceCues, final_pool, formation_lap_pool, start_pool, supplement_box_clips


def _race(**extra):
    base = {
        "session_uid": 42,
        "player_car_index": 0,
        "lap": {"current_lap_num": 1},
        "session": {"session_type": 15, "total_laps": 71, "safety_car_status": 0},
        "cars_progress": [{"index": 0, "result_status": 2}],
    }
    base.update(extra)
    return base


class CatalogTests(unittest.TestCase):
    def test_clean_text_has_no_tags(self):
        for row in CATALOG:
            self.assertNotIn("[", row["text"])
            spoken = row["tts_text"].split("]", 1)[-1].strip()
            self.assertNotIn("[", spoken)
            if "MFD" in row["text"]:
                self.assertIn("M. F. D.", row["tts_text"])
                self.assertIn("confirm the stop", spoken)
            else:
                self.assertIn(row["text"], row["tts_text"])

    def test_lights_line_is_not_in_the_automatic_start_pool(self):
        ids = {row["id"] for row in start_pool(71)}
        self.assertNotIn("PHASE9_START_004", ids)
        self.assertIn("PHASE9_START_009", ids)
        self.assertNotIn("PHASE9_START_009", {row["id"] for row in start_pool(5)})

    def test_final_pool_respects_context(self):
        normal = {row["id"] for row in final_pool(fuel_short=False, damaged=False, close=False)}
        self.assertNotIn("PHASE9_FINAL_006", normal)
        self.assertIn("PHASE9_FINAL_001", normal)
        pushing = {row["id"] for row in final_pool(fuel_short=False, damaged=False, close=False, push=True)}
        self.assertEqual(pushing, {"PHASE9_FINAL_006"})
        careful = {row["id"] for row in final_pool(fuel_short=True, damaged=False, close=False)}
        self.assertEqual(careful, {"PHASE9_FINAL_002", "PHASE9_FINAL_008"})
        self.assertNotIn("PHASE9_FINAL_006", {row["id"] for row in final_pool(fuel_short=False, damaged=True, close=True)})


class CueTests(unittest.TestCase):
    def test_formation_then_green_does_not_repeat_or_mention_lights_late(self):
        cues = RaceCues()
        first = cues.consider(_race(session={"session_type": 15, "total_laps": 71, "safety_car_status": 3}))
        self.assertEqual(first.kind, "formation")
        self.assertIn(first.clip_id, {row["id"] for row in formation_lap_pool()})
        self.assertNotIn("PHASE9_START_004", first.clip_id)
        self.assertNotIn("lights", first.text.lower())
        again = cues.consider(_race(session={"session_type": 15, "total_laps": 71, "safety_car_status": 3}))
        self.assertIsNone(again)
        racing = cues.consider(_race())
        self.assertEqual(racing.kind, "start")
        self.assertIn(racing.clip_id, {row["id"] for row in start_pool(71)})
        self.assertIsNone(cues.consider(_race()))

    def test_first_green_without_formation_is_not_a_lights_call(self):
        cue = RaceCues().consider(_race())
        self.assertEqual(cue.kind, "green")
        self.assertNotIn("lights", cue.text.lower())

    def test_qualifying_is_silent(self):
        self.assertIsNone(RaceCues().consider(_race(session={"session_type": 8, "total_laps": 0, "safety_car_status": 0})))

    def test_final_lap_zero_remaining_is_not_fuel_short(self):
        cues = RaceCues()
        cue = cues.consider(
            _race(
                lap={"current_lap_num": 71},
                fuel={"remaining_laps": 0.0, "in_tank": 30.0},
            )
        )
        self.assertEqual(cue.kind, "final")
        careful = {row["id"] for row in final_pool(fuel_short=True, damaged=False, close=False)}
        self.assertNotIn(cue.clip_id, careful)

    def test_final_lap_fuel_deficit_selects_careful_clip(self):
        cues = RaceCues()
        cue = cues.consider(
            _race(
                lap={"current_lap_num": 71},
                fuel={"fuel_surplus_laps": -0.5, "remaining_laps": -0.5},
            )
        )
        self.assertEqual(cue.kind, "final")
        careful = {row["id"] for row in final_pool(fuel_short=True, damaged=False, close=False)}
        self.assertIn(cue.clip_id, careful)

    def test_final_lap_once_and_not_after_the_flag(self):
        cues = RaceCues()
        tel = _race(lap={"current_lap_num": 71})
        first = cues.consider(tel)
        self.assertEqual(first.kind, "final")
        self.assertIsNone(cues.consider(tel))
        done = _race(
            lap={"current_lap_num": 71},
            cars_progress=[{"index": 0, "result_status": 3}],
        )
        self.assertIsNone(RaceCues().consider(done))

    def test_flashback_does_not_repeat_final_lap(self):
        """Final-lap is a one-shot informational message: not repeated after flashback."""
        cues = RaceCues()
        first = cues.consider(_race(lap={"current_lap_num": 71}))
        self.assertEqual(first.kind, "final")
        self.assertIsNone(cues.consider(_race(lap={"current_lap_num": 71})))
        # Flashback to lap 70
        cues.consider(_race(lap={"current_lap_num": 70}))
        # Drive lap 71 again: final lap should NOT be announced again
        again = cues.consider(_race(lap={"current_lap_num": 71}))
        self.assertIsNone(again)

    def test_new_session_allows_final_lap_again(self):
        """Final lap suppressed after flashback within session, but new session resets."""
        cues = RaceCues()
        
        # Session 1: final lap on lap 71
        first = cues.consider(_race(session_uid=100, lap={"current_lap_num": 71}))
        self.assertEqual(first.kind, "final")
        
        # Same session, same lap: silent
        self.assertIsNone(cues.consider(_race(session_uid=100, lap={"current_lap_num": 71})))
        
        # Flashback within session 1: still silent
        cues.consider(_race(session_uid=100, lap={"current_lap_num": 70}))
        self.assertIsNone(cues.consider(_race(session_uid=100, lap={"current_lap_num": 71})))
        
        # Session 2 (new session_uid): final lap should be announced again
        second = cues.consider(_race(session_uid=200, lap={"current_lap_num": 71}))
        self.assertEqual(second.kind, "final", "new session allows final lap line")

    def test_same_session_picks_the_same_start_line(self):
        a = RaceCues().consider(_race(session={"session_type": 15, "total_laps": 71, "safety_car_status": 3}))
        b = RaceCues().consider(_race(session={"session_type": 15, "total_laps": 71, "safety_car_status": 3}))
        self.assertEqual(a.clip_id, b.clip_id)


class PitClipTests(unittest.TestCase):
    def test_medium_sequence_and_unknown(self):
        have = {"PHASE9_MEDIUM", "PHASE9_MFD", "PHASE9_MFD_UNKNOWN"}
        radio = {"action": "BOX", "radio_code": "box", "radio_line": "Box, box.", "strategy": {"recommended_tyre": "mediums"}}
        self.assertEqual(
            supplement_box_clips(radio, have),
            [{"message": "PHASE9_MEDIUM"}, {"message": "PHASE9_MFD"}],
        )
        unknown = {"action": "BOX", "radio_code": "box", "radio_line": "Box, box.", "strategy": {"recommended_compound": "C3"}}
        self.assertEqual(supplement_box_clips(unknown, have), [{"message": "PHASE9_MFD_UNKNOWN"}])
        self.assertEqual(supplement_box_clips({"action": "STAY_OUT", "radio_line": "Stay out."}, have), [])
        self.assertEqual(supplement_box_clips(radio, set()), [])


if __name__ == "__main__":
    unittest.main()
