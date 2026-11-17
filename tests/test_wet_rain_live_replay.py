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
) -> ProcessedSource:
    limited = base.limited(through_lap)
    snaps = tuple(s for s in limited.snapshots if s.lap_number <= through_lap)
    for snap in snaps:
        if snap.compound_at_start != 17 and snap.lap_number >= 10:
            object.__setattr__(snap, "compound_at_start", 17)
        if getattr(snap, "wear_avg_end", None) is not None and float(snap.wear_avg_end) > 45:
            object.__setattr__(snap, "wear_avg_end", 38.0)
            object.__setattr__(snap, "wear_avg_start", 36.0)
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
    out["session"] = sess
    out["weather_session_time"] = out.get("session_time", 100.0)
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
    out["weather_session_time"] = out.get("session_time", 100.0)
    return out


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


@unittest.skipUnless(_BARCELONA.is_file(), "barcelona synthetic race fixture missing")
class WetRainLiveReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._base = load_processed(_BARCELONA)

    def tearDown(self) -> None:
        from telemetry.race_brief import brief_path

        brief_path().unlink(missing_ok=True)

    def test_forecast_true_and_field_switch_boxes_with_aligned_radio(self) -> None:
        vid = int(self._base.vehicle_idx or 0)
        source = _clone_source(
            self._base,
            through_lap=16,
            total_laps=40,
            tel_patch=lambda lap, tel: _field_on_inters(tel, player=vid) if lap >= 12 else tel,
        )
        decisions, laps = _run(source)
        wet_rows = [
            row
            for row in decisions
            if isinstance(row.get("strategy"), dict) and row["strategy"].get("call_reason") == "wet_crossover"
        ]
        self.assertTrue(wet_rows, "expected wet_crossover laps")
        row = wet_rows[0]
        self.assertEqual(row.get("action"), "BOX")
        strat = row.get("strategy") or {}
        self.assertEqual(str(strat.get("call")).upper(), "BOX")
        codes = row.get("radio_codes") or []
        self.assertTrue(
            any(str(c).startswith("weather:") for c in codes),
            msg=codes,
        )

    def test_false_alarm_stays_out(self) -> None:
        vid = int(self._base.vehicle_idx or 0)
        source = _clone_source(
            self._base,
            through_lap=14,
            total_laps=40,
            tel_patch=lambda lap, tel: _false_alarm(tel, player=vid) if lap >= 12 else tel,
        )
        _, laps = _run(source)
        actions = {lap.lap: lap.action for lap in laps}
        self.assertNotIn("BOX", actions.values())

    def test_decision_matches_phase5_call_when_wet(self) -> None:
        vid = int(self._base.vehicle_idx or 0)
        source = _clone_source(
            self._base,
            through_lap=18,
            total_laps=40,
            tel_patch=lambda lap, tel: _field_on_inters(tel, player=vid) if lap >= 12 else tel,
        )
        decisions, _ = _run(source)
        for row in decisions:
            strat = row.get("strategy") if isinstance(row.get("strategy"), dict) else {}
            if strat.get("call_reason") != "wet_crossover":
                continue
            self.assertEqual(str(row.get("action")).upper(), str(strat.get("call")).upper(), msg=row.get("lap"))


if __name__ == "__main__":
    unittest.main()