"""Build 2.1 PR A conversation regressions from Austria wet session."""
from __future__ import annotations

import unittest

from telemetry.engineer_v2.arbiter import RadioArbiter
from telemetry.engineer_v2.contract import (
    AUDIO_DYNAMIC,
    PRIORITY_CONVERSATION,
    Utterance,
    make_driver_turn_logical_key,
    make_logical_key,
)
from telemetry.voice_talkback.conversation_gate import evaluate_transcript_gate, reset_gate_state
from telemetry.voice_talkback.understand import understand


class B21ConversationTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_gate_state()

    def test_driver_turn_same_text_not_duplicate_logical(self) -> None:
        arbiter = RadioArbiter()
        a = Utterance(
            text="Loud and clear.",
            priority=PRIORITY_CONVERSATION,
            audio=AUDIO_DYNAMIC,
            topic="RADIO_CHECK",
            logical_key=make_driver_turn_logical_key("evt_a"),
        )
        b = Utterance(
            text="Loud and clear.",
            priority=PRIORITY_CONVERSATION,
            audio=AUDIO_DYNAMIC,
            topic="RADIO_CHECK",
            logical_key=make_driver_turn_logical_key("evt_b"),
        )
        self.assertTrue(arbiter.submit(a, duration_s=1.0).granted)
        arbiter.finish(arbiter._active.token_id)
        second = arbiter.submit(b, duration_s=1.0)
        self.assertTrue(second.granted, second.reason)

    def test_proactive_same_text_still_duplicate_logical(self) -> None:
        arbiter = RadioArbiter()
        key = make_logical_key(topic="proactive", text="Fuel save.")
        u = Utterance(
            text="Fuel save.",
            priority=PRIORITY_CONVERSATION,
            audio=AUDIO_DYNAMIC,
            topic="proactive",
            logical_key=key,
        )
        self.assertTrue(arbiter.submit(u, duration_s=1.0).granted)
        arbiter.finish(arbiter._active.token_id)
        dup = arbiter.submit(u, duration_s=1.0)
        self.assertFalse(dup.granted)
        self.assertEqual(dup.reason, "duplicate_logical")

    def test_whisper_prompt_leak_silent_gate(self) -> None:
        leak = "Formula 1 team radio in English. Box, pit, undercut overcut tyres compound."
        self.assertEqual(evaluate_transcript_gate(leak), "")

    def test_training_corrected_to_raining(self) -> None:
        parsed = understand("Is he training?")
        self.assertEqual(parsed.intent, "CURRENT_WEATHER")

    def test_rival_lap_delta_intent(self) -> None:
        q = "Time difference between my last lap and the car behind's last lap?"
        self.assertEqual(understand(q).intent, "RIVAL_LAP_DELTA")

    def test_fastest_lap_race_intent(self) -> None:
        self.assertEqual(
            understand("Fastest lap of the race until now?").intent,
            "FASTEST_LAP",
        )


if __name__ == "__main__":
    unittest.main()