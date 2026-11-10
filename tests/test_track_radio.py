"""Track status on the radio: brief, live reaction, and driver questions."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry import live_race_engineer as lre  # noqa: E402
from telemetry.radio_importance import TRACK_LINES, speak_allowed, track_importance  # noqa: E402
from telemetry.race_brief import empty_brief, plan_radio, plan_track_radio  # noqa: E402
from telemetry.radio_voice import local_reply, phrase_snapshot  # noqa: E402
from telemetry.track_status import TrackEvent, TrackStatusWatcher  # noqa: E402


def event(kind: str, phase: str, lap: int = 8) -> TrackEvent:
    return TrackEvent(kind=kind, phase=phase, lap=lap, session_time=321.5)


def green_brief() -> dict:
    return plan_radio(
        {},
        lap=7,
        live_lap=8,
        session_uid=99,
        vehicle_idx=21,
        action="STAY_OUT",
        decision_reason="highest score among applicable modes",
        gap_ahead_ms=1800.0,
        gap_behind_ms=2600.0,
        repair_reasons=["front wing damage"],
        strategy={"available": True, "box_this_lap": True, "callout": "Pit window open.", "plan": "lap 9 C4"},
        forecast={"available": True, "tyre_laps_to_cliff": 6, "fuel_margin_laps": 0.4},
    )


def snap(status: int, *, lap: int = 8, events=None) -> dict:
    return {
        "session_uid": 99,
        "player_car_index": 21,
        "session_time": 321.5,
        "lap": {"current_lap_num": lap},
        "session_data": {"safety_car_status": status},
        "events_recent": list(events or []),
    }


class ImportanceTests(unittest.TestCase):
    def test_every_kind_has_a_line_and_scores_five(self) -> None:
        for kind in TRACK_LINES:
            hit = track_importance(kind)
            self.assertEqual(hit["score"], 5)
            self.assertEqual(hit["code"], f"track:{kind}")
            self.assertTrue(hit["line"])

    def test_unknown_kind_is_none(self) -> None:
        self.assertIsNone(track_importance("pit_open"))

    def test_lines_make_no_pit_call(self) -> None:
        for line in TRACK_LINES.values():
            self.assertNotIn("box", line.lower())
            self.assertNotIn("stay out", line.lower())

    def test_same_code_would_be_blocked_by_the_lap_gate(self) -> None:
        """Why track radio does not go through speak_allowed: a second safety car is the same code."""
        hit = track_importance("sc_deployed")
        last = {"code": hit["code"], "score": hit["score"], "lap": 8}
        self.assertFalse(speak_allowed(hit, last))


class BriefTests(unittest.TestCase):
    def test_sc_deployed_speaks_and_clears_the_stale_call(self) -> None:
        brief = plan_track_radio(green_brief(), event("sc_deployed", "sc"), session_uid=99, vehicle_idx=21)
        self.assertTrue(brief["speak"])
        self.assertEqual(brief["importance"], 5)
        self.assertEqual(brief["radio_code"], "track:sc_deployed")
        self.assertEqual(brief["radio_line"], "Safety car deployed. Stand by.")
        self.assertIsNone(brief["action"])
        self.assertEqual(brief["strategy"], {})
        self.assertEqual(brief["track"]["phase"], "sc")
        self.assertEqual(brief["track"]["since_lap"], 8)

    def test_facts_that_are_still_true_survive(self) -> None:
        brief = plan_track_radio(green_brief(), event("sc_deployed", "sc"))
        self.assertEqual(brief["repairs"], ["front wing damage"])
        self.assertEqual(brief["forecast"]["tyre_laps_to_cliff"], 6)
        self.assertEqual(brief["gaps"]["ahead_ms"], 1800.0)
        self.assertEqual(brief["lap"], 7)

    def test_works_from_an_empty_brief(self) -> None:
        brief = plan_track_radio(empty_brief(), event("vsc_deployed", "vsc", lap=3))
        self.assertEqual(brief["radio_line"], "Virtual safety car. Stand by.")
        self.assertEqual(brief["lap"], 2)
        self.assertEqual(brief["live_lap"], 3)

    def test_restart_clears_since_lap(self) -> None:
        sc = plan_track_radio(green_brief(), event("sc_deployed", "sc", lap=8))
        ending = plan_track_radio(sc, event("sc_ending", "sc", lap=10))
        self.assertEqual(ending["track"]["since_lap"], 8)
        green = plan_track_radio(ending, event("restart", "green", lap=11))
        self.assertEqual(green["track"]["phase"], "green")
        self.assertIsNone(green["track"]["since_lap"])
        self.assertEqual(green["radio_line"], "Green flag.")

    def test_a_completed_lap_keeps_the_track_status(self) -> None:
        sc = plan_track_radio(green_brief(), event("sc_deployed", "sc"))
        after = plan_radio(sc, lap=8, live_lap=9, action="NOT_AVAILABLE")
        self.assertEqual(after["track"]["phase"], "sc")

    def test_unknown_event_returns_none(self) -> None:
        self.assertIsNone(plan_track_radio(green_brief(), event("pit_open", "green")))


class LiveReactionTests(unittest.TestCase):
    def _run(self, snaps, *, emit=True):
        brief = {"value": green_brief()}
        published = []
        writes = []

        def fake_commit(radio, path=None):
            brief["value"] = radio
            writes.append(radio)
            return radio

        def fake_publish(**kwargs):
            published.append(kwargs)

        watcher = TrackStatusWatcher(debounce=1)
        out = []
        with (
            mock.patch.object(lre, "read_brief", lambda: brief["value"]),
            mock.patch.object(lre, "commit_radio", fake_commit),
            mock.patch.object(lre, "publish_live_message", fake_publish),
        ):
            for s in snaps:
                out.extend(lre.react_to_track_events(watcher, s, emit=emit))
        return out, published, writes, brief["value"]

    def test_safety_car_opens_the_radio_with_kind_track(self) -> None:
        out, published, writes, brief = self._run([snap(0), snap(1)])
        self.assertEqual(len(out), 1)
        self.assertEqual(len(published), 1)
        self.assertEqual(published[0]["kind"], "track")
        self.assertEqual(published[0]["text"], "Safety car deployed. Stand by.")
        self.assertTrue(published[0]["speak"])
        self.assertEqual(published[0]["importance"], 5)
        self.assertEqual(brief["session_uid"], "99")
        self.assertEqual(brief["vehicle_idx"], 21)

    def test_nothing_changed_says_nothing(self) -> None:
        out, published, writes, _ = self._run([snap(0), snap(0), snap(0)])
        self.assertEqual((out, published, writes), ([], [], []))

    def test_two_safety_cars_speak_twice(self) -> None:
        _, published, _, _ = self._run([snap(0), snap(1), snap(0), snap(1)])
        self.assertEqual(
            [p["text"] for p in published],
            ["Safety car deployed. Stand by.", "Green flag.", "Safety car deployed. Stand by."],
        )

    def test_emit_false_publishes_nothing(self) -> None:
        out, published, writes, _ = self._run([snap(0), snap(1)], emit=False)
        self.assertEqual(len(out), 1)
        self.assertEqual((published, writes), ([], []))

    def test_no_telemetry_is_safe(self) -> None:
        watcher = TrackStatusWatcher()
        self.assertEqual(lre.react_to_track_events(watcher, None), [])
        self.assertEqual(lre.react_to_track_events(watcher, {}), [])

    def test_a_watcher_failure_does_not_raise(self) -> None:
        watcher = mock.Mock()
        watcher.update.side_effect = RuntimeError("boom")
        self.assertEqual(lre.react_to_track_events(watcher, snap(1)), [])

    def test_a_radio_failure_does_not_stop_the_other_events(self) -> None:
        watcher = TrackStatusWatcher(debounce=1)
        lre.react_to_track_events(watcher, snap(0), emit=False)
        with mock.patch.object(lre, "read_brief", side_effect=RuntimeError("disk")):
            self.assertEqual(lre.react_to_track_events(watcher, snap(1)), [])


class QuestionTests(unittest.TestCase):
    def sc_brief(self) -> dict:
        return plan_track_radio(green_brief(), event("sc_deployed", "sc"))

    def test_safety_car_question(self) -> None:
        self.assertEqual(local_reply("is there a safety car", self.sc_brief()), "Safety car is out.")

    def test_vsc_and_red_flag_questions(self) -> None:
        vsc = plan_track_radio(green_brief(), event("vsc_deployed", "vsc"))
        red = plan_track_radio(green_brief(), event("red_flag", "red"))
        self.assertEqual(local_reply("is it a vsc", vsc), "Virtual safety car.")
        self.assertEqual(local_reply("red flag?", red), "Red flag.")

    def test_green_and_unknown(self) -> None:
        green = plan_track_radio(self.sc_brief(), event("restart", "green", lap=11))
        self.assertEqual(local_reply("safety car?", green), "Green flag.")
        self.assertEqual(local_reply("safety car?", green_brief()), "No safety car or flag called.")

    def test_box_question_during_safety_car_does_not_use_the_stale_call(self) -> None:
        reply = local_reply("should we box", self.sc_brief())
        self.assertEqual(reply, "Safety car is out. Stand by.")
        self.assertNotIn("Pit window", reply)

    def test_box_question_on_a_green_lap_is_unchanged(self) -> None:
        reply = local_reply("should we box", green_brief())
        self.assertIn("STAY OUT", reply)
        self.assertIn("Pit window open.", reply)

    def test_snapshot_carries_the_track(self) -> None:
        brief = self.sc_brief()
        snapshot = phrase_snapshot("safety car?", brief, "Safety car is out.")
        self.assertEqual(snapshot["track"]["phase"], "sc")


if __name__ == "__main__":
    unittest.main()
