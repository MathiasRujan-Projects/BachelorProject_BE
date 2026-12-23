"""Formation hold, pre-start draft, and related strategy fixes."""
from __future__ import annotations

import unittest
from unittest import mock

from telemetry.formation_hold import REGISTRY, in_formation_hold
from telemetry.live_race_engineer import InLapPulser
from telemetry.formation_prerace import DRAFT_STORE, PreRaceDraftStore, _spec_from_live
from telemetry.red_flag_strategy import decide_under_red_flag
from telemetry.strategy_planner import _validate_stops
from telemetry.track_status import PHASE_FORMATION, TrackStatusWatcher


def snap(status=0, *, lap=10, uid=111, t=100.0, events=None):
    return {
        "session_uid": uid,
        "session_time": t,
        "lap": {"current_lap_num": lap},
        "session_data": {"safety_car_status": status},
        "events_recent": list(events or []),
    }


def feed(watcher, *snaps):
    out = []
    for s in snaps:
        out.extend(watcher.update(s))
    return out


def _race_tel(*, safety: int, lap: int = 1, compound: int = 19, age: int = 0, uid: int = 99, total: int = 20, t: float = 1.0) -> dict:
    return {
        "session_uid": uid,
        "session_time": t,
        "session": {"session_type": 15, "total_laps": total, "weather": 0, "safety_car_status": safety},
        "session_data": {"safety_car_status": safety},
        "lap": {"current_lap_num": lap},
        "race_state": {"lap_number": lap},
        "tyre_data": {"tyre_compound_actual": compound, "tyre_age_laps": age},
        "fuel": {"in_tank": 99.0},
    }


