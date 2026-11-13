"""Replay of session 2700679692537707, the first live Austria race.

Decisions come from the engineer's lap log. Pace, gaps and position come from
the stored lap features. Gap-behind was not stored per lap, so a repeated
``behind_close`` is covered in ``test_radio`` rather than here.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.race_brief import plan_radio  # noqa: E402
from telemetry.radio_clips import clips_for, window_clips  # noqa: E402

UID = 2700679692537707
LOG = BACKEND / "logs" / "live_validation" / f"session_{UID}" / "laps.jsonl"

# What the previous gate said on this same replay: the window, twice per jump,
# and no push or tyre-management call.
OLD_SPOKEN = (
    (2, "pit_window:approaching"),
    (4, "pit_window:strategy_update"),
    (5, "pit_window:approaching"),
    (8, "pit_window:strategy_update"),
    (9, "pit_window:approaching"),
    (10, "pit_window:strategy_update"),
    (14, "pit_window:approaching"),
    (24, "tyres_limit"),
)


def _features():
    from telemetry.lap_builder import connect

    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT l.lap_number, lf.end_position, lf.avg_delta_to_front_ms, lf.avg_delta_to_leader_ms,
                   lf.delta_previous_lap_ms, lf.pace_delta_from_stint_baseline_ms,
                   lf.tyre_wear_delta_avg, lf.pit_this_lap, l.tyre_age_at_start
            FROM lap l
            JOIN lap_feature lf ON lf.lap_id = l.lap_id
            WHERE l.session_uid = %s
            ORDER BY 1
            """,
            (UID,),
        )
        return {row[0]: row for row in cur.fetchall()}
    finally:
        conn.close()


def _logged():
    rows = {}
    for line in LOG.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row.get("kind") == "lap":
            rows[row["lap"]] = row
    return rows


def replay():
    db = _features()
    logged = _logged()
    brief: dict = {}
    spoken = []
    for lap in sorted(set(db) | set(logged)):
        feat = db.get(lap)
        log = logged.get(lap, {})
        dec = log.get("decision") or {}
        if feat:
            wear, age = feat[6], feat[8]
            ahead, leader, delta, pace = feat[2], feat[3], feat[4], feat[5]
            pitted, pos = bool(feat[7]), feat[1]
        else:
            wear = (log.get("degradation") or {}).get("observed_wear_delta_pct")
            age = (log.get("compound") or {}).get("tyre_age")
            ahead = leader = delta = pace = None
            pitted, pos = False, log.get("position")
        brief = plan_radio(
            brief,
            lap=lap,
            live_lap=lap + 1,
            session_uid=UID,
            vehicle_idx=21,
            action=dec.get("action"),
            decision_reason=dec.get("reason"),
            confidence=dec.get("confidence"),
            delta_previous_ms=delta,
            pace_delta_ms=pace,
            wear_delta=wear,
            tyre_age=age,
            gap_ahead_ms=ahead,
            gap_behind_ms=None,
            gap_leader_ms=leader,
            strategy=log.get("strategy") or None,
            forecast=log.get("forecast"),
            pitted=pitted,
            position=pos,
        )
        if brief["speak"]:
            spoken.append(brief)
    return spoken


class AustriaRadioReplay(unittest.TestCase):
    def setUp(self) -> None:
        if not LOG.is_file():
            self.skipTest("Austria lap log is not in the workspace")
        try:
            _features()
        except Exception as exc:
            self.skipTest(f"Austria lap features are not reachable: {exc}")

    def test_the_race_is_no_longer_silent(self) -> None:
        spoken = replay()
        calls = [(b["lap"], b["radio_code"], b["radio_line"]) for b in spoken]
        self.assertEqual(
            calls,
            [
                (2, "manage_tyres", "Protect these tyres."),
                # 0.5 s ahead is a fight, so that closing line is not spoken.
                # The pit window was the call waiting behind it, so it is said on this lap.
                (3, "pit_window:approaching", "Pit window approaching. Opens lap 14. Closes lap 14. Target lap 14."),
                (8, "pit_window:strategy_update", "Strategy update. New target lap 20."),
                (9, "position_lead", "Manage the gap. No extra push."),
                (10, "pit_window:strategy_update", "Strategy update. New target lap 14."),
                (14, "push", "Push now. Maximum pace."),
                (15, "position_lead", "Manage the gap. No extra push."),
                (16, "manage_tyres", "Protect these tyres."),
                (24, "tyres_limit", "Tyres are past the cut. Age 12, wear plus 6.0 a lap."),
                (31, "position_lead", "Manage the gap. No extra push."),
            ],
        )
        codes = [code for _lap, code, _line in calls]
        self.assertNotIn("0.5 seconds", " ".join(line for _lap, _code, line in calls))
        self.assertNotIn((3, "ahead_close"), [(lap, code) for lap, code, _line in calls])
        self.assertNotIn((5, "pit_window:approaching"), [(lap, code) for lap, code, _line in calls])
        self.assertEqual(codes.count("manage_tyres"), 2)
        self.assertEqual(codes.count("push"), 1)
        for left, right in zip(codes, codes[1:]):
            self.assertNotEqual(left, right)
        self.assertNotEqual([code for _lap, code in OLD_SPOKEN], codes)

    def test_every_spoken_call_has_a_recorded_clip(self) -> None:
        for brief in replay():
            code = brief["radio_code"]
            if str(code).startswith("pit_window:"):
                plan = window_clips(brief)
            else:
                plan = clips_for(code, brief["radio_line"])
            self.assertTrue(plan, code)


if __name__ == "__main__":
    unittest.main()
