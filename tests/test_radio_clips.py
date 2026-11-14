"""Which recorded radio lines say the engineer's calls. No audio is rendered here."""
import hashlib
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from telemetry import radio_clips
from telemetry.phase9_radio import BY_ID, register_clips
from telemetry.live_message_feed import publish_live_message, read_live_messages
from telemetry.radio_importance import TRACK_LINES, score_importance


def _all_plans():
    plans = []
    for code in ("box", "tyres_limit", "pace_hold", "manage_watch", "repair:front wing"):
        plans.append(radio_clips.clips_for(code, ""))
    for kind in TRACK_LINES:
        plans.append(radio_clips.clips_for(f"track:{kind}", ""))
    for action in ("BOX", "STAY_OUT", "STAND_BY", "stand_by"):
        plans.append(radio_clips.clips_for(f"track:decision:{action}", ""))
    plans.append(radio_clips.clips_for("behind_close", "Car behind is closing. Gap is 2.4 seconds."))
    plans.append(radio_clips.clips_for("window", "Pit window is close. Gap ahead is 21.5 seconds."))
    return plans


class ClipChoiceTests(unittest.TestCase):
    def test_every_call_the_engineer_speaks_has_a_recorded_line(self) -> None:
        for plan in _all_plans():
            self.assertTrue(plan)

    def test_calls_that_are_never_spoken_have_none(self) -> None:
        for code in ("quiet", "pace_noise", "behind_gain", "", None, "track:decision:other"):
            self.assertIsNone(radio_clips.clips_for(code, "A tenth off the last lap."))

    def test_the_call_picks_the_matching_line(self) -> None:
        self.assertEqual(radio_clips.clips_for("track:sc_deployed"), [{"message": "FLAG_002"}])
        self.assertEqual(radio_clips.clips_for("track:red_flag"), [{"message": "FLAG_006"}])
        self.assertEqual(radio_clips.clips_for("track:decision:BOX"), [{"message": "PIT_002"}])
        self.assertEqual(radio_clips.clips_for("track:decision:STAY_OUT"), [{"message": "PIT_003"}])
        self.assertEqual(radio_clips.clips_for("box"), [{"message": "PIT_002"}])
        self.assertEqual(radio_clips.clips_for("push"), [{"message": "PACE_008"}])
        self.assertEqual(radio_clips.clips_for("manage_tyres"), [{"message": "TYRE_007"}])
        self.assertEqual(radio_clips.clips_for("manage_fuel"), [{"message": "FUEL_004"}])
        self.assertEqual(radio_clips.clips_for("fuel_critical"), [{"message": "FUEL_007"}])
        attack = radio_clips.clips_for("attack", "Car ahead is within range. Gap ahead is 1.2 seconds.")
        self.assertEqual(attack[-1], {"template": "GAP_AHEAD", "values": {"gap": 1.2}})

    def test_the_gap_spoken_is_the_gap_in_the_call(self) -> None:
        plan = radio_clips.clips_for("behind_close", "Car behind is closing. Gap is 2.4 seconds.")
        self.assertEqual(plan[-1], {"template": "GAP_BEHIND", "values": {"gap": 2.4}})
        plan = radio_clips.clips_for("window", "Pit window is close. Gap ahead is 21.5 seconds.")
        self.assertEqual(plan[-1], {"template": "GAP_AHEAD", "values": {"gap": 21.5}})

    def test_a_gap_call_without_a_number_is_not_guessed(self) -> None:
        self.assertIsNone(radio_clips.clips_for("behind_close", "Car behind is closing."))

    def test_a_plan_is_a_copy(self) -> None:
        radio_clips.clips_for("box")[0]["message"] = "X"
        self.assertEqual(radio_clips.clips_for("box"), [{"message": "PIT_002"}])

    def test_the_engineers_own_codes_all_resolve(self) -> None:
        loud = score_importance(action="BOX")
        self.assertEqual(radio_clips.clips_for(loud["code"], loud["line"]), [{"message": "PIT_002"}])
        tyres = score_importance(action="STAY_OUT", wear_delta=2.5, tyre_age=15)
        self.assertEqual(tyres["code"], "tyres_limit")
        self.assertEqual(radio_clips.clips_for(tyres["code"], tyres["line"]), [{"message": "TYRE_008"}])