class FormationHoldTests(unittest.TestCase):
    def setUp(self) -> None:
        REGISTRY.reset()
        self.reg = REGISTRY

    def test_hold_suppresses_lap_rows_until_lgot(self) -> None:
        p1 = self.reg.apply_parsed(_race_tel(safety=3, lap=1, compound=19))
        self.assertTrue(p1.get("_formation_hold"))
        self.reg.observe({**_race_tel(safety=3, lap=1), "events": {"event_type": "LGOT", "timestamp": 2.0}})
        p2 = self.reg.apply_parsed(_race_tel(safety=0, lap=1, compound=19))
        self.assertFalse(p2.get("_formation_hold"))
        rows = self.reg.filter_pg_rows(p2, [("race_state", {"lap_number": 1, "session_uid": 99, "vehicle_idx": 21})])
        self.assertEqual(rows[0][1]["lap_number"], 1)

    def test_shared_counter_variant_maps_lap_two(self) -> None:
        self.reg.observe({**_race_tel(safety=3, lap=1), "events": {"event_type": "LGOT", "timestamp": 2.0}})
        state = self.reg.session(99)
        assert state is not None
        self.assertIsNone(state.race_lap(1))
        self.reg.observe(_race_tel(safety=0, lap=1))
        self.assertEqual(state.counter_mode, "shared_one")
        self.assertEqual(state.race_lap(1), 1)
        self.assertEqual(state.race_lap(2), 2)

    def test_increment_variant_after_formation_lap(self) -> None:
        self.reg.observe(_race_tel(safety=3, lap=1))
        self.reg.observe({**_race_tel(safety=3, lap=1), "events": {"event_type": "LGOT", "timestamp": 2.0}})
        self.reg.observe(_race_tel(safety=0, lap=2))
        state = self.reg.session(99)
        assert state is not None
        self.assertEqual(state.counter_mode, "increments")
        self.assertEqual(state.race_lap(2), 1)

    def test_passthrough_when_no_formation_status(self) -> None:
        state = self.reg.observe(_race_tel(safety=0, lap=3))
        self.assertTrue(state.passthrough)
        self.assertEqual(state.race_lap(3), 3)

    def test_in_formation_hold_helper(self) -> None:
        tel = _race_tel(safety=3, lap=1)
        self.reg.observe(tel)
        tel = dict(tel)
        tel["_formation_hold"] = True
        self.assertTrue(in_formation_hold(tel))

    def test_single_green_glitch_does_not_end_hold(self) -> None:
        REGISTRY.reset()
        self.reg.apply_parsed(_race_tel(safety=3, lap=1, uid=66))
        glitch = self.reg.apply_parsed(_race_tel(safety=0, lap=1, uid=66, t=2.0))
        back = self.reg.apply_parsed(_race_tel(safety=3, lap=1, uid=66, t=2.1))
        state = self.reg.session(66)
        assert state is not None
        self.assertFalse(state.lgot_seen)
        self.assertTrue(glitch.get("_formation_hold") or back.get("_formation_hold"))

    def test_green_without_lgot_maps_first_race_laps(self) -> None:
        REGISTRY.reset()
        self.reg.apply_parsed(_race_tel(safety=3, lap=1, uid=88, total=44))
        self.reg.apply_parsed(_race_tel(safety=0, lap=1, uid=88, total=44, t=2.0))
        p_green = self.reg.apply_parsed(_race_tel(safety=0, lap=1, uid=88, total=44, t=2.5))
        self.assertFalse(p_green.get("_formation_hold"))
        state = self.reg.session(88)
        assert state is not None
        self.assertTrue(state.lgot_seen)
        self.assertIsNotNone(state.synthetic_lgot_reason)
        self.reg.apply_parsed(_race_tel(safety=0, lap=2, uid=88, total=44, t=3.0))
        rows = self.reg.filter_pg_rows(
            _race_tel(safety=0, lap=2, uid=88),
            [("race_state", {"lap_number": 2, "session_uid": 88, "vehicle_idx": 21})],
        )
        self.assertEqual(rows[0][1]["lap_number"], state.race_lap(2))

    def test_rfl_during_formation_deferred_until_not_formation_status(self) -> None:
        REGISTRY.reset()
        self.reg.apply_parsed(_race_tel(safety=3, lap=1, uid=77))
        p_rfl = self.reg.apply_parsed(
            {**_race_tel(safety=3, lap=1, uid=77), "events_recent": [{"event_type": "RDFL", "timestamp": 1.5}]}
        )
        state = self.reg.session(77)
        assert state is not None
        self.assertFalse(state.lgot_seen)
        self.assertEqual(state.pending_synthetic_reason, "formation_interrupted_red_flag")
        self.assertTrue(p_rfl.get("_formation_hold"))
        p_green = self.reg.apply_parsed(_race_tel(safety=0, lap=1, uid=77, t=2.0))
        self.reg.apply_parsed(_race_tel(safety=0, lap=1, uid=77, t=2.6))
        self.assertTrue(state.lgot_seen)
        self.assertIn("formation_interrupted", str(state.synthetic_lgot_reason or ""))
        self.assertIsNone(state.race_lap(1))
        self.reg.apply_parsed(_race_tel(safety=0, lap=2, uid=77, t=3.0))
        self.assertEqual(state.race_lap(2), 1)

    def test_long_formation_no_false_lgot_real_lgot_freezes_draft(self) -> None:
        from telemetry.formation_prerace import DRAFT_STORE, PreRaceDraftStore

        REGISTRY.reset()
        DRAFT_STORE.reset()
        uid = 901
        store = PreRaceDraftStore()
        builds: list[dict] = []

        def build(spec, _prior):
            builds.append(dict(spec))
            return {"status": "ready", "recommended": {"stops": 0, "pit_laps": []}}

        def feed(**kw):
            tel = _race_tel(safety=3, lap=1, uid=uid, **kw)
            tel["_formation_hold"] = True
            applied = REGISTRY.apply_parsed(tel)
            tel.update({k: applied[k] for k in ("_formation_hold",) if k in applied})
            store.maybe_update(tel, prior=None, packet_age_s=0.0, build=build)
            return applied

        feed(t=0.0, compound=19)
        feed(t=200.0, compound=17)
        self.assertEqual(len(builds), 2)
        self.assertEqual(builds[-1].get("start_compound"), 17)
        state = self.reg.session(uid)
        assert state is not None
        self.assertFalse(state.lgot_seen)
        self.reg.apply_parsed(_race_tel(safety=3, lap=1, uid=uid, t=300.0, compound=17))
        self.assertFalse(state.lgot_seen)
        self.reg.observe(
            {**_race_tel(safety=0, lap=1, uid=uid, t=300.5, compound=17), "events": {"event_type": "LGOT", "timestamp": 300.5}}
        )
        self.assertTrue(state.lgot_seen)
        self.assertIsNone(state.synthetic_lgot_reason)
        store.maybe_update(
            REGISTRY.apply_parsed(_race_tel(safety=0, lap=1, uid=uid, t=300.6, compound=17)),
            prior=None,
            packet_age_s=0.0,
            build=build,
        )
        self.assertGreaterEqual(len(builds), 3)
        self.assertEqual(builds[-1].get("start_compound"), 17)
        snap = REGISTRY.lights_out_snapshot(uid)
        self.assertEqual(snap.get("compound"), 17)

    def test_lapless_tyre_and_fuel_rows_kept_after_lgot(self) -> None:
        uid = 501
        self.reg.observe({**_race_tel(safety=3, lap=1, uid=uid), "events": {"event_type": "LGOT", "timestamp": 2.0}})
        lapless = {
            "session_uid": uid,
            "session_time": 5.0,
            "session": {"session_type": 15, "total_laps": 20, "weather": 0, "safety_car_status": 0},
            "session_data": {"safety_car_status": 0},
            "tyre_data": {"tyre_compound_actual": 16, "tyre_age_laps": 1},
            "fuel": {"in_tank": 88.5},
        }
        self.assertFalse(self.reg.apply_parsed(lapless).get("_formation_hold"))
        rows = [
            ("tyre_state", {"session_uid": uid, "vehicle_idx": 21, "tyre_compound_actual": 16}),
            ("strategy_state", {"session_uid": uid, "vehicle_idx": 21, "fuel_kg": 88.5}),
        ]
        kept = self.reg.filter_pg_rows(lapless, rows)
        self.assertEqual(len(kept), 2)
        self.assertEqual({t for t, _ in kept}, {"tyre_state", "strategy_state"})

    def test_lapless_car_telemetry_kept_after_lgot(self) -> None:
        uid = 502
        self.reg.observe({**_race_tel(safety=3, lap=1, uid=uid), "events": {"event_type": "LGOT", "timestamp": 2.0}})
        lapless = {
            "session_uid": uid,
            "session_time": 6.0,
            "session": {"session_type": 15, "safety_car_status": 0},
            "session_data": {"safety_car_status": 0},
            "car_telemetry": {"speed": 280, "throttle": 100},
        }
        rows = [("car_telemetry", {"session_uid": uid, "vehicle_idx": 21, "speed_kph": 280})]
        kept = self.reg.filter_pg_rows(lapless, rows)
        self.assertEqual(len(kept), 1)
        self.assertFalse(in_formation_hold(lapless))

    def test_formation_still_suppresses_lap_numbered_rows_before_lgot(self) -> None:
        uid = 503
        during = _race_tel(safety=3, lap=1, uid=uid)
        self.assertTrue(self.reg.apply_parsed(during).get("_formation_hold"))
        rows = [("tyre_state", {"session_uid": uid, "vehicle_idx": 21, "lap_number": 1})]
        self.assertEqual(self.reg.filter_pg_rows(during, rows), [])

    def test_start_cue_only_during_hold_via_inlap_pulser(self) -> None:
        REGISTRY.reset()
        tel = _race_tel(safety=3, lap=1, uid=55, total=44)
        tel = REGISTRY.apply_parsed(tel)
        published: list[dict] = []
        pulser = InLapPulser(interval_s=0.0, fetch=lambda: tel)

        def _record(**kwargs):
            published.append(kwargs)
            return None

        with (
            mock.patch("telemetry.live_race_engineer.publish_live_message", side_effect=_record),
            mock.patch("telemetry.phase9_radio.load_available", return_value={"start_formation_v1"}),
            mock.patch(
                "telemetry.phase9_radio.formation_lap_pool",
                return_value=[
                    {"id": "start_formation_v1", "text": "Formation lap.", "group": "formation", "trigger": "formation_lap"}
                ],
            ),
        ):
            pulser.maybe_emit(emit=True)
            pulser._cues.green_done = False  # ensure no accidental green path
            green_tel = REGISTRY.apply_parsed(_race_tel(safety=0, lap=1, uid=55, total=44, t=2.0))
            pulser.fetch = lambda: green_tel
            pulser.maybe_emit(emit=True)
        kinds = [p.get("kind") for p in published]
        self.assertEqual(kinds.count("lap_radio"), 1)
        self.assertTrue(any("Formation" in str(p.get("text") or "") for p in published))


