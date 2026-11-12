"""Red-flag restart: tyre choice, the chance of holding the place, and the live wiring."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry import live_race_engineer as lre  # noqa: E402
from telemetry.live_race_engineer import LiveOrchestrator, MemoryProgress  # noqa: E402
from telemetry.overtake_model import OvertakeModel  # noqa: E402
from telemetry.race_brief import plan_radio, plan_track_decision, plan_track_radio  # noqa: E402
from telemetry.radio_voice import local_reply  # noqa: E402
from telemetry.red_flag_strategy import (  # noqa: E402
    decide_under_red_flag,
    player_sigma_ms,
    red_line,
    restart_position,
    rival_pace_ms,
    unavailable,
)
from telemetry.sc_strategy import BOX, decision_line  # noqa: E402
from telemetry.track_position import Car  # noqa: E402
from telemetry.track_status import TrackEvent, TrackStatusWatcher  # noqa: E402
from tests.test_sc_strategy import _orch, _source, forced_stop_race, snap  # noqa: E402
from tests.test_strategy_sim import TOTAL  # noqa: E402


ALWAYS = OvertakeModel(intercept=20.0, slope=0.0, close_gap_s=10.0)  # always pass if faster
NEVER = OvertakeModel(intercept=-20.0, slope=0.0, close_gap_s=10.0)


def field(n: int = 6, player_pos: int = 3) -> list[Car]:
    return [Car(i, i + 1, i * 0.4, False) for i in range(n)]  # player index = player_pos - 1


def rival_laps(n: int = 6, player: int = 2, pace: float = 80_000.0) -> dict[int, list[float]]:
    return {i: [pace, pace, pace, pace] for i in range(n) if i != player}


class HelpersTests(unittest.TestCase):
    def test_rival_pace_is_the_median_of_the_clean_laps(self) -> None:
        self.assertEqual(rival_pace_ms([80_000, 81_000, 80_500, 120_000]), 80_500.0)
        self.assertIsNone(rival_pace_ms([80_000]))

    def test_player_sigma_is_clamped(self) -> None:
        race, cur, _ = forced_stop_race()
        sigma = player_sigma_ms(race, cur)
        self.assertGreaterEqual(sigma, 250.0)
        self.assertLessEqual(sigma, 1200.0)


class RestartTests(unittest.TestCase):
    def test_a_much_faster_car_gains_places(self) -> None:
        means = {0: np.full(8, 90.0), 1: np.full(8, 90.0), 2: np.full(8, 80.0)}
        rng = np.random.default_rng(1)
        with mock.patch("telemetry.red_flag_strategy.START_NOISE_S", 0.0):
            pos = [
                restart_position([0, 1, 2], 2, means, 0.0, ALWAYS, rng) for _ in range(20)
            ]
        self.assertLessEqual(max(pos), 1)

    def test_a_stuck_car_cannot_pass(self) -> None:
        means = {0: np.full(8, 90.0), 1: np.full(8, 80.0)}
        rng = np.random.default_rng(1)
        with mock.patch("telemetry.red_flag_strategy.START_NOISE_S", 0.0):
            pos = restart_position([0, 1], 1, means, 0.0, NEVER, rng)
        self.assertEqual(pos, 2)


class DecisionTests(unittest.TestCase):
    def decide(self, **kw):
        race, cur, prior = forced_stop_race()
        kw.setdefault("cars", field())
        kw.setdefault("player_index", 2)
        kw.setdefault("rival_laps", rival_laps())
        kw.setdefault("model", ALWAYS)
        kw.setdefault("n_sims", 40)
        kw.setdefault("compounds", [17, 18, 19])
        return decide_under_red_flag(cur, race, prior, total_laps=TOTAL, **kw)

    def test_a_compound_is_chosen_and_the_odds_are_in_the_radio(self) -> None:
        d = self.decide()
        self.assertTrue(d["available"])
        self.assertEqual(d["action"], BOX)
        self.assertEqual(d["period"], "red")
        self.assertIsNotNone(d["compound"])
        self.assertEqual(d["red"]["position_now"], 3)
        self.assertEqual(d["red"]["laps_left"], TOTAL - 15)
        self.assertGreaterEqual(d["red"]["hold_pct"], 0)
        self.assertLessEqual(d["red"]["hold_pct"] + d["red"]["risk_pct"], 100)
        self.assertIn("% to hold P3 or better", decision_line(d))
        self.assertTrue(decision_line(d).startswith("Box, box."))

    def test_without_the_field_the_call_is_unavailable(self) -> None:
        d = self.decide(cars=None)
        self.assertFalse(d["available"])
        self.assertIn("positions", d["reason"])

    def test_without_rival_laps_the_call_is_unavailable(self) -> None:
        d = self.decide(rival_laps={})
        self.assertFalse(d["available"])
        self.assertIn("other cars", d["reason"])

    def test_no_laps_left(self) -> None:
        race, cur, prior = forced_stop_race()
        d = decide_under_red_flag(
            cur, race, prior, total_laps=cur.lap_number, cars=field(), player_index=2, rival_laps=rival_laps()
        )
        self.assertFalse(d["available"])

    def test_the_radio_line_for_the_leader(self) -> None:
        self.assertEqual(
            red_line({"compound": "C3", "red": {"hold_pct": 80, "position_now": 1}}),
            "Box, box. C3. 80% to stay P1.",
        )

    def test_brief_carries_the_odds(self) -> None:
        d = self.decide()
        brief = plan_track_decision(
            plan_track_radio(
                plan_radio({}, lap=15, live_lap=16, session_uid=9, vehicle_idx=21),
                TrackEvent("red_flag", "red", lap=16, session_time=1.0),
            ),
            d,
        )
        self.assertEqual(brief["action"], "BOX")
        self.assertEqual(brief["strategy"]["red"]["hold_pct"], d["red"]["hold_pct"])
        self.assertEqual(local_reply("will I recover positions?", brief), decision_line(d))
        self.assertEqual(local_reply("box?", brief), decision_line(d))


class OrchestratorTests(unittest.TestCase):
    def test_other_events_have_no_red_decision(self) -> None:
        orch = _orch(_source(15), 15)
        self.assertIsNone(orch.red_flag_decision(TrackEvent("sc_deployed", "sc", lap=16, session_time=1.0)))

    def test_no_strategy_model_is_unavailable(self) -> None:
        orch = _orch(_source(15), 15)
        orch.strategy_prior = None
        d = orch.red_flag_decision(TrackEvent("red_flag", "red", lap=16, session_time=1.0))
        self.assertFalse(d["available"])
        self.assertIn("not loaded", d["reason"])

    def test_a_failure_becomes_an_unavailable_decision(self) -> None:
        orch = _orch(_source(15), 15)
        with mock.patch.object(lre, "decide_under_red_flag", side_effect=RuntimeError("boom")):
            d = orch.red_flag_decision(TrackEvent("red_flag", "red", lap=16, session_time=1.0))
        self.assertFalse(d["available"])
        self.assertEqual(decision_line(d), "Strategy unavailable.")

    def test_update_field_keeps_last_laps_and_tyres(self) -> None:
        orch = LiveOrchestrator(source=object(), progress=MemoryProgress(), emit=False)
        orch.update_field(
            {
                "session_uid": 1,
                "player_car_index": 0,
                "cars_progress": [
                    {"index": 0, "position": 1, "delta_to_leader_ms": 0, "result_status": 2, "last_lap_time_ms": 80_000},
                    {"index": 1, "position": 2, "delta_to_leader_ms": 400, "result_status": 2, "last_lap_time_ms": 81_000},
                ],
                "cars_compounds": [{"index": 1, "tyre_compound_actual": 18, "tyres_age_laps": 7}],
            }
        )
        self.assertEqual(orch.field_laps[1], [81_000.0])
        self.assertEqual(orch.field_tyres[1], (18, 7))
        orch.update_field(
            {
                "session_uid": 1,
                "player_car_index": 0,
                "cars_progress": [
                    {"index": 1, "position": 2, "delta_to_leader_ms": 400, "result_status": 2, "last_lap_time_ms": 81_200},
                ],
            }
        )
        self.assertEqual(orch.field_laps[1], [81_000.0, 81_200.0])


class LiveFlowTests(unittest.TestCase):
    def test_red_flag_without_a_decider_only_announces(self) -> None:
        orch = mock.Mock()
        watcher = TrackStatusWatcher(debounce=1)
        red = {"event_type": "RDFL", "event_details": {}, "timestamp": 3.0}
        with (
            mock.patch.object(lre, "read_brief", lambda: plan_radio({}, lap=15, live_lap=16, action="STAY_OUT")),
            mock.patch.object(lre, "publish_radio"),
        ):
            lre.react_to_track_events(watcher, snap(0), decider=orch.track_decision)
            out = lre.react_to_track_events(watcher, {**snap(0), "events_recent": [red]}, decider=orch.track_decision)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["radio_line"], "Red flag.")
        orch.track_decision.assert_not_called()

    def test_red_flag_then_the_call(self) -> None:
        orch = mock.Mock()
        orch.red_flag_decision.return_value = {
            "available": True,
            "period": "red",
            "action": BOX,
            "compound": "C3",
            "reason": "fit C3",
            "red": {"hold_pct": 70, "position_now": 3, "risk_pct": 20, "better_pct": 10},
        }
        watcher = TrackStatusWatcher(debounce=1)
        store = {"brief": plan_radio({}, lap=15, live_lap=16, action="STAY_OUT")}
        published = []
        red = {"event_type": "RDFL", "event_details": {}, "timestamp": 3.0}
        with (
            mock.patch.object(lre, "read_brief", lambda: store["brief"]),
            mock.patch.object(lre, "commit_radio", lambda radio, path=None: store.update(brief=radio) or radio),
            mock.patch.object(lre, "publish_live_message", lambda **kw: published.append(kw)),
        ):
            lre.react_to_track_events(watcher, snap(0), decider=orch.track_decision, red_decider=orch.red_flag_decision)
            lre.react_to_track_events(
                watcher,
                {**snap(0), "events_recent": [red]},
                decider=orch.track_decision,
                red_decider=orch.red_flag_decision,
            )
        self.assertEqual(
            [p["text"] for p in published],
            [
                "Red flag.",
                "Box, box. C3. 70% to hold P3 or better. Check tyre selection on the MFD and confirm the stop.",
            ],
        )
        orch.track_decision.assert_not_called()
        orch.red_flag_decision.assert_called_once()


if __name__ == "__main__":
    unittest.main()
