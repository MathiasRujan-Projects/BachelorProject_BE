"""Build 2.3 orchestrator — structured context, guards, derived metrics, regen."""
from __future__ import annotations

import copy
import os
import unittest
from dataclasses import replace
from unittest import mock

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ["F1_ENGINEER_V2_RULES_FAST"] = "0"

from telemetry.engineer_v2.context import RaceContextBuilder, frame_inputs, load_mock_session
from telemetry.engineer_v2.contract import REFERENT_CAR_AHEAD, REFERENT_CAR_BEHIND, Dialogue, Fact
from telemetry.engineer_v2.derived_metrics import compute_derived_metrics
from telemetry.engineer_v2.dialogue_structured_context import build_structured_dialogue_context
from telemetry.engineer_v2.orchestrator_guards import (
    guard_whatif_no_pit_order,
    tool_rows_include_hypothetical,
)
from telemetry.engineer_v2.orchestrator_prompt import (
    ORCHESTRATOR_PROMPT_VERSION,
    build_orchestrator_messages,
)
from telemetry.engineer_v2.orchestrator_radio_finalize import finalize_radio_reply
from telemetry.engineer_v2.tool_orchestrator import (
    ToolRound,
    ToolScriptLlm,
    _turn_stability_token,
    orchestrator_regen_budget_s,
    run_tool_turn,
)
from telemetry.engineer_v2.tools_registry import ToolSession, invoke_tool


def _facts(frame_id: str = "green_p6_gap_2_5"):
    frame = next(f for f in load_mock_session()["frames"] if f.get("id") == frame_id)
    telemetry, brief, shadow = frame_inputs(frame)
    return RaceContextBuilder().build(telemetry, brief, shadow), telemetry, brief, shadow


class StructuredContextTests(unittest.TestCase):
    def test_prompt_version_bumped(self) -> None:
        self.assertEqual(ORCHESTRATOR_PROMPT_VERSION, "build-2.3-orchestrator-v2")

    def test_structured_context_no_live_numbers_in_plan_or_tyres(self) -> None:
        facts, _, _, _ = _facts()
        ctx = build_structured_dialogue_context(dialogue=Dialogue(), facts=facts, question="tyres?")
        plan = ctx["current_strategy_plan"]
        self.assertNotIn("pit_window", plan)
        self.assertNotIn("target_lap", plan)
        self.assertIn("figures_via_tools_only", plan)
        tyres = ctx["tyres_snapshot_labels_only"]
        self.assertNotIn("wear_pct", tyres)
        self.assertNotIn("age_laps", tyres)

    def test_italian_and_english_scenario_hints(self) -> None:
        facts, _, _, _ = _facts()
        cases = {
            "e se restiamo fuori": "stay_out_what_if",
            "Perché restiamo fuori?": "why",
            "E dopo lo stop?": "after_stop",
            "And after the stop?": "after_stop",
        }
        for question, label in cases.items():
            ctx = build_structured_dialogue_context(dialogue=Dialogue(), facts=facts, question=question)
            self.assertEqual(ctx["scenario_under_discussion"], label)

    def test_structured_context_marks_stale_history(self) -> None:
        facts, _, _, _ = _facts()
        dlg = Dialogue()
        dlg.note_spoken("gap_ahead", text="Two point five seconds.", lap_at_turn=12)
        dlg.note_question("Gap ahead?", "car_ahead")
        ctx = build_structured_dialogue_context(dialogue=dlg, facts=facts, question="What about him?")
        replies = ctx["conversation_history"][0]["engineer_replies"]
        self.assertTrue(replies[0]["stale_for_live_numbers"])


class FrozenTurnStateTests(unittest.TestCase):
    def test_facts_and_snapshot_frozen_across_mutations(self) -> None:
        facts, telemetry, brief, shadow = _facts()
        session = ToolSession.for_turn(
            snapshot=telemetry,
            brief=brief,
            shadow=shadow,
            question="gap?",
            facts=facts,
        )
        live = facts.gap_ahead_s
        self.assertIsNotNone(live)
        facts.gap_ahead_s = replace(live, value=99.0)  # type: ignore[arg-type]
        telemetry_mut = copy.deepcopy(telemetry)
        telemetry_mut["session_time"] = float(telemetry.get("session_time") or 0) + 999
        telemetry["session_time"] = telemetry_mut["session_time"]
        r1, _ = invoke_tool("compute_derived_metrics", session, {"operation": "race_laps_remaining"})
        r2, _ = invoke_tool("compute_derived_metrics", session, {"operation": "race_laps_remaining"})
        self.assertEqual(r1.result.get("race_laps_remaining"), r2.result.get("race_laps_remaining"))
        session_frozen = session.facts
        assert session_frozen is not None
        live2 = session_frozen.gap_ahead_s
        self.assertIsNotNone(live2)
        self.assertNotEqual(float(live2.value), 99.0)  # type: ignore[union-attr]