class RecordedLibraryTests(unittest.TestCase):
    def test_every_line_used_is_in_the_recorded_library(self) -> None:
        messages = radio_clips.clips_root() / "messages.json"
        if not messages.exists():
            self.skipTest("ElevenLabs-Radio project not found")
        raw = json.loads(messages.read_text(encoding="utf-8"))
        rows = raw["messages"] if isinstance(raw, dict) else raw
        ids = {row["id"] for row in rows}
        for plan in _all_plans():
            for item in plan:
                if "message" in item:
                    self.assertIn(item["message"], ids)

    def test_a_failed_load_does_not_disable_later_attempts(self) -> None:
        clips = radio_clips.RadioClips(Path("does-not-exist-radio-library"))
        self.assertIsNone(clips.render_wav([{"message": "PIT_002"}]))
        self.assertEqual(clips.load_attempts, 1)
        self.assertIsNone(clips.render_wav([{"message": "PIT_002"}]))
        self.assertEqual(clips.load_attempts, 1)
        clips._retry_after = 0
        self.assertIsNone(clips.render_wav([{"message": "PIT_002"}]))
        self.assertEqual(clips.load_attempts, 2)
        self.assertFalse(clips.status()["ready"])

    def test_a_missing_extra_does_not_drop_the_box_clip(self) -> None:
        clips = radio_clips.RadioClips(Path("does-not-exist-radio-library"))
        seen: list = []

        def render(plan):
            seen.append(plan)
            if plan == [{"message": "PIT_002"}]:
                return b"RIFFpit"
            return None

        clips._render_cached = render  # type: ignore[method-assign]
        wav = clips.render_wav(
            [{"message": "PIT_002"}, {"template": "GAP_AHEAD", "values": {"gap": 1.2}}, {"message": "NO_SUCH"}]
        )
        self.assertEqual(wav, b"RIFFpit")
        self.assertEqual(seen[0][0], {"message": "PIT_002"})
        self.assertEqual(seen[1], [{"message": "PIT_002"}])

    def test_a_missing_folder_means_no_audio_not_a_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clips = radio_clips.RadioClips(Path(tmp))
            self.assertIsNone(clips.render_wav([{"message": "PIT_002"}]))
            self.assertFalse(clips.status()["ready"])

    def test_a_bad_plan_is_refused(self) -> None:
        clips = radio_clips.RadioClips(Path("does-not-exist"))
        for plan in (None, [], "PIT_002", [{}] * 7):
            self.assertIsNone(clips.render_wav(plan))


class HoldingAckRadioRootTests(unittest.TestCase):
    def _radio_root_fixture(self, root: Path) -> None:
        row = BY_ID["PHASE9_ACK_001"]
        audio = root / "audio" / row["filename"]
        audio.parent.mkdir(parents=True, exist_ok=True)
        data = b"phase9-holding-ack-fixture"
        audio.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        meta = root / "metadata" / "phase9_radio.json"
        meta.parent.mkdir(parents=True, exist_ok=True)
        meta.write_text(
            json.dumps(
                {
                    "messages": {
                        "PHASE9_ACK_001": {
                            "available": True,
                            "filename": row["filename"],
                            "sha256": digest,
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

    def test_holding_ack_registered_from_radio_root_renders(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._radio_root_fixture(root)
            engine = types.SimpleNamespace(messages={}, message_entries={})
            self.assertEqual(register_clips(engine, root), 1)
            self.assertIn("PHASE9_ACK_001", engine.messages)

            clips = radio_clips.RadioClips(root)

            def fake_render(plan):  # type: ignore[no-untyped-def]
                if plan == [{"message": "PHASE9_ACK_001"}] and "PHASE9_ACK_001" in engine.messages:
                    return b"RIFFack"
                return None

            clips._engine = engine
            clips._mods = (object(), object(), object(), {})
            clips._render_cached = fake_render  # type: ignore[method-assign]
            wav = clips.render_wav([{"message": "PHASE9_ACK_001"}])
            self.assertEqual(wav, b"RIFFack")

    def test_register_phase9_passes_radio_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._radio_root_fixture(root)
            engine = types.SimpleNamespace(messages={}, message_entries={})
            clips = radio_clips.RadioClips(root)
            clips._engine = engine
            seen: list = []

            def capture(eng, reg_root=None):  # type: ignore[no-untyped-def]
                seen.append(reg_root)
                return register_clips(eng, reg_root)

            with mock.patch("telemetry.phase9_radio.register_clips", side_effect=capture):
                with mock.patch("telemetry.phase9_radio.radio_root", return_value=root):
                    clips._register_phase9()
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0], root)
            self.assertIn("PHASE9_ACK_001", engine.messages)


class FeedCarriesClipsTests(unittest.TestCase):
    def test_the_message_keeps_its_recorded_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "live_messages.json"
            publish_live_message(
                lap_number=3, text="Box, box.", session_uid=1, clips=[{"message": "PIT_002"}], path=path
            )
            publish_live_message(lap_number=4, text="Quiet.", session_uid=1, path=path)
            first, second = read_live_messages(path)["messages"]
            self.assertEqual(first["clips"], [{"message": "PIT_002"}])
            self.assertNotIn("clips", second)


if __name__ == "__main__":
    unittest.main()
