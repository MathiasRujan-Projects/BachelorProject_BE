"""The recorded radio grows: a line GPT finds missing is checked, recorded and kept. No network, no credits."""
import json
import os
import shutil
import sys
import types
import unittest
from unittest import mock

from telemetry import radio_grow, radio_orchestrator as ro
from telemetry.radio_clips import RadioClips, clips_root

ROOT = clips_root()
HAVE_LIBRARY = (ROOT / "radio_assembly" / "extra_lines.py").is_file() and (ROOT / "audio" / "PIT" / "PIT_002.mp3").is_file()
CATALOG_TEXTS = ["Box this lap. Box, box.", "Gap is closing."]
GOOD = {"text": "Brake a touch earlier into the hairpin.", "category": "PACE", "priority": 3}


@unittest.skipUnless(HAVE_LIBRARY, "ElevenLabs-Radio library not found")
class ProposalTests(unittest.TestCase):
    def setUp(self) -> None:
        radio_grow.reset_for_tests()
        self.sent: list = []

    def ask(self, proposals, **kw):
        return radio_grow.request(proposals, catalog_texts=CATALOG_TEXTS, reason="x", submit=self.sent.append, **kw)

    def test_a_good_line_is_queued(self) -> None:
        queued = self.ask([GOOD])
        self.assertEqual(self.sent, queued)
        self.assertEqual(queued[0]["category"], "PACE")

    def test_a_number_a_unit_or_a_copy_is_never_recorded(self) -> None:
        for bad in (
            {**GOOD, "text": "Gap is 2 seconds."},
            {**GOOD, "text": "Two seconds to the car ahead."},
            {**GOOD, "text": "Fuel is down by a kilogram."},
            {**GOOD, "text": "Box this lap. Box, box."},
            {**GOOD, "category": "NOPE"},
            {**GOOD, "priority": 5},
            {**GOOD, "text": "Visit http://x.y now."},
            "not an object",
        ):
            self.assertEqual(self.ask([bad]), [], bad)
        self.assertEqual(self.sent, [])

    def test_the_same_line_is_not_queued_twice(self) -> None:
        self.ask([GOOD])
        self.assertEqual(self.ask([GOOD]), [])

    def test_a_run_is_limited(self) -> None:
        for text in ("Keep the rear stable through the esses.", "Hold the inside line out of the chicane.", "Lift early before the long left."):
            self.assertEqual(len(self.ask([{**GOOD, "text": text}])), 1)
        self.assertEqual(self.ask([{**GOOD, "text": "Short shift out of the final corner."}]), [])

    def test_it_can_be_switched_off(self) -> None:
        with mock.patch.dict(os.environ, {"F1_RADIO_GROW": "0"}):
            self.assertEqual(self.ask([GOOD]), [])

    def test_garbage_is_ignored(self) -> None:
        for junk in (None, "text", 5, {}, []):
            self.assertEqual(self.ask(junk), [])


class RecordTests(unittest.TestCase):
    def setUp(self) -> None:
        radio_grow.reset_for_tests()
        self.job = {**GOOD, "reason": "behind_close"}

    def test_the_generator_is_asked_with_the_checked_text_and_the_confirmation(self) -> None:
        seen = []

        def run(cmd, **kw):
            seen.append((cmd, kw))
            return types.SimpleNamespace(returncode=0, stdout='{"id": "PACE_G01"}\n', stderr="")

        with mock.patch.dict(os.environ, {"F1_RADIO_GEN_PYTHON": sys.executable}):
            self.assertTrue(radio_grow.record(self.job, run=run))
        cmd, kw = seen[0]
        self.assertEqual(cmd[1], "generate_extra.py")
        self.assertIn("--confirm", cmd)
        self.assertEqual(cmd[cmd.index("--text") + 1], GOOD["text"])
        self.assertEqual(kw["cwd"], str(ROOT))
        self.assertNotIn("ELEVENLABS", " ".join(cmd))

    def test_a_refused_or_failed_recording_is_not_a_crash(self) -> None:
        def run(cmd, **kw):
            return types.SimpleNamespace(returncode=3, stdout="", stderr="refused: too many")

        with mock.patch.dict(os.environ, {"F1_RADIO_GEN_PYTHON": sys.executable}):
            self.assertFalse(radio_grow.record(self.job, run=run))

    def test_without_the_elevenlabs_python_nothing_is_sent(self) -> None:
        def run(*a, **k):
            raise AssertionError("must not run")

        with mock.patch.dict(os.environ, {"F1_RADIO_GEN_PYTHON": r"C:\does\not\exist.exe"}):
            self.assertFalse(radio_grow.record(self.job, run=run))