class WhatIfGuardTests(unittest.TestCase):
    def test_hypothetical_blocks_even_with_prefetched_operational(self) -> None:
        facts, _, _, _ = _facts()
        rows = [
            {
                "name": "operational_strategy",
                "available": True,
                "result": {"data_kind": "operational", "call": "STAY_OUT"},
            },
            {
                "name": "evaluate_stop_counterfactual",
                "available": True,
                "result": {"data_kind": "hypothetical", "delta_s": 1.2},
            },
        ]
        out = guard_whatif_no_pit_order("Box this lap on the sim.", rows, facts)
        self.assertIn("what-if", out.lower())

    def test_whatif_guard_end_to_end_via_run_tool_turn(self) -> None:
        facts, telemetry, brief, shadow = _facts()

        def fake_prefetch(messages, *, names, session, deadline, tool_rows, **kwargs):
            tool_rows.append(
                {
                    "name": "operational_strategy",
                    "available": True,
                    "result": {"data_kind": "operational", "call": "STAY_OUT"},
                }
            )
            return 0.0

        script = ToolScriptLlm(
            rounds=[
                ToolRound(
                    tool_calls=[
                        {
                            "id": "cf",
                            "name": "evaluate_stop_counterfactual",
                            "arguments": {"lap": 28},
                        }
                    ]
                ),
                ToolRound(content="Box this lap, the sim says it is faster."),
            ]
        )
        with mock.patch(
            "telemetry.engineer_v2.tool_orchestrator._inject_prefetch",
            side_effect=fake_prefetch,
        ):
            result = run_tool_turn(
                "what if we box lap 28?",
                facts,
                telemetry,
                brief=brief,
                shadow=shadow,
                deadline_s=5.0,
                controller=script,
                write_trace=False,
            )
        self.assertNotIn("box this lap", result.text.lower())


class DataKindTests(unittest.TestCase):
    def test_stamps_operational_and_predicted(self) -> None:
        facts, telemetry, brief, shadow = _facts()
        session = ToolSession.for_turn(
            snapshot=telemetry,
            brief=brief,
            shadow=shadow,
            question="plan?",
            facts=facts,
        )
        op, _ = invoke_tool("pit_window", session, {})
        self.assertEqual((op.result or {}).get("data_kind"), "operational")
        pred, _ = invoke_tool("next_lap_predictions", session, {})
        self.assertEqual((pred.result or {}).get("data_kind"), "predicted")


class DerivedMetricsTests(unittest.TestCase):
    def test_unavailable_reports_not_in_tool(self) -> None:
        facts, telemetry, brief, shadow = _facts()
        session = ToolSession.for_turn(
            snapshot=telemetry,
            brief=brief,
            shadow=shadow,
            question="catch?",
            facts=facts,
        )
        report, _ = invoke_tool(
            "compute_derived_metrics",
            session,
            {"operation": "laps_to_catch", "side": "ahead", "gap_s": None, "gap_trend_per_lap_s": 0.0},
        )
        self.assertFalse(report.available)

    def test_parallel_identical_calls_hit_cache_once(self) -> None:
        facts, telemetry, brief, shadow = _facts()
        session = ToolSession.for_turn(
            snapshot=telemetry,
            brief=brief,
            shadow=shadow,
            question="laps?",
            facts=facts,
        )
        args = {"operation": "race_laps_remaining"}
        invoke_tool("compute_derived_metrics", session, args)
        invoke_tool("compute_derived_metrics", session, args)
        self.assertEqual(len(session.call_cache), 1)


