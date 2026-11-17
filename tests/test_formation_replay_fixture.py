"""Synthetic formation → LGOT → laps 1–3: per-lap table (radio, DB, draft)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch
BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.formation_hold import REGISTRY, in_formation_hold  # noqa: E402
from telemetry.formation_prerace import DRAFT_STORE, PreRaceDraftStore  # noqa: E402
from telemetry.live_race_engineer import InLapPulser, current_live_lap  # noqa: E402
from telemetry.pg_sink import parsed_to_pg_rows  # noqa: E402
from telemetry.phase9_radio import RaceCues  # noqa: E402


def _tel(
    *,
    safety: int,
    lap: int,
    t: float,
    compound: int = 19,
    age: int = 0,
    fuel: float = 100.0,
    events: list[dict[str, Any]] | None = None,
    uid: int = 4242,
) -> dict[str, Any]:
    body = {
        "session_uid": uid,
        "session_time": t,
        "session": {
            "session_type": 15,
            "total_laps": 44,
            "weather": 0,
            "safety_car_status": safety,
        },
        "session_data": {"safety_car_status": safety},
        "lap": {"current_lap_num": lap},
        "race_state": {"lap_number": lap},
        "tyre_data": {"tyre_compound_actual": compound, "tyre_age_laps": age},
        "fuel": {"in_tank": fuel},
        "player_car_index": 21,
    }
    if events:
        body["events_recent"] = list(events)
        body["events"] = events[-1]
    return body


def _db_written(parsed: dict[str, Any]) -> bool:
    applied = REGISTRY.apply_parsed(parsed)
    if in_formation_hold(applied):
        return False
    rows, _meta = parsed_to_pg_rows(applied)
    rows = REGISTRY.filter_pg_rows(applied, rows)
    return any(t == "race_state" for t, _r in rows)


def _radio_lines(tel: dict[str, Any], cues: RaceCues, pulser: InLapPulser) -> list[str]:
    out: list[str] = []
    cue = cues.consider(tel)
    if cue is not None:
        out.append("start")
    pulser.fetch = lambda: tel  # noqa: E731
    if pulser.maybe_emit(emit=False) is not None:
        out.append("inlap")
    return out


class FormationReplayTableTests(unittest.TestCase):
    def setUp(self) -> None:
        DRAFT_STORE.reset()
        REGISTRY.reset()

    def _run_variant(self, variant: str) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        cues = RaceCues()
        pulser = InLapPulser(interval_s=3600.0, fetch=lambda: None)
        store = PreRaceDraftStore()
        docs: list[dict[str, Any]] = []

        def build(spec, _prior):
            doc = {
                "status": "ready",
                "recommended": {
                    "stops": 1,
                    "pit_laps": [18, 22],
                    "sequence_codes": [spec.get("start_compound")],
                },
                "session": {"start_compound": spec.get("start_compound"), "tyre_age": spec.get("tyre_age")},
            }
            docs.append(doc)
            return doc

        if variant == "shared_one":
            steps = [
                _tel(safety=3, lap=1, t=1.0, compound=19, age=0, fuel=100.0),
                _tel(safety=3, lap=1, t=2.0, compound=19, age=0, fuel=99.5),
                _tel(
                    safety=0,
                    lap=1,
                    t=3.0,
                    compound=19,
                    age=0,
                    fuel=99.0,
                    events=[{"event_type": "LGOT", "timestamp": 3.0, "event_details": {}}],
                ),
                _tel(safety=0, lap=1, t=4.0, compound=19, age=0, fuel=98.5),
                _tel(safety=0, lap=1, t=4.5, compound=19, age=0, fuel=98.0),
                _tel(safety=0, lap=2, t=5.0, compound=19, age=1, fuel=97.0),
                _tel(safety=0, lap=2, t=5.5, compound=19, age=1, fuel=96.8),
                _tel(safety=0, lap=3, t=6.0, compound=19, age=2, fuel=96.0),
            ]
        else:
            steps = [
                _tel(safety=3, lap=1, t=1.0, compound=19, age=0, fuel=100.0),
                _tel(
                    safety=3,
                    lap=1,
                    t=2.0,
                    compound=19,
                    age=0,
                    fuel=99.5,
                    events=[{"event_type": "LGOT", "timestamp": 2.0, "event_details": {}}],
                ),
                _tel(safety=0, lap=2, t=3.0, compound=19, age=1, fuel=98.5),
                _tel(safety=0, lap=3, t=4.0, compound=19, age=2, fuel=97.5),
                _tel(safety=0, lap=4, t=5.0, compound=19, age=3, fuel=96.5),
            ]

        table: list[dict[str, Any]] = []
        frozen: dict[str, Any] | None = None

        with patch("telemetry.prerace_strategy.save_snapshot", return_value={"stored": False}):
            for step in steps:
                applied = REGISTRY.apply_parsed(dict(step))
                step = {**step, **{k: applied[k] for k in ("lap", "race_state", "_formation_hold") if k in applied}}
                race_lap = current_live_lap(step)
                store.maybe_update(step, prior=None, packet_age_s=0.0, build=build)
                view = store.view(4242)
                if view.get("frozen"):
                    frozen = view["frozen"]
                radios = _radio_lines(step, cues, pulser)
                table.append(
                    {
                        "variant": variant,
                        "game_lap": step["lap"]["current_lap_num"],
                        "race_lap": race_lap,
                        "tyre_age": step["tyre_data"]["tyre_age_laps"],
                        "fuel": step["fuel"]["in_tank"],
                        "compound": step["tyre_data"]["tyre_compound_actual"],
                        "db_row": _db_written(step),
                        "radio": ",".join(radios) if radios else "—",
                        "hold": bool(step.get("_formation_hold")),
                    }
                )
            self.assertGreaterEqual(len(docs), 1)
        return table, frozen

    def test_shared_counter_table_and_frozen_draft(self) -> None:
        table, frozen = self._run_variant("shared_one")
        self.assertTrue(any(r["hold"] and r["radio"] == "start" for r in table))
        self.assertTrue(all(not r["db_row"] for r in table if r["hold"]))
        self.assertTrue(all("inlap" not in r["radio"] for r in table if r["hold"]))
        racing = [r for r in table if r["race_lap"] is not None]
        self.assertTrue(any(r["db_row"] for r in racing))
        lap3 = next(r for r in table if r["game_lap"] == 3)
        self.assertEqual(lap3["race_lap"], 3)
        lap2 = next(r for r in reversed(table) if r["game_lap"] == 2)
        self.assertEqual(lap2["race_lap"], 2)
        self.assertIsNotNone(frozen)
        assert frozen is not None
        self.assertEqual(frozen["session"]["start_compound"], 19)
        self.assertEqual(frozen["session"]["tyre_age"], 0)
        self.assertEqual(frozen["recommended"]["stops"], 1)
        self.assertEqual(frozen["recommended"]["pit_laps"][:2], [18, 22])
        self._assert_no_inlap_during_formation(table)

    def test_increment_counter_table(self) -> None:
        table, frozen = self._run_variant("increment")
        after_lgot = next(r for r in table if r["game_lap"] == 2)
        self.assertEqual(after_lgot["race_lap"], 1)
        self.assertIsNotNone(frozen)

    def _assert_no_inlap_during_formation(self, table: list[dict[str, Any]]) -> None:
        for row in table:
            if row["hold"]:
                self.assertNotIn("inlap", row["radio"])


if __name__ == "__main__":
    unittest.main()