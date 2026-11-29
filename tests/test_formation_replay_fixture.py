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
from telemetry.prerace_strategy import build_prerace  # noqa: E402
from telemetry.strategy_model import StrategyPrior  # noqa: E402


def _prior() -> StrategyPrior:
    return StrategyPrior(None, 80.0, None, 1.4, None, [1, 2, 3, 4], ["Mexico", "Austria"], 8, 40)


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
    weather: int = 0,
) -> dict[str, Any]:
    body = {
        "session_uid": uid,
        "session_time": t,
        "session": {
            "session_type": 15,
            "total_laps": 44,
            "weather": weather,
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


def _planner_spec(spec: dict[str, Any]) -> dict[str, Any]:
    merged = {
        "total_laps": 44,
        "track_id": 19,
        "session_type": 15,
        "slope_ms": 80.0,
        "wear_rate_pct": 1.4,
        "base_lap_ms": 90000.0,
        "pit_loss_ms": 20000,
        "max_stops": 1,
        "compounds": [16, 17, 18, 19, 20, 7],
        "session_uid": 4242,
        **spec,
    }
    weather = merged.get("weather")
    if weather not in (None, "", 0) and int(weather) > 0:
        merged["weather_scenario"] = "wet"
        merged["compound_rule"] = "compound_change_not_required"
    return merged


def _db_written(parsed: dict[str, Any]) -> bool:
    applied = REGISTRY.apply_parsed(parsed)
    if in_formation_hold(applied):
        return False
    rows, _meta = parsed_to_pg_rows(applied)
    rows = REGISTRY.filter_pg_rows(applied, rows)
    return any(t == "race_state" for t, _r in rows)


def _radio_labels(published: list[dict[str, Any]], *, tel: dict[str, Any], pulser: InLapPulser) -> list[str]:
    before = len(published)
    pulser.fetch = lambda: tel  # noqa: E731
    pulser.maybe_emit(emit=True)
    labels: list[str] = []
    for row in published[before:]:
        text = str(row.get("text") or "")
        clips = row.get("clips") or []
        clip = clips[0].get("message") if clips and isinstance(clips[0], dict) else ""
        if "formation" in text.lower() or "start" in str(clip).lower():
            labels.append("start")
        elif row.get("kind") == "lap_radio":
            labels.append("cue")
        elif row.get("decision") or "box" in text.lower():
            labels.append("inlap")
    return labels


class FormationReplayTableTests(unittest.TestCase):
    def setUp(self) -> None:
        DRAFT_STORE.reset()
        REGISTRY.reset()

    def _run_variant(self, variant: str) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        pulser = InLapPulser(interval_s=0.0, fetch=lambda: None)
        published: list[dict[str, Any]] = []
        store = PreRaceDraftStore()

        def build(spec, prior):
            return build_prerace(_planner_spec(spec), prior or _prior())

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
                _tel(safety=0, lap=2, t=3.0, compound=19, age=0, fuel=98.5),
                _tel(safety=0, lap=3, t=4.0, compound=19, age=1, fuel=97.5),
                _tel(safety=0, lap=4, t=5.0, compound=19, age=2, fuel=96.5),
            ]

        table: list[dict[str, Any]] = []
        frozen: dict[str, Any] | None = None
        lgot_snapshot: dict[str, Any] | None = None

        with (
            patch("telemetry.prerace_strategy.save_snapshot", return_value={"stored": False}),
            patch("telemetry.live_race_engineer.publish_live_message", side_effect=lambda **kw: published.append(kw)),
            patch("telemetry.phase9_radio.load_available", return_value={"start_formation_v1", "green_lights_v1"}),
            patch(
                "telemetry.phase9_radio.formation_lap_pool",
                return_value=[
                    {"id": "start_formation_v1", "text": "Formation lap.", "group": "formation", "trigger": "formation_lap"}
                ],
            ),
        ):
            for step in steps:
                raw_game_lap = step["lap"]["current_lap_num"]
                applied = REGISTRY.apply_parsed(dict(step))
                tel = dict(step)
                for key in ("lap", "race_state", "_formation_hold", "_game_lap_raw"):
                    if key in applied:
                        tel[key] = applied[key]
                race_lap = current_live_lap(tel)
                before = store.view(4242).get("frozen")
                store.maybe_update(tel, prior=None, packet_age_s=0.0, build=build)
                view = store.view(4242)
                if view.get("frozen") and frozen is None:
                    frozen = view["frozen"]
                    lgot_snapshot = dict(REGISTRY.lights_out_snapshot(4242))
                radios = _radio_labels(published, tel=tel, pulser=pulser)
                table.append(
                    {
                        "variant": variant,
                        "game_lap": raw_game_lap,
                        "race_lap": race_lap,
                        "tyre_age": step["tyre_data"]["tyre_age_laps"],
                        "fuel": step["fuel"]["in_tank"],
                        "compound": step["tyre_data"]["tyre_compound_actual"],
                        "db_row": _db_written(step),
                        "radio": ",".join(radios) if radios else "—",
                        "hold": bool(tel.get("_formation_hold")),
                    }
                )
        self.assertIsNotNone(frozen)
        assert frozen is not None
        assert lgot_snapshot is not None
        self._assert_frozen_from_lgot_snapshot(frozen, lgot_snapshot)
        return table, frozen

    def _assert_frozen_from_lgot_snapshot(self, frozen: dict[str, Any], snap: dict[str, Any]) -> None:
        session = frozen.get("session") if isinstance(frozen.get("session"), dict) else {}
        basis = frozen.get("cost_basis") if isinstance(frozen.get("cost_basis"), dict) else {}
        self.assertEqual(session.get("start_compound"), snap.get("compound"))
        self.assertEqual(basis.get("tyre_age_at_start"), snap.get("tyre_age"))
        self.assertIsNotNone(snap.get("fuel_kg"))

    def test_shared_counter_table_and_frozen_draft(self) -> None:
        table, frozen = self._run_variant("shared_one")
        self.assertTrue(any(r["hold"] and "start" in r["radio"] for r in table))
        self.assertTrue(all(not r["db_row"] for r in table if r["hold"]))
        racing = [r for r in table if r["race_lap"] is not None]
        self.assertTrue(any(r["db_row"] for r in racing))
        lap3 = next(r for r in table if r["game_lap"] == 3)
        self.assertEqual(lap3["race_lap"], 3)
        self._assert_race_lap_monotonic_tyres(table)
        self._assert_dry_one_stop_compounds(frozen)
        self._assert_no_inlap_during_formation(table)

    def test_no_lgot_green_fallback_table(self) -> None:
        DRAFT_STORE.reset()
        REGISTRY.reset()
        steps = [
            _tel(safety=3, lap=1, t=1.0, compound=19, age=0, fuel=100.0),
            _tel(safety=0, lap=1, t=2.0, compound=19, age=0, fuel=99.6),
            _tel(safety=0, lap=1, t=2.4, compound=19, age=0, fuel=99.5),
            _tel(safety=0, lap=2, t=3.0, compound=19, age=1, fuel=98.5),
            _tel(safety=0, lap=3, t=4.0, compound=19, age=2, fuel=97.5),
        ]
        table: list[dict[str, Any]] = []
        with patch("telemetry.prerace_strategy.save_snapshot", return_value={"stored": False}):
            for step in steps:
                applied = REGISTRY.apply_parsed(dict(step))
                tel = dict(step)
                tel.update({k: applied[k] for k in ("lap", "race_state", "_formation_hold", "_game_lap_raw") if k in applied})
                table.append(
                    {
                        "game_lap": step["lap"]["current_lap_num"],
                        "race_lap": current_live_lap(tel),
                        "db_row": _db_written(step),
                        "hold": bool(tel.get("_formation_hold")),
                    }
                )
        self.assertTrue(table[0]["hold"])
        self.assertTrue(any(not r["hold"] for r in table[1:]))
        self.assertTrue(REGISTRY.session(4242).synthetic_lgot_reason)
        self.assertTrue(any(r["db_row"] for r in table if r["race_lap"] is not None))

    def test_increment_counter_table(self) -> None:
        table, frozen = self._run_variant("increment")
        lgot_row = table[1]
        self.assertTrue(lgot_row["hold"])
        self.assertIsNone(lgot_row["race_lap"])
        self.assertFalse(lgot_row["db_row"])
        snap = REGISTRY.lights_out_snapshot(4242)
        self.assertEqual(snap.get("tyre_age"), 0)
        self.assertAlmostEqual(float(snap["fuel_kg"]), 99.5, places=1)
        gl2 = next(r for r in table if r["game_lap"] == 2)
        self.assertEqual(gl2["race_lap"], 1)
        self.assertEqual(gl2["tyre_age"], 0)
        gl3 = next(r for r in table if r["game_lap"] == 3)
        self.assertEqual(gl3["race_lap"], 2)
        self.assertEqual(gl3["tyre_age"], 1)
        self._assert_race_lap_monotonic_tyres(table)
        self._assert_dry_one_stop_compounds(frozen)

    def test_dry_c3_draft_second_compound(self) -> None:
        _, frozen = self._run_variant("shared_one")
        assert frozen is not None
        self._assert_dry_one_stop_compounds(frozen)

    def test_wet_inters_draft_single_compound_allowed(self) -> None:
        store = PreRaceDraftStore()
        tel = _tel(safety=3, lap=1, t=1.0, compound=7, weather=3, fuel=100.0, age=0)
        tel["_formation_hold"] = True

        def build(spec, prior):
            return build_prerace(_planner_spec({**spec, "weather": 3, "start_compound": 7}), prior or _prior())

        with patch("telemetry.prerace_strategy.save_snapshot", return_value={"stored": False}):
            store.maybe_update(tel, prior=None, packet_age_s=0.0, build=build)
            REGISTRY.observe({**tel, "events": {"event_type": "LGOT", "timestamp": 2.0}})
            store.maybe_update(tel, prior=None, packet_age_s=0.0, build=build)
        frozen = store.view(4242).get("frozen")
        self.assertIsNotNone(frozen)
        assert frozen is not None
        rec = frozen["recommended"]
        seq = rec.get("sequence_codes") or []
        self.assertEqual(seq[0], 7)
        if int(rec.get("stops") or 0) == 0:
            self.assertEqual(len(seq), 1)
        else:
            self.assertGreaterEqual(len(seq), 1)

    def _assert_dry_one_stop_compounds(self, frozen: dict[str, Any]) -> None:
        rec = frozen.get("recommended") if isinstance(frozen.get("recommended"), dict) else {}
        stops = int(rec.get("stops") or 0)
        seq = rec.get("sequence_codes") or []
        self.assertGreaterEqual(stops, 1)
        self.assertGreaterEqual(len(seq), 2, msg="dry 1-stop must list start + pit compound")
        self.assertNotEqual(int(seq[0]), int(seq[1]))
        pits = [int(x) for x in rec.get("pit_laps") or []]
        self.assertEqual(len(pits), stops, msg="pit_laps has one entry per stop")
        recommended = int(pits[0])
        window_open = recommended
        window_close = int(pits[-1]) if len(pits) > 1 else recommended + 4
        self.assertLessEqual(window_open, recommended)
        self.assertGreaterEqual(window_close, recommended)

    def _assert_race_lap_monotonic_tyres(self, table: list[dict[str, Any]]) -> None:
        last_race: int | None = None
        last_age: int | None = None
        for row in table:
            rl = row["race_lap"]
            if rl is None:
                continue
            age = row["tyre_age"]
            if last_race is not None and rl == last_race:
                self.assertEqual(age, last_age)
            if last_race is not None and rl > last_race:
                self.assertGreaterEqual(age, (last_age or 0))
            last_race, last_age = rl, age

    def _assert_no_inlap_during_formation(self, table: list[dict[str, Any]]) -> None:
        for row in table:
            if row["hold"]:
                self.assertNotIn("inlap", row["radio"])


if __name__ == "__main__":
    unittest.main()