class PreRaceDraftTests(unittest.TestCase):
    def setUp(self) -> None:
        DRAFT_STORE.reset()

    def test_draft_uses_fitted_c3(self) -> None:
        store = PreRaceDraftStore()
        built: list[dict] = []

        def build(spec, _prior):
            built.append(dict(spec))
            return {"status": "ready", "recommended": {"stops": 1, "pit_laps": [12], "compound_codes": [17]}}

        tel = _race_tel(safety=3, lap=1, compound=19)
        tel["_formation_hold"] = True
        store.maybe_update(tel, prior=None, packet_age_s=0.0, build=build)
        self.assertEqual(built[-1]["start_compound"], 19)

    def test_rebuild_when_compound_changes_in_hold(self) -> None:
        store = PreRaceDraftStore()
        builds = 0

        def build(spec, _prior):
            nonlocal builds
            builds += 1
            return {"status": "ready", "recommended": {"stops": 0, "pit_laps": []}}

        tel = _race_tel(safety=3, lap=1, compound=19)
        tel["_formation_hold"] = True
        store.maybe_update(tel, prior=None, packet_age_s=0.0, build=build)
        tel = _race_tel(safety=3, lap=1, compound=17)
        tel["_formation_hold"] = True
        store.maybe_update(tel, prior=None, packet_age_s=0.0, build=build)
        self.assertEqual(builds, 2)

    def test_wet_inters_draft(self) -> None:
        spec = _spec_from_live(_race_tel(safety=3, lap=1, compound=7) | {"session": {"session_type": 15, "total_laps": 30, "weather": 3}}, 0.0)
        if not spec.get("stale"):
            self.assertEqual(spec.get("start_compound"), 7)
            self.assertEqual(spec.get("weather_scenario"), "wet")


class RedFlagRuleTests(unittest.TestCase):
    def test_validate_stops_allows_inters_then_one_dry(self) -> None:
        basis = {
            "total_laps": 40,
            "compound_rule": "compound_change_required",
            "used_compounds": [7],
            "models": {"16": {}, "17": {}, "18": {}, "7": {}},
            "spare_sets": {"16": [{}], "17": [{}], "18": [{}], "7": [{}]},
        }
        errors = _validate_stops(basis, 16, [(20, 18)])
        self.assertEqual(errors, [])


class TrackStatusFormationLgotTests(unittest.TestCase):
    def test_formation_lgot_returns_green_without_restart_event(self) -> None:
        w = TrackStatusWatcher(debounce=1)
        feed(w, snap(3), snap(3))
        self.assertEqual(w.phase, PHASE_FORMATION)
        lights = {"event_type": "LGOT", "event_details": {}, "timestamp": 3.0}
        out = feed(w, snap(3, events=[lights]))
        self.assertEqual(out, [])


if __name__ == "__main__":
    unittest.main()