class RegenerationAndFallbackTests(unittest.TestCase):
    def test_regeneration_after_grounding_violation(self) -> None:
        facts, telemetry, brief, shadow = _facts()
        script = ToolScriptLlm(
            rounds=[
                ToolRound(content="Gap is 999 seconds."),
                ToolRound(content="Gap ahead is two point five seconds."),
            ]
        )
        with mock.patch(
            "telemetry.engineer_v2.tool_orchestrator._inject_prefetch",
            return_value=0.0,
        ):
            result = run_tool_turn(
                "gap ahead?",
                facts,
                telemetry,
                brief=brief,
                shadow=shadow,
                deadline_s=5.0,
                controller=script,
                write_trace=False,
            )
        self.assertNotIn("999", result.text)

    def test_regen_failure_falls_back_with_spoken_answer(self) -> None:
        facts, telemetry, brief, shadow = _facts()
        script = ToolScriptLlm(
            rounds=[
                ToolRound(
                    tool_calls=[{"id": "1", "name": "relevant_telemetry", "arguments": {}}],
                    content="",
                ),
                ToolRound(content="Gap is 999 seconds."),
                ToolRound(content="Still 999 seconds ahead."),
            ]
        )
        with mock.patch(
            "telemetry.engineer_v2.tool_orchestrator._inject_prefetch",
            return_value=0.0,
        ):
            result = run_tool_turn(
                "gap ahead?",
                facts,
                telemetry,
                brief=brief,
                shadow=shadow,
                deadline_s=5.0,
                controller=script,
                write_trace=False,
            )
        self.assertTrue(result.text.strip())
        self.assertNotIn("999", result.text)

    def test_phase5_text_regen_path(self) -> None:
        facts, telemetry, brief, shadow = _facts()
        script = ToolScriptLlm(
            rounds=[
                ToolRound(content="Come in now."),
                ToolRound(content="Staying out, window still open."),
            ]
        )
        with mock.patch(
            "telemetry.engineer_v2.tool_orchestrator._inject_prefetch",
            return_value=0.0,
        ):
            result = run_tool_turn(
                "plan?",
                facts,
                telemetry,
                brief=brief,
                shadow=shadow,
                deadline_s=5.0,
                controller=script,
                write_trace=False,
            )
        self.assertNotIn("come in", result.text.lower())

    def test_orchestrator_regen_budget_default(self) -> None:
        self.assertGreater(orchestrator_regen_budget_s(), 0.5)


