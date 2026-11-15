"""Sim alternative on-air dedupe."""
from __future__ import annotations

import unittest

from telemetry.engineer_v2.contract import Fact, RaceFacts
from telemetry.engineer_v2.p6_sim_air import SimAlternativeAirGate, sim_stint_air_cap
from tests.test_engineer_v2_undercut_speech import _tool_rows, _undercut_session


class P6SimAirTests(unittest.TestCase):
    def _facts(
        self,
        *,
        compound: str = "SOFT",
        age: int = 5,
    ) -> RaceFacts:
        return RaceFacts(
            session_uid="s1",
            tyre_compound=Fact(compound, "observed_udp", fresh=True),
            tyre_age=Fact(age, "observed_udp", fresh=True, unit="laps"),
            decision_fresh=True,
            action="STAY_OUT",
        )

    def test_repeat_magnitude_blocked(self) -> None:
        gate = SimAlternativeAirGate()
        facts = self._facts()
        rows = _tool_rows(_undercut_session(alternative_loss_s=2.4))
        text = "Alternative plan is about 2.4 seconds slower on the sim."
        self.assertIsNone(gate.block_reason(session_uid="s1", facts=facts, tool_rows=rows, spoken_text=text))
        gate.note_published(session_uid="s1", facts=facts, tool_rows=rows, spoken_text=text)
        self.assertEqual(
            gate.block_reason(session_uid="s1", facts=facts, tool_rows=rows, spoken_text=text),
            "repeat_magnitude",
        )

    def test_material_delta_allows_second(self) -> None:
        gate = SimAlternativeAirGate()
        facts = self._facts()
        rows_a = _tool_rows(_undercut_session(alternative_loss_s=2.4))
        rows_b = _tool_rows(_undercut_session(alternative_loss_s=3.0))
        text_a = "Alternative plan is about 2.4 seconds slower on the sim."
        text_b = "Alternative plan is about 3 seconds slower on the sim."
        gate.note_published(session_uid="s1", facts=facts, tool_rows=rows_a, spoken_text=text_a)
        self.assertIsNone(gate.block_reason(session_uid="s1", facts=facts, tool_rows=rows_b, spoken_text=text_b))

    def test_below_min_magnitude_never_airs(self) -> None:
        gate = SimAlternativeAirGate()
        facts = self._facts()
        rows = _tool_rows(_undercut_session(alternative_loss_s=1.2))
        text = "Alternative plan is about 1.2 seconds slower on the sim."
        self.assertEqual(
            gate.block_reason(session_uid="s1", facts=facts, tool_rows=rows, spoken_text=text),
            "below_minimum",
        )
        self.assertEqual(gate._stint_air_count, 0)

    def test_stint_change_resets_cap(self) -> None:
        gate = SimAlternativeAirGate()
        cap = sim_stint_air_cap()
        facts_soft = self._facts(compound="SOFT", age=10)
        rows_a = _tool_rows(_undercut_session(alternative_loss_s=2.4))
        rows_b = _tool_rows(_undercut_session(alternative_loss_s=3.0))
        text_a = "Alternative plan is about 2.4 seconds slower on the sim."
        text_b = "Alternative plan is about 3 seconds slower on the sim."
        for _ in range(cap):
            loss_rows = rows_a if gate._stint_air_count == 0 else rows_b
            text = text_a if gate._stint_air_count == 0 else text_b
            self.assertIsNone(gate.block_reason(session_uid="s1", facts=facts_soft, tool_rows=loss_rows, spoken_text=text))
            gate.note_published(session_uid="s1", facts=facts_soft, tool_rows=loss_rows, spoken_text=text)
        self.assertEqual(gate._stint_air_count, cap)
        rows_c = _tool_rows(_undercut_session(alternative_loss_s=3.5))
        text_c = "Alternative plan is about 3.5 seconds slower on the sim."
        self.assertEqual(
            gate.block_reason(session_uid="s1", facts=facts_soft, tool_rows=rows_c, spoken_text=text_c),
            "stint_cap",
        )
        facts_hard = self._facts(compound="HARD", age=2)
        self.assertIsNone(gate.block_reason(session_uid="s1", facts=facts_hard, tool_rows=rows_a, spoken_text=text_a))

    def test_stint_cap_two_airings(self) -> None:
        gate = SimAlternativeAirGate()
        facts = self._facts()
        rows_a = _tool_rows(_undercut_session(alternative_loss_s=2.0))
        rows_b = _tool_rows(_undercut_session(alternative_loss_s=2.6))
        rows_c = _tool_rows(_undercut_session(alternative_loss_s=3.2))
        text_a = "Alternative plan is about 2 seconds slower on the sim."
        text_b = "Alternative plan is about 2.6 seconds slower on the sim."
        text_c = "Alternative plan is about 3.2 seconds slower on the sim."
        gate.note_published(session_uid="s1", facts=facts, tool_rows=rows_a, spoken_text=text_a)
        self.assertIsNone(gate.block_reason(session_uid="s1", facts=facts, tool_rows=rows_b, spoken_text=text_b))
        gate.note_published(session_uid="s1", facts=facts, tool_rows=rows_b, spoken_text=text_b)
        self.assertEqual(gate._stint_air_count, 2)
        self.assertEqual(
            gate.block_reason(session_uid="s1", facts=facts, tool_rows=rows_c, spoken_text=text_c),
            "stint_cap",
        )

    def test_immaterial_delta_does_not_consume_slot(self) -> None:
        gate = SimAlternativeAirGate()
        facts = self._facts()
        rows_base = _tool_rows(_undercut_session(alternative_loss_s=2.4))
        rows_tick = _tool_rows(_undercut_session(alternative_loss_s=2.5))
        text_base = "Alternative plan is about 2.4 seconds slower on the sim."
        text_tick = "Alternative plan is about 2.5 seconds slower on the sim."
        gate.note_published(session_uid="s1", facts=facts, tool_rows=rows_base, spoken_text=text_base)
        self.assertEqual(gate._stint_air_count, 1)
        self.assertEqual(
            gate.block_reason(session_uid="s1", facts=facts, tool_rows=rows_tick, spoken_text=text_tick),
            "immaterial_delta",
        )
        self.assertEqual(gate._stint_air_count, 1)
        rows_material = _tool_rows(_undercut_session(alternative_loss_s=3.0))
        text_material = "Alternative plan is about 3 seconds slower on the sim."
        self.assertIsNone(
            gate.block_reason(session_uid="s1", facts=facts, tool_rows=rows_material, spoken_text=text_material)
        )


if __name__ == "__main__":
    unittest.main()