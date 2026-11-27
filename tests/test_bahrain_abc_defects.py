"""Bahrain Build 2.3 defect regressions: strategy radio, P6 speech, user DB sinks."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_USERDB_ENABLED", "0")

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.engineer_v2.contract import CarRef, Dialogue, RaceFacts, Fact  # noqa: E402


def _fact(value, *, unit: str | None = None):
    return Fact(value, "observed_udp", fresh=True, unit=unit)
from telemetry.engineer_v2.conversation import format_car_behind_gain_per_lap  # noqa: E402
from telemetry.engineer_v2.policy import _new_damage, _pace_behind_jump  # noqa: E402
from telemetry.live_message_feed import publish_live_message  # noqa: E402
from telemetry.pit_window_radio import PLAN_COMMIT_LAPS, advance_window_radio  # noqa: E402
from telemetry.userdb.db import apply_schema, open_connection  # noqa: E402
from telemetry.userdb.hooks import register_recorder  # noqa: E402
from telemetry.userdb.recorder import UserdbRecorder  # noqa: E402
from telemetry.userdb.rows import summary_rows_from_parsed  # noqa: E402


def _strategy(stop: int, *, compound: str = "C3", stops: int = 2, wing: bool = False):
    tyre = {"C1": "hards", "C2": "mediums", "C3": "softs"}.get(compound, "softs")
    stop_rows = [{"lap": stop, "compound": compound, "compound_name": tyre}]
    if stops > 1:
        stop_rows.append({"lap": stop + 10, "compound": "C1", "compound_name": "hards"})
    return {
        "available": True,
        "call": "STAY_OUT",
        "target_lap": stop - 1,
        "stops": stop_rows[:stops],
        "pit_window": {"first_lap": stop - 2, "last_lap": stop + 2, "laps": list(range(stop - 2, stop + 3))},
        "recommended_tyre": tyre,
        "recommended_compound": compound,
        "repair_front_wing": wing,
    }


class StrategyRadioHysteresisTests(unittest.TestCase):
    def test_flip_flop_suppressed_until_plan_commits(self) -> None:
        state: dict = {}
        lines: list[str] = []
        seq = [
            (5, "C3"),
            (5, "C3"),
            (6, "C3"),
            (10, "C2"),
            (10, "C2"),
            (10, "C2"),
            (10, "C2"),
            (11, "C3"),
            (11, "C3"),
            (11, "C3"),
        ]
        for live_lap, compound in seq:
            event, state = advance_window_radio(
                state,
                strategy=_strategy(10, compound=compound),
                live_lap=live_lap,
                pitted=False,
            )
            if event and event.get("line"):
                lines.append(str(event["line"]))
        strat_updates = [line for line in lines if line.startswith("Strategy update.")]
        self.assertLessEqual(len(strat_updates), 2)
        if strat_updates:
            self.assertIn("Tyre call changed.", strat_updates[0])

    def test_meaningful_move_commits_after_n_laps(self) -> None:
        state: dict = {}
        event = None
        for lap in (3, 4, 5, 6):
            _, state = advance_window_radio(
                state,
                strategy=_strategy(13, compound="C1", stops=1),
                live_lap=lap,
                pitted=False,
            )
        for lap in (6, 7, 8):
            event, state = advance_window_radio(
                state,
                strategy=_strategy(17, compound="C1", stops=1),
                live_lap=lap,
                pitted=False,
            )
        self.assertGreaterEqual(state.get("pending_stable", 0), 1)
        if event:
            self.assertIn("Stop lap moved.", event.get("line", ""))


class P6SpeechTests(unittest.TestCase):
    def test_pace_behind_uses_seconds_not_hundreds_of_tenths(self) -> None:
        self.assertIn("two point one seconds", format_car_behind_gain_per_lap(2133).lower())
        self.assertNotIn("tenths", format_car_behind_gain_per_lap(2133).lower())

    def test_small_pace_gain_uses_tenths(self) -> None:
        line = format_car_behind_gain_per_lap(300)
        self.assertIsNotNone(line)
        assert line is not None
        self.assertIn("tenths", line.lower())

    def test_absurd_pace_gain_suppressed(self) -> None:
        self.assertIsNone(format_car_behind_gain_per_lap(25_000))

    def test_policy_pace_behind_matches_formatter(self) -> None:
        prev = RaceFacts(session_uid="s")
        now = RaceFacts(session_uid="s")
        now.car_behind = CarRef(
            vehicle_idx=10,
            name="GASLY",
            position=11,
            pace_delta_per_lap_ms=_fact(2133, unit="ms"),
            source="observed_udp",
            fresh=True,
        )
        utter = _pace_behind_jump(prev, now, Dialogue(), {})
        self.assertIsNotNone(utter)
        assert utter is not None
        self.assertNotIn("213.3", utter.text)

    def test_damage_dict_not_spoken_raw(self) -> None:
        prev = RaceFacts(session_uid="s", damage=_fact({"front_wing_damage": 0}))
        now = RaceFacts(
            session_uid="s",
            damage=_fact({"front_wing_damage": 62, "rear_wing_damage": 0}),
        )
        utter = _new_damage(prev, now, Dialogue())
        self.assertIsNotNone(utter)
        assert utter is not None
        self.assertIn("front wing 62 percent", utter.text.lower())
        self.assertNotIn("{", utter.text)


class UserDbSinkTests(unittest.TestCase):
    def test_signed_session_uid_radio_and_strategy_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "user.sqlite"
            subprocess.run(
                [sys.executable, "scripts/seed_user_mathias.py", "--path", str(path)],
                cwd=BACKEND,
                check=True,
                capture_output=True,
            )
            conn = open_connection(path)
            apply_schema(conn)
            user_id = conn.execute("SELECT id FROM users WHERE username = 'mathias'").fetchone()["id"]
            conn.close()

            signed = "-6642237629522849723"
            rec = UserdbRecorder(
                db_path=path,
                user_id=user_id,
                username="mathias",
                player_every_n=1,
                opponent_every_n=1,
                queue_max=500,
                batch_ms=10,
                batch_rows=10,
            )
            rec.start()
            register_recorder(rec)
            assert rec._conn is not None
            rec._handle_lifecycle(
                rec._conn,
                "session_confirmed",
                {
                    "session_uid": signed,
                    "track_id": 3,
                    "track_name": "Sakhir",
                    "session_type": 15,
                    "player_car_idx": 20,
                    "total_laps": 29,
                },
            )
            rec._handle_message(
                rec._conn,
                "radio_events",
                {
                    "text": "Push now.",
                    "kind": "lap_radio",
                    "lap_number": 5,
                    "emitted_utc": "2026-11-26T12:00:00Z",
                    "source": "automatic",
                },
                signed,
            )
            rec._handle_message(
                rec._conn,
                "strategy_events",
                {
                    "text": "Stop confirmed.",
                    "kind": "strategy",
                    "lap_number": 5,
                    "emitted_utc": "2026-11-26T12:00:01Z",
                    "source": "automatic",
                },
                signed,
            )
            rec._conn.commit()
            with tempfile.TemporaryDirectory() as feed_dir:
                feed_path = Path(feed_dir) / "feed.json"
                publish_live_message(
                    lap_number=5,
                    text="Hook line.",
                    kind="lap_radio",
                    session_uid=signed,
                    path=feed_path,
                )
            import time

            time.sleep(0.2)
            rec.stop()
            register_recorder(None)

            conn = open_connection(path)
            row = conn.execute("SELECT id, session_uid FROM race_sessions").fetchone()
            self.assertIsNotNone(row)
            assert row is not None
            sid = row["id"]
            radios = conn.execute("SELECT COUNT(*) FROM radio_events WHERE session_id = ?", (sid,)).fetchone()[0]
            strategies = conn.execute(
                "SELECT COUNT(*) FROM strategy_events WHERE session_id = ?", (sid,)
            ).fetchone()[0]
            self.assertGreaterEqual(radios, 1)
            self.assertGreaterEqual(strategies, 1)
            conn.close()

    def test_summary_enriches_history_lap_position(self) -> None:
        parsed = {
            "session_uid": 1,
            "player_car_index": 20,
            "race_state": {"position": 6, "pit_status": 0},
            "tyre_data": {"tyre_compound_visual": 18, "tyre_age_laps": 4},
            "session_history": {
                "car_idx": 20,
                "num_laps": 2,
                "laps": [
                    {"lap_number": 1, "lap_time_ms": 100_000},
                    {"lap_number": 2, "lap_time_ms": 94_000},
                ],
                "stints": [{"stint_idx": 0, "end_lap": 29, "compound_visual": 18}],
            },
        }
        laps, _, stints = summary_rows_from_parsed(parsed, session_id="s", player_idx=20)
        lap2 = next(row for row in laps if row["lap_number"] == 2)
        self.assertEqual(lap2.get("position_end"), 6)
        self.assertEqual(lap2.get("compound_visual"), 18)
        self.assertEqual(stints[0].get("start_lap"), 1)


if __name__ == "__main__":
    unittest.main()