@unittest.skipUnless(HAVE_LIBRARY, "ElevenLabs-Radio library not found")
class LibraryTests(unittest.TestCase):
    """A recorded extra line plays like any other. A copy of a real clip stands in for the recording."""

    ID = "PIT_G99"

    def setUp(self) -> None:
        sys.path.insert(0, str(ROOT)) if str(ROOT) not in sys.path else None
        from radio_assembly import extra_lines

        self.extra = extra_lines
        self.ledger = extra_lines.ledger_path(ROOT)
        self.saved = self.ledger.read_bytes() if self.ledger.is_file() else None
        self.mp3 = ROOT / "audio" / "GENERATED" / f"{self.ID}.mp3"
        self.mp3.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "audio" / "PIT" / "PIT_002.mp3", self.mp3)
        manifest = json.loads((ROOT / "metadata" / "manifest.json").read_text(encoding="utf-8"))
        self.signature = manifest["settings_signature"]
        self.write_ledger(self.signature)

    def tearDown(self) -> None:
        if self.saved is None:
            self.ledger.unlink(missing_ok=True)
        else:
            self.ledger.write_bytes(self.saved)
        self.mp3.unlink(missing_ok=True)
        try:
            self.mp3.parent.rmdir()
        except OSError:
            pass

    def write_ledger(self, signature, sha=None) -> None:
        lines = [] if self.saved is None else json.loads(self.saved.decode("utf-8"))["lines"]
        lines.append(
            {
                "id": self.ID, "category": "PIT", "priority": 3, "text": "Stay patient, the stop comes soon.",
                "filename": f"GENERATED/{self.ID}.mp3", "sha256": sha or self.extra.sha256_of(self.mp3),
                "settings_signature": signature,
            }
        )
        self.extra.save_ledger(ROOT, {"schema_version": 1, "lines": lines})

    def test_the_new_line_plays_and_is_described(self) -> None:
        radio = RadioClips()
        self.assertIn(self.ID, [e["id"] for e in radio.generated_lines()])
        self.assertTrue(radio.render_wav([{"message": self.ID}]).startswith(b"RIFF"))
        self.assertEqual(radio.describe([{"message": self.ID}]), "Stay patient, the stop comes soon.")

    def test_a_line_added_while_running_is_picked_up(self) -> None:
        radio = RadioClips()
        self.ledger.unlink()
        self.assertTrue(radio.generated_lines() == [] or self.ID not in [e["id"] for e in radio.generated_lines()])
        self.write_ledger(self.signature)
        self.assertIn(self.ID, [e["id"] for e in radio.generated_lines()])

    def test_a_line_in_another_voice_or_with_a_changed_file_is_not_used(self) -> None:
        self.write_ledger("some-other-voice-settings")
        self.assertNotIn(self.ID, [e["id"] for e in RadioClips().generated_lines()])
        self.mp3.write_bytes(b"ID3changed")
        self.write_ledger(self.signature, sha="0" * 64)
        self.assertNotIn(self.ID, [e["id"] for e in RadioClips().generated_lines()])

    def test_gpt_can_choose_the_new_line(self) -> None:
        from telemetry.radio_clips import shared

        shared()._ledger_stamp = None  # the shared radio reads the ledger again
        catalog = ro.catalog_now()
        self.assertIn(self.ID, [m["id"] for m in catalog["messages"]])
        plan = ro.check_plan([{"message": self.ID}], [{"message": "PIT_002"}], {}, catalog, shared().template_slots())
        self.assertEqual([i["message"] for i in plan], ["PIT_002", self.ID])


class OrchestratorProposalTests(unittest.TestCase):
    def test_a_proposal_goes_to_the_library_and_the_call_still_plays(self) -> None:
        from tests.test_radio_orchestrator import _radio

        reply = {
            "choices": [
                {"message": {"content": json.dumps({"plan": [{"message": "PIT_002"}], "propose": [GOOD]})}}
            ]
        }

        def post(url, body, key, timeout=0):
            return reply

        if ro.load_catalog() is None:
            self.skipTest("ElevenLabs-Radio catalog not found")
        ro._failures = 0
        ro._paused_until = 0.0
        radio = _radio()
        plan = [{"message": "TRAFFIC_003"}, {"template": "GAP_BEHIND", "from": {"gap": "gap_behind"}}]
        reply["choices"][0]["message"]["content"] = json.dumps({"plan": plan, "propose": [GOOD]})
        with mock.patch.object(radio_grow, "request") as grow:
            out = ro.orchestrate(radio, kind="lap_radio", post=post, key="k")
        self.assertEqual(out["planner"], "gpt")
        self.assertEqual(out["clips"][0], {"message": "TRAFFIC_003"})
        grow.assert_called_once()
        self.assertEqual(grow.call_args.args[0], [GOOD])

        def fail_if_called(*_a, **_k):
            raise AssertionError("critical radio must not wait for GPT")

        box = {"lap": 20, "radio_code": "box", "radio_line": "Box this lap.", "importance": 5, "action": "BOX"}
        ruled = ro.orchestrate(box, kind="lap_radio", post=fail_if_called, key="k")
        self.assertEqual(ruled["planner"], "rules")
        self.assertEqual(ruled["clips"], [{"message": "PIT_002"}])


if __name__ == "__main__":
    unittest.main()