class StaleCriticalTests(unittest.TestCase):
    def test_red_flag_mid_turn_suppresses_speech(self) -> None:
        facts, telemetry, brief, shadow = _facts()
        token_start = _turn_stability_token(facts)

        class RedFlagFlip(ToolScriptLlm):
            def complete_round(self, messages, tools, *, timeout_s: float) -> ToolRound:
                out = super().complete_round(messages, tools, timeout_s=timeout_s)
                facts.safety_car = Fact(value="red", source="live_udp", fresh=True)
                return out

        script = RedFlagFlip(
            rounds=[
                ToolRound(tool_calls=[{"id": "1", "name": "relevant_telemetry", "arguments": {}}]),
                ToolRound(content="Green track, stay out."),
            ]
        )
        with mock.patch(
            "telemetry.engineer_v2.tool_orchestrator._inject_prefetch",
            return_value=0.0,
        ):
            result = run_tool_turn(
                "gap?",
                facts,
                telemetry,
                brief=brief,
                shadow=shadow,
                deadline_s=5.0,
                controller=script,
                write_trace=False,
            )
        token_end = _turn_stability_token(facts)
        self.assertNotEqual(token_start, token_end)
        self.assertIn("|red|red|", token_end)
        self.assertTrue(result.suppressed)
        self.assertEqual(result.fallback_reason, "stale_critical")
        self.assertEqual(result.text.strip(), "")

    def test_stale_critical_live_turn_skips_conversational_tts(self) -> None:
        from telemetry.engineer_v2.turn import LiveTurn

        facts, telemetry, brief, shadow = _facts()
        builder = RaceContextBuilder()
        live_holder: dict[str, object] = {"facts": facts}

        class ScDuringTurn(ToolScriptLlm):
            def complete_round(self, messages, tools, *, timeout_s: float) -> ToolRound:
                out = super().complete_round(messages, tools, timeout_s=timeout_s)
                live = live_holder["facts"]
                assert isinstance(live, type(facts))
                live.safety_car = Fact(value="sc", source="live_udp", fresh=True)
                return out

        script = ScDuringTurn(
            rounds=[
                ToolRound(tool_calls=[{"id": "1", "name": "relevant_telemetry", "arguments": {}}]),
                ToolRound(content="Gap ahead is two point five seconds."),
            ]
        )
        synth_log: list[str] = []
        orch = mock.Mock()
        orch.submit = mock.Mock(return_value={"granted": False, "event_id": "evt_test"})
        orch.publish_holding_ack = mock.Mock(return_value=None)
        orch._tts_allowed = mock.Mock(return_value=False)
        orch.set_ptt = mock.Mock(return_value=[])
        orch.suppress_holding_ack_for_answer = mock.Mock()

        def build_live() -> object:
            live_holder["facts"] = builder.build(telemetry, brief, shadow)
            return live_holder["facts"]

        turn = LiveTurn(
            snapshot_provider=lambda: telemetry,
            brief_provider=lambda: brief,
            shadow_provider=lambda: shadow,
            tool_controller=script,
            orchestrator=orch,
            answer_synth=synth_log.append,
        )
        with mock.patch.object(turn, "_load_facts", side_effect=lambda: (build_live(), telemetry)), mock.patch(
            "telemetry.engineer_v2.tool_orchestrator._inject_prefetch",
            return_value=0.0,
        ), mock.patch.dict(os.environ, {"F1_ENGINEER_V2_TOOLS": "1"}):
            outcome = turn.ask_text("gap?")
        self.assertEqual(outcome.text.strip(), "")
        self.assertEqual(outcome.reason, "stale_critical")
        self.assertEqual(synth_log, [])
        orch.submit.assert_not_called()

    def test_safety_car_change_drops_conversational_reply(self) -> None:
        facts, telemetry, brief, shadow = _facts()
        token_start = _turn_stability_token(facts)

        class ScDuringTurn(ToolScriptLlm):
            def complete_round(self, messages, tools, *, timeout_s: float) -> ToolRound:
                round_out = super().complete_round(messages, tools, timeout_s=timeout_s)
                facts.safety_car = Fact(value="sc", source="live_udp", fresh=True)
                return round_out

        script = ScDuringTurn(
            rounds=[
                ToolRound(tool_calls=[{"id": "1", "name": "relevant_telemetry", "arguments": {}}]),
                ToolRound(content="Gap ahead is two point five seconds."),
            ]
        )
        self.assertEqual(token_start, _turn_stability_token(facts))
        with mock.patch(
            "telemetry.engineer_v2.tool_orchestrator._inject_prefetch",
            return_value=0.0,
        ):
            result = run_tool_turn(
                "gap?",
                facts,
                telemetry,
                brief=brief,
                shadow=shadow,
                deadline_s=5.0,
                controller=script,
                write_trace=False,
            )
        self.assertNotEqual(_turn_stability_token(facts), token_start)
        self.assertTrue(result.suppressed)
        self.assertEqual(result.fallback_reason, "stale_critical")
        self.assertEqual(result.text.strip(), "")


class ReferentFollowUpTests(unittest.TestCase):
    def test_rival_referent_persists_and_can_change(self) -> None:
        facts, telemetry, brief, shadow = _facts()
        dlg = Dialogue()
        script1 = ToolScriptLlm(
            rounds=[
                ToolRound(tool_calls=[{"id": "1", "name": "relevant_telemetry", "arguments": {}}]),
                ToolRound(content="Two point five seconds to the car ahead."),
            ]
        )
        run_tool_turn(
            "gap ahead?",
            facts,
            telemetry,
            brief=brief,
            shadow=shadow,
            dialogue=dlg,
            deadline_s=4.0,
            controller=script1,
            write_trace=False,
        )
        self.assertEqual(dlg.last_referent, REFERENT_CAR_AHEAD)
        script2 = ToolScriptLlm(
            rounds=[
                ToolRound(tool_calls=[{"id": "1", "name": "relevant_telemetry", "arguments": {}}]),
                ToolRound(content="One point two seconds behind."),
            ]
        )
        run_tool_turn(
            "gap behind?",
            facts,
            telemetry,
            brief=brief,
            shadow=shadow,
            dialogue=dlg,
            deadline_s=4.0,
            controller=script2,
            write_trace=False,
        )
        self.assertEqual(dlg.last_referent, REFERENT_CAR_BEHIND)
        ctx = build_structured_dialogue_context(
            dialogue=dlg, facts=facts, question="What about him?"
        )
        self.assertEqual(ctx["referenced_rival"]["referent"], REFERENT_CAR_BEHIND)


