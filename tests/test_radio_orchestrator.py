"""GPT chooses the recorded lines. Its plan is checked, and the rules play when it fails. No network."""
import json
import unittest

from telemetry import radio_orchestrator as ro
from telemetry.radio_voice import RadioVoiceError


def _radio(**extra):
    base = {
        "lap": 20,
        "radio_code": "behind_close",
        "radio_line": "Car behind is closing. Gap is 2.4 seconds.",
        "importance": 4,
        "action": "DEFEND",
        "reasons": [{"code": "behind_close"}],
        "gaps": {"ahead_ms": 21500.0, "behind_ms": 2400.0},
        "tyres": {"wear_avg_end": 48.0},
        "forecast": {"available": True, "fuel_laps_left": 12.8, "fuel_margin_laps": 0.3},
        "strategy": {"available": True, "total_laps": 56, "pit_window": {"first_lap": 23, "last_lap": 25}},
    }
    base.update(extra)
    return base


def _reply(plan):
    return {"choices": [{"message": {"content": json.dumps({"plan": plan})}}]}


def _gpt(plan):
    calls = []

    def post(url, body, key, timeout=0):
        calls.append(body)
        return _reply(plan)

    post.calls = calls
    return post


class SnapshotTests(unittest.TestCase):
    def test_only_numbers_that_exist_are_offered(self) -> None:
        snap = ro.snapshot_from_brief(_radio())
        self.assertEqual(snap["gap_behind"], 2.4)
        self.assertEqual(snap["gap_ahead"], 21.5)
        self.assertEqual(snap["tyre_wear"], 48.0)
        self.assertEqual(snap["fuel_laps_left"], 12.8)
        self.assertEqual(snap["pit_window_open_lap"], 23)
        self.assertEqual(snap["laps_remaining"], 36)

    def test_missing_values_are_absent_not_zero(self) -> None:
        snap = ro.snapshot_from_brief({"lap": 5, "gaps": {"ahead_ms": None, "behind_ms": None}})
        self.assertEqual(snap, {})

    def test_a_zero_gap_is_not_a_gap(self) -> None:
        snap = ro.snapshot_from_brief(_radio(gaps={"ahead_ms": 0.0, "behind_ms": 0.0}))
        self.assertNotIn("gap_ahead", snap)
        self.assertNotIn("gap_behind", snap)

    def test_a_pit_window_already_open_is_not_announced(self) -> None:
        brief = _radio(strategy={"available": True, "total_laps": 56, "pit_window": {"first_lap": 18}})
        self.assertNotIn("pit_window_open_lap", ro.snapshot_from_brief(brief))


@unittest.skipUnless(ro.load_catalog(), "ElevenLabs-Radio catalog not found")
class PlanCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        from telemetry.radio_clips import shared

        self.catalog = ro.load_catalog()
        self.slots = shared().template_slots()
        if not self.slots:
            self.skipTest("recorded radio not available")
        self.snap = ro.snapshot_from_brief(_radio())
        self.rule = [{"message": "PIT_002"}]

    def check(self, plan, rule=None):
        return ro.check_plan(plan, rule if rule is not None else self.rule, self.snap, self.catalog, self.slots)

    def test_a_snapshot_field_used_as_the_slot_name_is_accepted(self) -> None:
        items = self.check([{"message": "PIT_002"}, {"template": "GAP_BEHIND", "from": {"gap_behind": "gap_behind"}}])
        self.assertEqual(items[1], {"template": "GAP_BEHIND", "values": {"gap": 2.4}})

    def test_numbers_come_from_the_snapshot_never_from_the_plan(self) -> None:
        items = self.check([{"message": "PIT_002"}, {"template": "GAP_BEHIND", "from": {"gap": "gap_behind"}}])
        self.assertEqual(items[1], {"template": "GAP_BEHIND", "values": {"gap": 2.4}})

    def test_a_number_written_by_gpt_is_refused(self) -> None:
        with self.assertRaises(ro.PlanRejected):
            self.check([{"message": "PIT_002"}, {"template": "GAP_BEHIND", "from": {"gap": 1.0}}])

    def test_a_field_the_snapshot_lacks_is_refused(self) -> None:
        self.snap.pop("gap_behind")
        with self.assertRaises(ro.PlanRejected):
            self.check([{"template": "GAP_BEHIND"}])

    def test_another_race_rule_line_is_refused(self) -> None:
        with self.assertRaises(ro.PlanRejected):
            self.check([{"message": "PIT_002"}, {"message": "FLAG_006"}])

    def test_unknown_ids_and_extra_keys_are_refused(self) -> None:
        for bad in ([{"message": "NOPE_9"}], [{"template": "NOPE"}], [{"message": "RACE_001", "x": 1}], [], "text", None):
            with self.assertRaises(ro.PlanRejected):
                self.check(bad)

    def test_the_call_itself_is_always_said(self) -> None:
        items = self.check([{"message": "COMMS_003"}])
        self.assertEqual(items[0], {"message": "PIT_002"})

    def test_the_number_the_call_carries_is_always_said(self) -> None:
        rule = [{"message": "TRAFFIC_003"}, {"template": "GAP_BEHIND", "values": {"gap": 2.4}}]
        items = self.check([{"message": "TRAFFIC_003"}, {"message": "TRAFFIC_004"}], rule)
        self.assertEqual(items[-1], {"template": "GAP_BEHIND", "values": {"gap": 2.4}})

    def test_too_many_items_or_repeats_are_refused(self) -> None:
        with self.assertRaises(ro.PlanRejected):
            self.check([{"message": "PIT_002"}] * 2)
        with self.assertRaises(ro.PlanRejected):
            self.check([{"message": m} for m in ("PIT_002", "RACE_001", "RACE_002", "RACE_003", "RACE_004")])


