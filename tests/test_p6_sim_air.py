"""Sim alternative on-air dedupe."""
from __future__ import annotations

import unittest

from telemetry.engineer_v2.contract import Fact, RaceFacts
from telemetry.engineer_v2.p6_sim_air import SimAlternativeAirGate
from tests.test_engineer_v2_undercut_speech import _tool_rows, _undercut_session


class P6SimAirTests(unittest.TestCase):
    def _facts(self) -> RaceFacts:
        return RaceFacts(
            session_uid="s1",
            tyre_compound=Fact("SOFT", "observed_udp", fresh=True),
            tyre_age=Fact(5, "observed_udp", fresh=True, unit="laps"),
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


if __name__ == "__main__":
    unittest.main()