class RadioFinalizeTests(unittest.TestCase):
    def test_gap_to_driver_name_unchanged(self) -> None:
        answer = "Gap ahead to Verstappen is two point five seconds."
        out = finalize_radio_reply("Gap ahead to Verstappen?", answer)
        self.assertEqual(out, answer)

    def test_obvious_echo_clause_stripped(self) -> None:
        out = finalize_radio_reply("Gap ahead?", "Gap ahead? Two point five seconds.")
        self.assertEqual(out, "Two point five seconds.")

    def test_caps_one_sentence_for_chatter_only(self) -> None:
        out = finalize_radio_reply(
            "Gap ahead?",
            "Gap ahead is two point five seconds. Tyres look stable.",
        )
        self.assertLessEqual(out.count("."), 1)

    def test_keeps_operational_box_and_compound(self) -> None:
        facts, _, _, _ = _facts()
        out = finalize_radio_reply(
            "Box?",
            "Box this lap. Mediums, target lap twelve.",
            facts=facts,
        )
        self.assertIn("box this lap", out.lower())
        self.assertIn("mediums", out.lower())
        self.assertIn("twelve", out.lower())

    def test_allows_two_sentences_on_why(self) -> None:
        out = finalize_radio_reply(
            "Why stay out?",
            "Window is still open. Tyre wear is manageable.",
        )
        self.assertGreaterEqual(out.count("."), 1)


class ConcurrentCriticalOrchestratorTests(unittest.TestCase):
    """Orchestrator-level stale drop; voice arbiter / claims unchanged (PR #90)."""

    def test_lap_tick_alone_does_not_suppress_reply(self) -> None:
        facts, telemetry, brief, shadow = _facts()
        start_lap = int(facts.live_lap.value) if facts.live_lap and facts.live_lap.value is not None else 19

        class LapTick(ToolScriptLlm):
            def complete_round(self, messages, tools, *, timeout_s: float) -> ToolRound:
                out = super().complete_round(messages, tools, timeout_s=timeout_s)
                facts.live_lap = Fact(value=start_lap + 1, source="live_udp", fresh=True)
                return out

        script = LapTick(
            rounds=[
                ToolRound(tool_calls=[{"id": "1", "name": "relevant_telemetry", "arguments": {}}]),
                ToolRound(content="Gap ahead is two point five seconds."),
            ]
        )
        token_start = _turn_stability_token(facts)
        with mock.patch(
            "telemetry.engineer_v2.tool_orchestrator._inject_prefetch",
            return_value=0.0,
        ):
            result = run_tool_turn(
                "gap?",
                facts,
                telemetry,
                brief=brief,
                shadow=shadow,
                deadline_s=5.0,
                controller=script,
                write_trace=False,
            )
        self.assertEqual(token_start, _turn_stability_token(facts))
        self.assertFalse(result.suppressed)
        self.assertNotEqual(result.fallback_reason, "stale_critical")
        self.assertIn("two point five", result.text.lower())

    def test_phase5_box_flip_mid_turn_invalidates_reply(self) -> None:
        facts, telemetry, brief, shadow = _facts()

        class BoxFlip(ToolScriptLlm):
            def complete_round(self, messages, tools, *, timeout_s: float) -> ToolRound:
                out = super().complete_round(messages, tools, timeout_s=timeout_s)
                facts.action = "BOX"
                facts.radio_action = "BOX"
                return out

        script = BoxFlip(rounds=[ToolRound(content="Staying out, window open.")])
        with mock.patch(
            "telemetry.engineer_v2.tool_orchestrator._inject_prefetch",
            return_value=0.0,
        ):
            result = run_tool_turn(
                "should we box?",
                facts,
                telemetry,
                brief=brief,
                shadow=shadow,
                deadline_s=5.0,
                controller=script,
                write_trace=False,
            )
        self.assertTrue(result.suppressed)
        self.assertEqual(result.fallback_reason, "stale_critical")
        self.assertEqual(result.text.strip(), "")


if __name__ == "__main__":
    unittest.main()