@unittest.skipUnless(ro.load_catalog(), "ElevenLabs-Radio catalog not found")
class OrchestrateTests(unittest.TestCase):
    def setUp(self) -> None:
        ro._failures = 0
        ro._paused_until = 0.0

    def test_gpt_adds_a_line_and_a_number_from_the_snapshot(self) -> None:
        post = _gpt([{"message": "TRAFFIC_003"}, {"template": "GAP_BEHIND"}, {"message": "TRAFFIC_004"}])
        out = ro.orchestrate(_radio(), kind="lap_radio", post=post, key="k")
        if out["planner"] != "gpt":
            self.skipTest("recorded radio not available")
        self.assertEqual(out["clips"][1], {"template": "GAP_BEHIND", "values": {"gap": 2.4}})
        self.assertIn("Gap behind is 2.4 seconds.", out["text"])
        self.assertIn("Defend your position.", out["text"])
        self.assertEqual(len(post.calls), 1)

    def test_the_prompt_carries_the_call_and_only_real_numbers(self) -> None:
        post = _gpt([{"message": "TRAFFIC_003"}])
        ro.orchestrate(_radio(), kind="lap_radio", post=post, key="k")
        body = json.loads(post.calls[0]["messages"][1]["content"].split("\nReturn")[0])
        self.assertEqual(body["call"]["code"], "behind_close")
        self.assertEqual(body["must_play"], ["TRAFFIC_003", "GAP_BEHIND"])
        self.assertEqual(body["snapshot"]["gap_behind"], 2.4)

    def test_a_bad_plan_falls_back_to_the_rule_lines(self) -> None:
        out = ro.orchestrate(_radio(), kind="lap_radio", post=_gpt([{"message": "NOPE_9"}]), key="k")
        self.assertEqual(out["planner"], "rules")
        self.assertEqual(out["clips"][0], {"message": "TRAFFIC_003"})

    def test_a_number_the_snapshot_lacks_falls_back(self) -> None:
        radio = _radio(tyres={})
        out = ro.orchestrate(radio, kind="lap_radio", post=_gpt([{"message": "TRAFFIC_003"}, {"template": "TYRE_WEAR"}]), key="k")
        self.assertEqual(out["planner"], "rules")

    def test_a_number_the_radio_cannot_say_falls_back(self) -> None:
        radio = _radio(forecast={"available": True, "fuel_laps_left": 12.0, "fuel_margin_laps": 60.0})
        out = ro.orchestrate(radio, kind="lap_radio", post=_gpt([{"message": "TRAFFIC_003"}, {"template": "FUEL_MARGIN"}]), key="k")
        self.assertEqual(out["planner"], "rules")

    def test_a_failing_gpt_never_silences_the_radio(self) -> None:
        def down(*a, **k):
            raise RadioVoiceError(502, "OpenAI request failed")

        out = ro.orchestrate(_radio(), kind="lap_radio", post=down, key="k")
        self.assertEqual(out["planner"], "rules")
        self.assertTrue(out["clips"])

    def test_gpt_pauses_after_repeated_failures(self) -> None:
        def down(*a, **k):
            raise RadioVoiceError(502, "OpenAI request failed")

        for _ in range(ro.FAILURES_BEFORE_PAUSE):
            ro.orchestrate(_radio(), kind="lap_radio", post=down, key="k")
        post = _gpt([{"message": "TRAFFIC_003"}])
        out = ro.orchestrate(_radio(), kind="lap_radio", post=post, key="k")
        self.assertEqual(out["planner"], "rules")
        self.assertEqual(post.calls, [])

    def test_box_stays_on_the_recorded_line(self) -> None:
        post = _gpt([{"message": "COMMS_003"}])
        radio = _radio(radio_code="box", radio_line="Box this lap.", action="BOX", importance=5)
        out = ro.orchestrate(radio, kind="lap_radio", post=post, key="k")
        self.assertEqual(out["planner"], "rules")
        self.assertEqual(out["clips"], [{"message": "PIT_002"}])
        self.assertEqual(post.calls, [])

    def test_race_control_is_not_delayed_by_gpt(self) -> None:
        post = _gpt([{"message": "FLAG_002"}])
        radio = _radio(radio_code="track:sc_deployed", radio_line="Safety car deployed. Stand by.")
        out = ro.orchestrate(radio, kind="track", post=post, key="k")
        self.assertEqual(out["planner"], "rules")
        self.assertEqual(out["clips"], [{"message": "FLAG_002"}])
        self.assertEqual(post.calls, [])

    def test_no_key_means_the_rule_lines(self) -> None:
        post = _gpt([{"message": "TRAFFIC_003"}])
        import telemetry.radio_orchestrator as mod

        original = mod.api_key
        mod.api_key = lambda: None
        try:
            out = ro.orchestrate(_radio(), kind="lap_radio", post=post)
        finally:
            mod.api_key = original
        self.assertEqual(out["planner"], "rules")
        self.assertEqual(post.calls, [])

    def test_a_call_with_no_recorded_line_is_left_to_the_text_voice(self) -> None:
        out = ro.orchestrate(_radio(radio_code="pace_noise"), kind="lap_radio", post=_gpt([{"message": "RACE_001"}]), key="k")
        self.assertIsNone(out["clips"])
        self.assertEqual(out["planner"], "rules")


if __name__ == "__main__":
    unittest.main()
