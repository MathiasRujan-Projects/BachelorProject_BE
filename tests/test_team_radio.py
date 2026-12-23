"""Team radio turns share one feed, and playback has one owner."""
import json
import tempfile
import unittest
from pathlib import Path

from telemetry.live_message_feed import publish_live_message, read_live_messages, update_playback
from telemetry.voice_talkback.audio_bus import claim, release, snapshot, still_owner
from telemetry.voice_talkback.context import RaceContext
from telemetry.voice_talkback.dialogue_state import load_dialogue, save_dialogue
from telemetry.voice_talkback.query import answer_text
from telemetry.voice_talkback.config import load_config
from telemetry.voice_talkback.arbiter import SilentPlayer
from telemetry.voice_talkback.service import TalkbackService
from telemetry.voice_talkback.understand import Understanding


def _basis():
    return {
        "lap": 18,
        "total_laps": 71,
        "anchor_ms": 90000.0,
        "anchor_age": 8.0,
        "tyre_age_at_start": 10.0,
        "slope_ms_per_lap": 80.0,
        "wear_end_pct": 25.0,
        "wear_rate_pct": 1.5,
        "current_compound": 17,
        "pit_loss_ms": 20000.0,
        "pit_loss_source": "circuit",
        "min_stint_laps": 3,
        "model_version": "test",
        "models": {"17": {"fresh_ms": 88000.0, "slope_ms": 40.0, "wear_rate_pct": 1.2}},
        "tyre_labels": {"17": "mediums"},
    }


def _race() -> RaceContext:
    return RaceContext(
        session_uid="race-1",
        live_lap=19,
        completed_lap=18,
        total_laps=71,
        decision_fresh=True,
        action="STAY_OUT",
        strategy={
            "available": True,
            "plan": "lap 35 mediums",
            "target_lap": 35,
            "recommended_tyre": "mediums",
            "total_laps": 71,
            "cost_basis": _basis(),
        },
    )


class TeamRadioTests(unittest.TestCase):
    def test_voice_and_typed_share_the_feed_without_a_second_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "messages.json"
            publish_live_message(
                lap_number=18,
                text="Box this lap.",
                kind="lap_radio",
                session_uid="race-1",
                event_id="box-1",
                source="automatic",
                playback="queued",
                path=path,
            )
            publish_live_message(
                lap_number=18,
                text="Lap 21 is faster.",
                session_uid="race-1",
                kind="talkback",
                source="voice",
                event_id="turn-1",
                turn_id="turn-1",
                playback="played",
                lines=[
                    {"who": "driver", "text": "Can I pit on lap 21?"},
                    {"who": "engineer", "text": "Lap 21 is faster."},
                ],
                path=path,
            )
            publish_live_message(
                lap_number=18,
                text="Lap 21 is faster.",
                session_uid="race-1",
                kind="talkback",
                source="voice",
                event_id="turn-1",
                path=path,
            )
            messages = read_live_messages(path)["messages"]
            ids = [item["event_id"] for item in messages]
            self.assertEqual(ids.count("turn-1"), 1)
            self.assertEqual(messages[0]["text"], "Box this lap.")
            self.assertEqual(messages[1]["lines"][0]["text"], "Can I pit on lap 21?")
            self.assertEqual(messages[1]["lines"][1]["text"], "Lap 21 is faster.")

    def test_playback_status_can_change_without_removing_the_words(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "messages.json"
            publish_live_message(
                lap_number=4,
                text="Copy.",
                event_id="e1",
                playback="queued",
                path=path,
            )
            self.assertTrue(update_playback("e1", "interrupted", path))
            message = read_live_messages(path)["messages"][0]
            self.assertEqual(message["text"], "Copy.")
            self.assertEqual(message["playback"], "interrupted")

    def test_a_new_session_drops_the_previous_race(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "messages.json"
            publish_live_message(lap_number=1, text="old", session_uid="a", event_id="old", path=path)
            publish_live_message(lap_number=1, text="new", session_uid="b", event_id="new", path=path)
            messages = read_live_messages(path)["messages"]
            self.assertEqual([item["event_id"] for item in messages], ["new"])

    def test_typed_follow_up_uses_the_same_comparison(self):
        ctx = _race()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "dialogue.json"
            first = answer_text("Can I pit on lap 21?", ctx)
            info = (first.details or {}).get("understanding") or {}
            save_dialogue(
                "race-1",
                Understanding(str(info.get("intent")), lap=info.get("lap"), source="rules"),
                path=path,
            )
            follow = answer_text("What about lap 23?", ctx, previous=load_dialogue("race-1", path=path))
            self.assertEqual(first.details["counterfactual"]["status"], "evaluated")
            self.assertEqual(follow.details["counterfactual"]["requested_lap"], 23)
            self.assertNotEqual(
                first.details["counterfactual"]["delta_s"],
                follow.details["counterfactual"]["delta_s"],
            )
            self.assertIsNone(load_dialogue("other-race", path=path))

    def test_a_spoken_question_is_published_with_the_answer_that_was_returned(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "messages.json"
            service = TalkbackService(load_config(), context_provider=_race, player=SilentPlayer())
            service.publish_turns = True
            service.feed_path = path
            service.dialogue_path = Path(folder) / "dialogue.json"
            if service.arbiter is not None:
                service.arbiter.bus_path = Path(folder) / "owner.json"
            result = service.ask_text("Can I pit on lap 21?")
            messages = read_live_messages(path)["messages"]
            self.assertEqual(len(messages), 1)
            self.assertEqual(messages[0]["lines"][0]["text"], "Can I pit on lap 21?")
            self.assertEqual(messages[0]["lines"][1]["text"], result["text"])
            self.assertEqual(messages[0]["source"], "typed")
            self.assertEqual(messages[0]["playback"], "skipped")
            again = service.ask_text("Can I pit on lap 21?")
            self.assertEqual(len(read_live_messages(path)["messages"]), 2)
            self.assertNotEqual(messages[0]["event_id"], again["event_id"])

    def test_lower_priority_cannot_play_over_a_box_call(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "owner.json"
            box = claim("browser", 40, 5, path=path)
            self.assertTrue(box["granted"])
            question = claim("talkback", 20, 5, path=path)
            self.assertFalse(question["granted"])
            self.assertTrue(still_owner("browser", box["generation"], path=path))
            cue = claim("talkback-cue", 25, 1, path=path)
            self.assertFalse(cue["granted"])
            self.assertEqual(snapshot(path=path)["owner"], "browser")

    def test_a_driver_reply_preempts_commentary_and_a_box_preempts_the_reply(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "owner.json"
            commentary = claim("browser", 15, 5, path=path)
            reply = claim("talkback", 20, 5, path=path)
            self.assertTrue(reply["preempted"])
            self.assertFalse(still_owner("browser", commentary["generation"], path=path))
            box = claim("browser", 40, 5, path=path)
            self.assertFalse(still_owner("talkback", reply["generation"], path=path))
            self.assertTrue(still_owner("browser", box["generation"], path=path))
            release("browser", box["generation"], path=path)
            self.assertIsNone(snapshot(path=path)["owner"])

    def test_a_claim_expires_so_a_dead_player_cannot_hold_the_radio(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "owner.json"
            path.write_text(json.dumps({"owner": "browser", "priority": 40, "generation": "old", "until": 1}), encoding="utf-8")
            nxt = claim("talkback", 20, 1, path=path)
            self.assertTrue(nxt["granted"])


if __name__ == "__main__":
    unittest.main()
