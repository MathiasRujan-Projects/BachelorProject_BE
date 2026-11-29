"""Radio dedupe behavior after flashback (T4): one-shot messages stay silent, urgent calls work."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.race_brief import (  # noqa: E402
    empty_brief,
    plan_radio,
    plan_track_decision,
    plan_track_radio,
    read_brief,
    rewind_brief,
    write_brief,
)
from telemetry.radio_importance import (  # noqa: E402
    copy_radio_memory,
    empty_radio_memory,
    score_importance,
    select_call,
    track_importance,
)
from telemetry.phase9_radio import RaceCues  # noqa: E402
from telemetry.track_status import TrackEvent  # noqa: E402


def _race(**extra):
    """Helper for phase9_radio tests."""
    base = {
        "session_uid": 42,
        "player_car_index": 0,
        "lap": {"current_lap_num": 1},
        "session": {"session_type": 15, "total_laps": 71, "safety_car_status": 0},
        "cars_progress": [{"index": 0, "result_status": 2}],
    }
    base.update(extra)
    return base


class FlashbackDedupeTests(unittest.TestCase):
    """Radio suppression after flashback: informational lines stay silent, urgent calls preserved."""

    def test_unchanged_topic_stays_silent_across_consecutive_laps(self):
        """Same driving mode is not repeated on consecutive laps."""
        first = plan_radio({}, lap=14, live_lap=15, action="PUSH")
        self.assertTrue(first["speak"])
        self.assertEqual(first["radio_code"], "push")
        
        second = plan_radio(first, lap=15, live_lap=16, action="PUSH")
        self.assertFalse(second["speak"])
        self.assertEqual(second["radio_code"], "push")

    def test_tighter_fact_can_speak(self):
        """A smaller gap (tighter band) opens the radio."""
        brief = plan_radio({}, lap=1, live_lap=2, action="STAY_OUT", gap_behind_ms=3400)
        brief = plan_radio(brief, lap=2, live_lap=3, action="STAY_OUT", gap_behind_ms=2900)
        self.assertTrue(brief["speak"])
        self.assertEqual(brief["radio_code"], "behind_close")
        
        held = plan_radio(brief, lap=3, live_lap=4, action="STAY_OUT", gap_behind_ms=2700)
        self.assertFalse(held["speak"], "same band stays quiet")
        
        # 1.4 s is the next tighter band and is still outside a fight.
        closer = plan_radio(held, lap=4, live_lap=5, action="STAY_OUT", gap_behind_ms=1400)
        self.assertTrue(closer["speak"], "tighter band speaks")
        self.assertEqual(closer["radio_code"], "behind_close")

    def test_final_lap_not_repeated_after_flashback(self):
        """Final-lap line is a one-shot informational message: not repeated after flashback."""
        cues = RaceCues()
        
        # First time on final lap: speaks
        first = cues.consider(_race(lap={"current_lap_num": 71}))
        self.assertEqual(first.kind, "final")
        
        # Same lap again: silent
        self.assertIsNone(cues.consider(_race(lap={"current_lap_num": 71})))
        
        # Flashback to lap 70
        cues.consider(_race(lap={"current_lap_num": 70}))
        
        # Drive lap 71 again: final lap should NOT be announced again
        again = cues.consider(_race(lap={"current_lap_num": 71}))
        self.assertIsNone(again, "final lap not repeated after flashback")

    def test_start_line_not_repeated_after_flashback(self):
        """Formation-lap line is a one-shot message: not repeated after flashback."""
        cues = RaceCues()
        
        # Formation lap: speaks
        first = cues.consider(_race(lap={"current_lap_num": 1}, session={"session_type": 15, "total_laps": 71, "safety_car_status": 3}))
        self.assertEqual(first.kind, "formation")
        
        # Same formation lap again: silent
        self.assertIsNone(cues.consider(_race(lap={"current_lap_num": 1}, session={"session_type": 15, "total_laps": 71, "safety_car_status": 3})))
        
        # Simulate flashback by going to racing then back to formation
        cues.consider(_race(lap={"current_lap_num": 0}, session={"session_type": 15, "total_laps": 71, "safety_car_status": 0}))
        
        # Formation again: should NOT be announced again
        again = cues.consider(_race(lap={"current_lap_num": 1}, session={"session_type": 15, "total_laps": 71, "safety_car_status": 3}))
        self.assertIsNone(again, "start line not repeated after flashback")

    def test_box_call_after_flashback_when_still_current(self):
        """BOX call that is still current after flashback can be heard on later laps."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "race_brief.json"
            
            # Lap 12: BOX call
            brief = plan_radio({}, lap=12, live_lap=13, action="BOX", session_uid=99)
            self.assertTrue(brief["speak"])
            self.assertEqual(brief["radio_code"], "box")
            write_brief(brief, path)
            
            # Flashback to lap 11
            rewound = rewind_brief(11, path)
            self.assertIsNone(rewound["action"], "action cleared by flashback to earlier lap")
            
            # Lap 12 again, BOX is still the decision
            brief2 = plan_radio(rewound, lap=12, live_lap=13, action="BOX", session_uid=99)
            # BOX has score 5, checks lap > prev.lap in _call_is_new
            # Since we rewound to lap 11, the BOX topic was cleared (lap 12 > 11)
            # So when processing lap 12 again, there's no previous BOX in memory -> speaks
            self.assertTrue(brief2["speak"], "BOX speaks on lap 12 after rewind to lap 11")
            self.assertEqual(brief2["radio_code"], "box")

    def test_box_call_progression_after_flashback_to_same_lap(self):
        """BOX memory is kept when flashing back to same lap, speaks on next lap."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "race_brief.json"
            
            # Lap 12: BOX call
            brief = plan_radio({}, lap=12, live_lap=13, action="BOX", session_uid=99)
            self.assertTrue(brief["speak"])
            self.assertEqual(brief["radio_code"], "box")
            write_brief(brief, path)
            
            # Flashback to lap 12 (stays on same lap)
            rewound = rewind_brief(12, path)
            self.assertEqual(rewound["action"], "BOX", "action kept when rewinding to same lap")
            
            # Lap 12 again: BOX topic is in memory at lap 12
            # _call_is_new checks lap (12) > prev.lap (12) = False -> does not speak
            brief2 = plan_radio(rewound, lap=12, live_lap=13, action="BOX", session_uid=99)
            self.assertFalse(brief2["speak"], "BOX silent on lap 12 when already in memory at lap 12")
            
            # Lap 13: BOX topic is in memory at lap 12
            # _call_is_new checks lap (13) > prev.lap (12) = True -> speaks
            brief3 = plan_radio(brief2, lap=13, live_lap=14, action="BOX", session_uid=99)
            self.assertTrue(brief3["speak"], "BOX speaks on lap 13 when memory was lap 12")
            self.assertEqual(brief3["radio_code"], "box")

    def test_genuinely_new_box_call_unaffected(self):
        """A new BOX call (first time) always speaks."""
        brief = plan_radio({}, lap=10, live_lap=11, action="BOX")
        self.assertTrue(brief["speak"])
        self.assertEqual(brief["radio_code"], "box")
        self.assertEqual(brief["radio_line"], "Box, box. This is the stop.")

    def test_track_status_always_speaks_including_after_flashback(self):
        """Race-control events (SC, VSC, red flag) always speak, not suppressed by dedupe."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "race_brief.json"
            
            # Safety car deployed on lap 10
            sc_event = TrackEvent(kind="sc_deployed", phase="safety_car", lap=10, session_time=500.0)
            brief = plan_track_radio({}, sc_event, session_uid=99, vehicle_idx=0)
            self.assertTrue(brief["speak"])
            self.assertEqual(brief["radio_code"], "track:sc_deployed")
            write_brief(brief, path)
            
            # Flashback to lap 8
            rewound = rewind_brief(8, path)
            
            # Safety car deployed again (new event) on lap 9
            sc_event2 = TrackEvent(kind="sc_deployed", phase="safety_car", lap=9, session_time=450.0)
            brief2 = plan_track_radio(rewound, sc_event2, session_uid=99, vehicle_idx=0)
            # Track status always speaks (bypasses dedupe)
            self.assertTrue(brief2["speak"], "track status always speaks")
            self.assertEqual(brief2["radio_code"], "track:sc_deployed")

    def test_red_flag_after_flashback_always_speaks(self):
        """Red flag is a track status event: always speaks."""
        # Red flag event
        rf_event = TrackEvent(kind="red_flag", phase="red_flag", lap=15, session_time=800.0)
        brief = plan_track_radio({}, rf_event, session_uid=99, vehicle_idx=0)
        self.assertTrue(brief["speak"])
        self.assertEqual(brief["radio_code"], "track:red_flag")
        self.assertEqual(brief["radio_line"], "Red flag.")

    def test_select_call_handles_flashback_via_rewind_brief(self):
        """select_call with memory cleaned by rewind_brief: topics from future laps removed."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "race_brief.json"
            
            # Build a brief with PUSH on lap 15
            brief = plan_radio({}, lap=15, live_lap=16, action="PUSH", session_uid=99)
            self.assertTrue(brief["speak"])
            self.assertEqual(brief["radio_code"], "push")
            self.assertEqual(brief["radio_memory"]["topics"]["push"]["lap"], 15)
            write_brief(brief, path)
            
            # Flashback to lap 12: call actual rewind_brief
            rewound = rewind_brief(12, path)
            
            # After rewind_brief, PUSH topic should be gone (lap 15 > 12)
            self.assertNotIn("push", rewound["radio_memory"]["topics"])
            
            # Process lap 13 with rewound memory: PUSH is new again
            hit13 = score_importance(action="PUSH", lap=13)
            cleaned_memory = rewound["radio_memory"]
            selected13, speak13 = select_call([hit13], cleaned_memory, lap=13)
            self.assertTrue(speak13, "PUSH speaks on lap 13 after flashback removed lap 15 entry")


if __name__ == "__main__":
    unittest.main()
