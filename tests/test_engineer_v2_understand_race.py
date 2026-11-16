"""Italian and intent-priority regressions for Block 3 race questions."""
from __future__ import annotations

import unittest

from telemetry.voice_talkback.understand import understand


class RaceUnderstandTests(unittest.TestCase):
    def test_italian_gap_stroll(self) -> None:
        self.assertEqual(understand("distacco con Stroll").intent, "GAP_TARGET")

    def test_gap_to_and_distacco_da(self) -> None:
        self.assertEqual(understand("gap to Verstappen").intent, "GAP_TARGET")
        self.assertEqual(understand("distacco da Leclerc").intent, "GAP_TARGET")

    def test_italian_gap_trend(self) -> None:
        self.assertEqual(understand("sto guadagnando sulla macchina dietro").intent, "GAP_TREND")

    def test_italian_rejoin(self) -> None:
        self.assertEqual(
            understand("se mi fermo ora in che posizione esco").intent,
            "PIT_REJOIN",
        )

    def test_italian_lap_time_ahead(self) -> None:
        self.assertEqual(
            understand("tempo sul giro di quello davanti").intent,
            "LAP_TIME_AHEAD",
        )

    def test_italian_target_lap(self) -> None:
        self.assertEqual(understand("tempo obiettivo").intent, "TARGET_LAP_TIME")

    def test_rain_before_pit_not_overtake(self) -> None:
        self.assertEqual(
            understand("should we wait for the rain before we pit").intent,
            "RAIN_BEFORE_PIT",
        )

    def test_pit_window_route(self) -> None:
        self.assertEqual(understand("where is the pit window").intent, "PIT_WINDOW")

    def test_wing_change_driver_lookup(self) -> None:
        self.assertEqual(understand("did Verstappen change his wing").intent, "DRIVER_LOOKUP")


if __name__ == "__main__":
    unittest.main()