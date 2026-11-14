"""Package C: in-memory radio arbiter."""
from __future__ import annotations

import unittest

from telemetry.engineer_v2.arbiter import RadioArbiter
from telemetry.engineer_v2.contract import (
    AUDIO_DYNAMIC,
    AUDIO_RECORDED,
    PRIORITY_COMMENTARY,
    PRIORITY_CONVERSATION,
    PRIORITY_CRITICAL,
    Utterance,
    make_logical_key,
)


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class ArbiterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.arbiter = RadioArbiter(clock=self.clock, engineer_voice_id="voice-a")

    def _utterance(
        self,
        text: str,
        *,
        priority: int,
        audio: str = AUDIO_DYNAMIC,
        topic: str = "test",
    ) -> Utterance:
        return Utterance(
            text=text,
            priority=priority,
            audio=audio,
            topic=topic,
            logical_key=make_logical_key(topic=topic, text=text),
        )

    def test_priority_20_interrupted_by_priority_40(self) -> None:
        talk = self._utterance("Copy.", priority=PRIORITY_CONVERSATION, topic="talkback")
        sc = self._utterance(
            "Safety car.",
            priority=PRIORITY_CRITICAL,
            audio=AUDIO_RECORDED,
            topic="track",
        )
        first = self.arbiter.submit(talk, duration_s=5.0)
        self.assertTrue(first.granted)
        self.assertEqual(self.arbiter.active_count(), 1)
        second = self.arbiter.submit(sc, duration_s=2.0)
        self.assertTrue(second.granted)
        self.assertTrue(second.preempted)
        self.assertEqual(self.arbiter._active.utterance.text, "Safety car.")

    def test_critical_played_once_duplicate_denied(self) -> None:
        sc = Utterance(
            text="Safety car.",
            priority=PRIORITY_CRITICAL,
            audio=AUDIO_RECORDED,
            topic="track",
            logical_key=make_logical_key(topic="track", action="safety_car", text="Safety car."),
        )
        one = self.arbiter.submit(sc, duration_s=2.0)
        self.assertTrue(one.granted)
        dup = self.arbiter.submit(sc, duration_s=2.0)
        self.assertFalse(dup.granted)
        self.assertEqual(dup.reason, "duplicate_logical")

    def test_critical_redeploy_after_clear_not_denied(self) -> None:
        first = Utterance(
            text="Safety car.",
            priority=PRIORITY_CRITICAL,
            audio=AUDIO_RECORDED,
            topic="track",
            logical_key=make_logical_key(
                topic="track", action="green->safety_car", text="Safety car."
            ),
        )
        clear = Utterance(
            text="Track clear. Green flag.",
            priority=PRIORITY_CRITICAL,
            audio=AUDIO_RECORDED,
            topic="track",
            logical_key=make_logical_key(
                topic="track", action="safety_car->clear", text="Track clear. Green flag."
            ),
        )
        second = Utterance(
            text="Safety car.",
            priority=PRIORITY_CRITICAL,
            audio=AUDIO_RECORDED,
            topic="track",
            logical_key=make_logical_key(
                topic="track",
                action="clear->safety_car",
                text="Safety car.",
            ),
        )
        self.assertTrue(self.arbiter.submit(first, duration_s=1.0).granted)
        self.clock.advance(2.0)
        self.arbiter.tick()
        self.assertTrue(self.arbiter.submit(clear, duration_s=1.0).granted)
        self.clock.advance(2.0)
        self.arbiter.tick()
        redeploy = self.arbiter.submit(second, duration_s=1.0)
        self.assertTrue(redeploy.granted)

    def test_no_overlapping_active_tokens(self) -> None:
        a = self._utterance("Line A", priority=PRIORITY_COMMENTARY)
        b = self._utterance("Line B", priority=PRIORITY_COMMENTARY)
        self.arbiter.submit(a, duration_s=3.0)
        self.assertEqual(self.arbiter.active_count(), 1)
        self.arbiter.submit(b, duration_s=3.0)
        self.assertEqual(self.arbiter.active_count(), 1)
        self.clock.advance(4.0)
        self.arbiter.tick()
        self.assertEqual(self.arbiter.active_count(), 1)

    def test_equal_priority_queues(self) -> None:
        first = self._utterance("One", priority=PRIORITY_CONVERSATION, topic="a")
        second = self._utterance("Two", priority=PRIORITY_CONVERSATION, topic="b")
        r1 = self.arbiter.submit(first, duration_s=5.0)
        r2 = self.arbiter.submit(second, duration_s=5.0)
        self.assertTrue(r1.granted)
        self.assertFalse(r2.granted)
        self.assertTrue(r2.queued)
        self.assertEqual(len(self.arbiter._queue), 1)

    def test_voice_mismatch_rejects_dynamic(self) -> None:
        line = self._utterance("Answer.", priority=PRIORITY_CONVERSATION)
        decision = self.arbiter.submit(line, voice_id="other-voice")
        self.assertFalse(decision.granted)
        self.assertEqual(decision.reason, "voice_mismatch")


if __name__ == "__main__":
    unittest.main()