"""Wet rain paths through LiveOrchestrator / replay harness (_play_jsonl)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from telemetry.replay.contract import LapProcessed
from telemetry.replay import harness as replay_harness
from telemetry.replay.harness import _play_jsonl, _prepare_radio_sandbox, _radio_sandbox, _token
from telemetry.replay.processed import ProcessedSource, load_processed


ROOT = Path(__file__).resolve().parents[1]
_BARCELONA = ROOT / "models/phase6/synthetic_race_barcelona/v2/scenario_A_normal.jsonl"


def _clone_source(
    base: ProcessedSource,
    *,
    through_lap: int,
    total_laps: int,
    tel_patch: Callable[[int, dict[str, Any]], dict[str, Any]],
    player_compound_from_lap: tuple[int, int] | None = None,
) -> ProcessedSource:
    limited = base.limited(through_lap)
    snaps = tuple(s for s in limited.snapshots if s.lap_number <= through_lap)
    for snap in snaps:
        if snap.compound_at_start != 17 and snap.lap_number >= 10:
            object.__setattr__(snap, "compound_at_start", 17)
        if getattr(snap, "wear_avg_end", None) is not None and float(snap.wear_avg_end) > 45:
            object.__setattr__(snap, "wear_avg_end", 38.0)
            object.__setattr__(snap, "wear_avg_start", 36.0)
        if player_compound_from_lap is not None:
            from_lap, compound = player_compound_from_lap
            if snap.lap_number >= from_lap:
                object.__setattr__(snap, "compound_at_start", compound)
    telemetry = {
        lap: tel_patch(lap, dict(limited.telemetry_by_lap.get(lap) or {}))
        for lap in (s.lap_number for s in snaps)
    }
    for row in telemetry.values():
        sess = row.setdefault("session", {})
        sess["total_laps"] = total_laps
    return ProcessedSource(
        kind=limited.kind,
        synthetic=limited.synthetic,
        label=limited.label,
        path=limited.path,
        notes=limited.notes,
        session_uid=limited.session_uid,
        session_uid_unsigned=limited.session_uid_unsigned,
        vehicle_idx=limited.vehicle_idx,
        track=limited.track,
        total_laps=total_laps,
        version=limited.version,
        laps_in_file=len(snaps),
        snapshots=snaps,
        gaps={lap: g for lap, g in limited.gaps.items() if lap <= through_lap},
        telemetry_by_lap=telemetry,
        recovery=limited.recovery,
    )


def _sync_weather_clock(out: dict[str, Any]) -> dict[str, Any]:
    st = out.get("session_time", 100.0)
    out["session_time"] = st
    out["weather_session_time"] = st
    return out


def _forecast_only(tel: dict[str, Any], *, player: int) -> dict[str, Any]:
    out = dict(tel)
    sess = dict(out.get("session") or {})
    sess["weather_forecast"] = _wet_forecast_samples()
    sess["weather"] = 0
    sess["forecast_accuracy"] = 0
    out["session"] = sess
    return _sync_weather_clock(out)


def _light_rain_on_track(tel: dict[str, Any], *, player: int, inter_share: int = 15) -> dict[str, Any]:
    out = _field_on_inters(tel, player=player, inter_share=inter_share)
    sess = dict(out.get("session") or {})
    sess["weather"] = 3
    out["session"] = sess
    return out


def _drying_field_slicks(tel: dict[str, Any], *, player: int, wet_forecast: bool = False) -> dict[str, Any]:
    out = dict(tel)
    sess = dict(out.get("session") or {})
    sess["weather"] = 0
    if wet_forecast:
        sess["weather_forecast"] = [
            {"time_offset_min": 15, "weather": 3, "rain_percentage": 70, "session_type": 15},
        ]
    else:
        sess["weather_forecast"] = []
    out["session"] = sess
    vid = int(out.get("player_car_index") or player)
    compounds = []
    progress = list(out.get("cars_progress") or [])
    by_idx = {int(r.get("index")): dict(r) for r in progress if isinstance(r, dict) and r.get("index") is not None}
    for i in range(20):
        code = 7 if i == vid else 17
        compounds.append({"index": i, "tyre_compound_actual": code, "tyres_age_laps": 6})
        row = by_idx.get(i) or {"index": i, "position": i + 1, "result_status": 2, "current_lap_num": 1}
        row["last_lap_time_ms"] = 85_500 if code == 7 else 83_000
        by_idx[i] = row
    out["cars_compounds"] = compounds
    out["cars_progress"] = list(by_idx.values())
    return _sync_weather_clock(out)


def _overcast_field_inters(tel: dict[str, Any], *, player: int) -> dict[str, Any]:
    out = _field_on_inters(tel, player=player, inter_share=12)
    sess = dict(out.get("session") or {})
    sess["weather"] = 2
    sess["weather_forecast"] = [
        {"time_offset_min": 0, "weather": 2, "rain_percentage": 80, "session_type": 15},
    ]
    out["session"] = sess
    return _sync_weather_clock(out)


def _heavy_wets_field(tel: dict[str, Any], *, player: int) -> dict[str, Any]:
    out = dict(tel)
    sess = dict(out.get("session") or {})
    sess["weather"] = 5
    sess["weather_forecast"] = []
    out["session"] = sess
    vid = int(out.get("player_car_index") or player)
    compounds = []
    for i in range(20):
        code = 17 if i == vid else (8 if i < 12 else 17)
        compounds.append({"index": i, "tyre_compound_actual": code, "tyres_age_laps": 2})
    out["cars_compounds"] = compounds
    progress = list(out.get("cars_progress") or [])
    for row in progress:
        if not isinstance(row, dict):
            continue
        idx = int(row.get("index", -1))
        if idx != vid and idx < 12:
            row["last_lap_time_ms"] = 90_000
        elif idx == vid:
            row["last_lap_time_ms"] = 95_000
    out["cars_progress"] = progress
    return out


def _wet_forecast_samples() -> list[dict[str, Any]]:
    return [
        {"time_offset_min": 5, "weather": 3, "rain_percentage": 71, "session_type": 15},
        {"time_offset_min": 10, "weather": 3, "rain_percentage": 71, "session_type": 15},
        {"time_offset_min": 30, "weather": 3, "rain_percentage": 71, "session_type": 15},
    ]


def _field_on_inters(tel: dict[str, Any], *, player: int, inter_share: int = 15) -> dict[str, Any]:
    out = dict(tel)
    sess = dict(out.get("session") or {})
    sess["weather_forecast"] = _wet_forecast_samples()
    sess["forecast_accuracy"] = 0
    sess["weather"] = 3
    out["session"] = sess
    out = _sync_weather_clock(out)
    vid = int(out.get("player_car_index") or player)
    out["player_car_index"] = vid
    compounds = []
    progress = list(out.get("cars_progress") or [])
    by_idx = {int(r.get("index")): dict(r) for r in progress if isinstance(r, dict) and r.get("index") is not None}
    for i in range(20):
        code = 17 if i == vid else (7 if i < inter_share else 18)
        compounds.append({"index": i, "tyre_compound_actual": code, "tyres_age_laps": 4})
        row = by_idx.get(i) or {"index": i, "position": i + 1, "result_status": 2, "current_lap_num": 1}
        if code == 7:
            row["last_lap_time_ms"] = 81_500
        elif code in (17, 18):
            row["last_lap_time_ms"] = 84_000
        by_idx[i] = row
    out["cars_compounds"] = compounds
    out["cars_progress"] = list(by_idx.values())
    return out


def _false_alarm(tel: dict[str, Any], *, player: int) -> dict[str, Any]:
    out = dict(tel)
    sess = dict(out.get("session") or {})
    sess["weather_forecast"] = [
        {"time_offset_min": 20, "weather": 2, "rain_percentage": 12, "session_type": 15},
    ]
    out["session"] = sess
    return _sync_weather_clock(out)


def _verbose_decision_row(result: Any, _base=None, **kwargs: Any) -> dict[str, Any]:
    base_fn = _base or replay_harness._decision_row
    row = base_fn(result, **kwargs)
    strategy = result.strategy if isinstance(result.strategy, dict) else {}
    radio = result.radio if isinstance(result.radio, dict) else {}
    reason_hits = radio.get("reasons") if isinstance(radio.get("reasons"), list) else []
    row["call_reason"] = strategy.get("call_reason")
    row["strategy"] = strategy
    row["radio_code"] = radio.get("radio_code")
    row["radio_line"] = radio.get("radio_line")
    row["radio_speak"] = bool(radio.get("speak"))
    row["radio_queued"] = bool(radio.get("speak"))
    row["radio_codes"] = [str(h.get("code")) for h in reason_hits if isinstance(h, dict) and h.get("code")]
    row["wet_crossover"] = strategy.get("wet_crossover")
    return row


def _run(source: ProcessedSource) -> tuple[list[dict[str, Any]], list[LapProcessed]]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _prepare_radio_sandbox(root)
        base_row = replay_harness._decision_row
        with _radio_sandbox(root) as holder, mock.patch.object(
            replay_harness,
            "_decision_row",
            side_effect=lambda result, **kw: _verbose_decision_row(result, _base=base_row, **kw),
        ):
            played = _play_jsonl(source, holder)
    return played["decisions"], played["laps"]


def _row_for_lap(decisions: list[dict[str, Any]], lap: int) -> dict[str, Any] | None:
    for row in reversed(decisions):
        if int(row.get("lap") or 0) == lap:
            return row
    return None


def _decisions_by_lap(decisions: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    return {int(row["lap"]): row for row in decisions if row.get("lap") is not None}


def _first_wet_box_row(decisions: list[dict[str, Any]]) -> dict[str, Any] | None:
    for row in sorted(decisions, key=lambda r: int(r.get("lap") or 0)):
        strat = row.get("strategy") if isinstance(row.get("strategy"), dict) else {}
        if strat.get("call_reason") == "wet_crossover" and str(row.get("action")).upper() == "BOX":
            return row
    return None


_CONFLICTING_SPOKEN = (
    "manage the gap",
    "defend your position",
    "extra push",
    "strategy update",
    "stay out",
)


def _wet_box_window_rows(decisions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        row
        for row in sorted(decisions, key=lambda r: int(r.get("lap") or 0))
        if (row.get("strategy") or {}).get("call_reason") == "wet_crossover"
        and str(row.get("action")).upper() == "BOX"
    ]


def _expected_crossover_speak_laps(first_lap: int, last_lap: int) -> set[int]:
    laps = {first_lap}
    if first_lap + 1 <= last_lap:
        laps.add(first_lap + 1)
    cursor = first_lap + 1 if first_lap + 1 <= last_lap else first_lap
    while cursor + 2 <= last_lap:
        cursor += 2
        laps.add(cursor)
    return laps


def _assert_wet_box_window_radio(test: unittest.TestCase, decisions: list[dict[str, Any]]) -> None:
    rows = _wet_box_window_rows(decisions)
    test.assertTrue(rows, "expected wet_crossover BOX window")
    first_lap = int(rows[0]["lap"])
    last_lap = int(rows[-1]["lap"])
    allowed_speak = _expected_crossover_speak_laps(first_lap, last_lap)
    by_lap = _decisions_by_lap(decisions)
    for lap in allowed_speak:
        row = by_lap.get(lap)
        test.assertIsNotNone(row, lap)
        assert row is not None
        test.assertTrue(row.get("radio_queued"), msg=f"lap {lap} should queue crossover (speak=True)")
        test.assertEqual(row.get("radio_code"), "weather:crossover_box", msg=f"lap {lap}")
        low = str(row.get("radio_line") or "").lower()
        test.assertIn("box this lap", low, msg=f"lap {lap}")
    for row in rows:
        lap = int(row["lap"])
        queued = bool(row.get("radio_queued"))
        code = row.get("radio_code")
        line = str(row.get("radio_line") or "")
        if lap in allowed_speak:
            test.assertTrue(queued, msg=f"lap {lap} expected queued crossover")
            test.assertEqual(code, "weather:crossover_box", msg=f"lap {lap}")
            low = line.lower()
            test.assertIn("box this lap", low, msg=f"lap {lap}")
            for phrase in _CONFLICTING_SPOKEN:
                test.assertNotIn(phrase, low, msg=f"lap {lap} spoke {line!r}")
        else:
            test.assertFalse(
                queued and code == "weather:crossover_box",
                msg=f"lap {lap} should not queue crossover outside cadence",
            )


def _assert_first_wet_box_spoken(
    test: unittest.TestCase,
    decisions: list[dict[str, Any]],
    *,
    compound_word: str,
) -> None:
    row = _first_wet_box_row(decisions)
    test.assertIsNotNone(row, "expected a wet_crossover BOX lap")
    assert row is not None
    test.assertTrue(row.get("radio_queued"), msg=f"lap {row.get('lap')} should queue crossover")
    test.assertEqual(row.get("radio_code"), "weather:crossover_box", msg=f"lap {row.get('lap')}")
    line = str(row.get("radio_line") or "").lower()
    test.assertIn("box this lap", line)
    test.assertIn(compound_word, line)


def _assert_action_matches_phase5(test: unittest.TestCase, decisions: list[dict[str, Any]]) -> None:
    for row in decisions:
        strat = row.get("strategy") if isinstance(row.get("strategy"), dict) else {}
        if strat.get("call_reason") != "wet_crossover":
            continue
        call = str(strat.get("call") or "").upper()
        test.assertEqual(str(row.get("action")).upper(), call, msg=f"lap {row.get('lap')}")


@unittest.skipUnless(_BARCELONA.is_file(), "barcelona synthetic race fixture missing")
class WetRainLiveReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._base = load_processed(_BARCELONA)

    def tearDown(self) -> None:
        from telemetry.race_brief import brief_path

        brief_path().unlink(missing_ok=True)

    def test_forecast_only_stays_out_with_proactive_radio(self) -> None:
        vid = int(self._base.vehicle_idx or 0)
        source = _clone_source(
            self._base,
            through_lap=14,
            total_laps=40,
            tel_patch=lambda lap, tel: _forecast_only(tel, player=vid) if lap >= 12 else tel,
        )
        decisions, _ = _run(source)
        by = _decisions_by_lap(decisions)
        for lap in (12, 13, 14):
            row = by.get(lap)
            self.assertIsNotNone(row, lap)
            strat = row.get("strategy") or {}
            self.assertNotEqual(strat.get("call_reason"), "wet_crossover", lap)
            self.assertNotEqual(str(row.get("action")), "BOX", lap)
        row12 = by[12]
        self.assertEqual(row12.get("radio_code"), "weather:forecast_rain")
        self.assertIn("Rain expected", row12.get("radio_line") or "")
        _assert_action_matches_phase5(self, decisions)

    def test_forecast_then_rain_and_field_boxes(self) -> None:
        vid = int(self._base.vehicle_idx or 0)

        def patch(lap: int, tel: dict[str, Any]) -> dict[str, Any]:
            if lap < 12:
                return tel
            if lap < 15:
                return _forecast_only(tel, player=vid)
            return _light_rain_on_track(tel, player=vid)

        source = _clone_source(self._base, through_lap=18, total_laps=40, tel_patch=patch)
        decisions, _ = _run(source)
        by = _decisions_by_lap(decisions)
        for lap in (12, 13, 14):
            self.assertNotEqual(str(by[lap].get("action")), "BOX", lap)
        first_wet = next(
            lap
            for lap, row in sorted(by.items())
            if (row.get("strategy") or {}).get("call_reason") == "wet_crossover"
        )
        self.assertGreaterEqual(first_wet, 15)
        row = by[first_wet]
        self.assertEqual(row.get("action"), "BOX")
        _assert_first_wet_box_spoken(self, decisions, compound_word="inters")
        _assert_wet_box_window_radio(self, decisions)
        _assert_action_matches_phase5(self, decisions)

    def test_forecast_true_and_field_switch_boxes_with_aligned_radio(self) -> None:
        vid = int(self._base.vehicle_idx or 0)
        source = _clone_source(
            self._base,
            through_lap=16,
            total_laps=40,
            tel_patch=lambda lap, tel: _field_on_inters(tel, player=vid) if lap >= 12 else tel,
        )
        decisions, _ = _run(source)
        wet_rows = [
            row
            for row in decisions
            if isinstance(row.get("strategy"), dict) and row["strategy"].get("call_reason") == "wet_crossover"
        ]
        self.assertTrue(wet_rows, "expected wet_crossover laps")
        row = wet_rows[0]
        self.assertEqual(row.get("action"), "BOX")
        _assert_first_wet_box_spoken(self, decisions, compound_word="inters")
        _assert_wet_box_window_radio(self, decisions)
        _assert_action_matches_phase5(self, decisions)

    def test_false_alarm_stays_out(self) -> None:
        vid = int(self._base.vehicle_idx or 0)
        source = _clone_source(
            self._base,
            through_lap=14,
            total_laps=40,
            tel_patch=lambda lap, tel: _false_alarm(tel, player=vid) if lap >= 12 else tel,
        )
        decisions, _ = _run(source)
        actions = {int(r["lap"]): r.get("action") for r in decisions}
        self.assertNotIn("BOX", actions.values())
        _assert_action_matches_phase5(self, decisions)

    def test_drying_back_to_slicks_on_track(self) -> None:
        vid = int(self._base.vehicle_idx or 0)
        source = _clone_source(
            self._base,
            through_lap=24,
            total_laps=50,
            tel_patch=lambda lap, tel: _drying_field_slicks(tel, player=vid) if lap >= 18 else tel,  # noqa: ARG005
            player_compound_from_lap=(18, 7),
        )
        decisions, _ = _run(source)
        by = _decisions_by_lap(decisions)
        wet = [
            lap
            for lap, row in by.items()
            if (row.get("strategy") or {}).get("call_reason") == "wet_crossover"
            and (row.get("wet_crossover") or {}).get("rule") == "inters_to_slick"
        ]
        self.assertTrue(wet, "expected drying crossover")
        self.assertEqual(by[wet[0]].get("action"), "BOX")
        _assert_first_wet_box_spoken(self, decisions, compound_word="slicks")
        _assert_wet_box_window_radio(self, decisions)
        _assert_action_matches_phase5(self, decisions)

    def test_drying_stays_on_inter_when_wet_forecast_remains(self) -> None:
        vid = int(self._base.vehicle_idx or 0)
        source = _clone_source(
            self._base,
            through_lap=22,
            total_laps=50,
            tel_patch=lambda lap, tel: _drying_field_slicks(tel, player=vid, wet_forecast=True) if lap >= 18 else tel,
            player_compound_from_lap=(18, 7),
        )
        decisions, _ = _run(source)
        for row in decisions:
            if int(row.get("lap") or 0) < 18:
                continue
            strat = row.get("strategy") or {}
            self.assertNotEqual((row.get("wet_crossover") or {}).get("rule"), "inters_to_slick")
            self.assertNotEqual(strat.get("call_reason"), "wet_crossover")

    def test_drying_on_inter_forecast_does_not_say_inters_ready(self) -> None:
        vid = int(self._base.vehicle_idx or 0)
        source = _clone_source(
            self._base,
            through_lap=19,
            total_laps=50,
            tel_patch=lambda lap, tel: _drying_field_slicks(tel, player=vid, wet_forecast=True) if lap >= 18 else tel,
            player_compound_from_lap=(18, 7),
        )
        decisions, _ = _run(source)
        row = _row_for_lap(decisions, 18) or {}
        line = str(row.get("radio_line") or "")
        if row.get("radio_code") == "weather:forecast_rain":
            self.assertNotIn("Inters ready", line)
            if str(row.get("action")).upper() == "BOX":
                self.assertIn("Keep inters at the stop", line)
            else:
                self.assertIn("Stay on the inters", line)

    def test_drying_inter_window_box_lap_forecast_not_stay_out(self) -> None:
        vid = int(self._base.vehicle_idx or 0)
        source = _clone_source(
            self._base,
            through_lap=19,
            total_laps=50,
            tel_patch=lambda lap, tel: _drying_field_slicks(tel, player=vid, wet_forecast=True) if lap >= 18 else tel,
            player_compound_from_lap=(18, 7),
        )
        decisions, _ = _run(source)
        by = _decisions_by_lap(decisions)
        first_box = next(
            lap
            for lap in sorted(by)
            if str(by[lap].get("action")).upper() == "BOX" and int(lap) >= 17
        )
        self.assertEqual(first_box, 17)
        self.assertEqual(by[17].get("radio_code"), "box")
        self.assertIn("Box", str(by[17].get("radio_line") or ""))
        row18 = by[18]
        self.assertEqual(str(row18.get("action")).upper(), "BOX")
        line18 = str(row18.get("radio_line") or "")
        self.assertNotIn("Stay on the inters", line18)
        if row18.get("radio_code") == "weather:forecast_rain":
            self.assertIn("Keep inters at the stop", line18)

    def test_overcast_high_rain_and_field_pace_boxes(self) -> None:
        vid = int(self._base.vehicle_idx or 0)
        source = _clone_source(
            self._base,
            through_lap=15,
            total_laps=40,
            tel_patch=lambda lap, tel: _overcast_field_inters(tel, player=vid) if lap >= 12 else tel,
        )
        decisions, _ = _run(source)
        row = _row_for_lap(decisions, 12) or {}
        strat = row.get("strategy") or {}
        self.assertEqual(strat.get("call_reason"), "wet_crossover")
        self.assertEqual(row.get("action"), "BOX")
        _assert_first_wet_box_spoken(self, decisions, compound_word="inters")
        _assert_wet_box_window_radio(self, decisions)
        _assert_action_matches_phase5(self, decisions)

    def test_last_two_laps_no_optional_wet_box(self) -> None:
        vid = int(self._base.vehicle_idx or 0)

        def patch(lap: int, tel: dict[str, Any]) -> dict[str, Any]:
            if lap < 35:
                return tel
            return _light_rain_on_track(tel, player=vid)

        source = _clone_source(self._base, through_lap=40, total_laps=40, tel_patch=patch)
        decisions, _ = _run(source)
        by = _decisions_by_lap(decisions)
        for lap in (39, 40):
            strat = by.get(lap, {}).get("strategy") or {}
            self.assertNotEqual(strat.get("call_reason"), "wet_crossover", lap)
        _assert_action_matches_phase5(self, decisions)

    def test_heavy_rain_field_wets_boxes(self) -> None:
        vid = int(self._base.vehicle_idx or 0)
        source = _clone_source(
            self._base,
            through_lap=16,
            total_laps=40,
            tel_patch=lambda lap, tel: _heavy_wets_field(tel, player=vid) if lap >= 12 else tel,
        )
        decisions, _ = _run(source)
        by = _decisions_by_lap(decisions)
        wet = next(
            (
                row
                for row in by.values()
                if (row.get("strategy") or {}).get("call_reason") == "wet_crossover"
            ),
            None,
        )
        self.assertIsNotNone(wet)
        wc = wet.get("wet_crossover") or {}
        decision = wc.get("decision") if isinstance(wc, dict) else {}
        self.assertEqual(int((decision or {}).get("target_compound") or 0), 8)
        self.assertEqual(wet.get("action"), "BOX")
        _assert_first_wet_box_spoken(self, decisions, compound_word="wets")
        _assert_wet_box_window_radio(self, decisions)
        _assert_action_matches_phase5(self, decisions)

    def test_fuel_critical_folded_into_wet_crossover_line(self) -> None:
        from telemetry.wet_weather_radio import merge_fuel_critical_into_wet_crossover

        hits = [
            {"code": "weather:crossover_box", "line": "Box this lap for inters.", "score": 5},
            {"code": "fuel_critical", "line": "Fuel is critical. Save fuel now.", "score": 5},
        ]
        merged = merge_fuel_critical_into_wet_crossover(hits)
        cross = next(h for h in merged if h["code"] == "weather:crossover_box")
        self.assertIn("Fuel is critical", cross["line"])
        self.assertFalse(any(h.get("code") == "fuel_critical" for h in merged))


if __name__ == "__main__":
    unittest.main()