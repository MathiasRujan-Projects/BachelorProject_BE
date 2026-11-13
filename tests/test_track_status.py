"""Track status watcher: SC, VSC and red flag transitions from live snapshots."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.state import EVENTS_RECENT_MAX, TelemetryState  # noqa: E402
from telemetry.track_status import (  # noqa: E402
    KIND_RED_FLAG,
    KIND_RESTART,
    KIND_SC_DEPLOYED,
    KIND_SC_ENDING,
    KIND_VSC_DEPLOYED,
    PHASE_GREEN,
    PHASE_RED,
    PHASE_SC,
    PHASE_VSC,
    TrackStatusWatcher,
    is_telemetry_gap,
    live_status,
)


def snap(status=0, *, lap=10, uid=111, t=100.0, events=None):
    return {
        "session_uid": uid,
        "session_time": t,
        "lap": {"current_lap_num": lap},
        "session_data": {"safety_car_status": status},
        "events_recent": list(events or []),
    }


def scar(event_type, *, t=100.0, sc_type=1):
    return {
        "event_type": "SCAR",
        "event_details": {"safety_car_type": sc_type, "event_type": event_type},
        "timestamp": t,
    }


def kinds(events):
    return [e.kind for e in events]


def feed(watcher, *snaps):
    out = []
    for s in snaps:
        out.extend(watcher.update(s))
    return out


class SafetyCarTests(unittest.TestCase):
    def test_first_reading_is_baseline_and_quiet(self) -> None:
        w = TrackStatusWatcher()
        self.assertEqual(feed(w, snap(0), snap(0)), [])
        self.assertEqual(w.phase, PHASE_GREEN)

    def test_started_mid_safety_car_is_quiet_unless_asked(self) -> None:
        quiet = TrackStatusWatcher()
        self.assertEqual(feed(quiet, snap(1), snap(1)), [])
        self.assertEqual(quiet.phase, PHASE_SC)
        loud = TrackStatusWatcher(announce_initial=True)
        self.assertEqual(kinds(feed(loud, snap(1))), [KIND_SC_DEPLOYED])

    def test_safety_car_deployed_once_after_debounce(self) -> None:
        w = TrackStatusWatcher(debounce=2)
        out = feed(w, snap(0), snap(1, lap=8), snap(1, lap=8), snap(1, lap=8), snap(1, lap=8))
        self.assertEqual(kinds(out), [KIND_SC_DEPLOYED])
        self.assertEqual(out[0].lap, 8)
        self.assertEqual(w.phase, PHASE_SC)
        self.assertTrue(w.active)

    def test_single_bad_packet_does_not_fire(self) -> None:
        w = TrackStatusWatcher(debounce=2)
        self.assertEqual(feed(w, snap(0), snap(1), snap(0), snap(1), snap(0), snap(0)), [])
        self.assertEqual(w.phase, PHASE_GREEN)

    def test_debounce_one_is_immediate(self) -> None:
        w = TrackStatusWatcher(debounce=1)
        self.assertEqual(kinds(feed(w, snap(0), snap(1))), [KIND_SC_DEPLOYED])

    def test_restart_when_green_again(self) -> None:
        w = TrackStatusWatcher(debounce=1)
        out = feed(w, snap(0), snap(1), snap(1), snap(0, lap=12), snap(0, lap=12))
        self.assertEqual(kinds(out), [KIND_SC_DEPLOYED, KIND_RESTART])
        self.assertEqual(w.phase, PHASE_GREEN)
        self.assertFalse(w.active)

    def test_second_period_fires_again(self) -> None:
        w = TrackStatusWatcher(debounce=1)
        out = feed(w, snap(0), snap(1), snap(0), snap(1), snap(0))
        self.assertEqual(kinds(out), [KIND_SC_DEPLOYED, KIND_RESTART, KIND_SC_DEPLOYED, KIND_RESTART])
        self.assertEqual(w.counts[KIND_SC_DEPLOYED], 2)

    def test_returning_event_announces_ending_once(self) -> None:
        w = TrackStatusWatcher(debounce=1)
        feed(w, snap(0), snap(1))
        returning = scar(1, t=150.0)
        out = feed(w, snap(1, events=[returning]), snap(1, events=[returning]))
        self.assertEqual(kinds(out), [KIND_SC_ENDING])

    def test_returning_event_ignored_when_no_safety_car(self) -> None:
        w = TrackStatusWatcher(debounce=1)
        out = feed(w, snap(0), snap(0, events=[scar(1)]))
        self.assertEqual(out, [])

    def test_old_events_at_start_are_not_replayed(self) -> None:
        old = [{"event_type": "RDFL", "event_details": {}, "timestamp": 5.0}]
        w = TrackStatusWatcher(debounce=1)
        self.assertEqual(feed(w, snap(0, events=old), snap(0, events=old)), [])

    def test_formation_lap_is_not_a_safety_car(self) -> None:
        w = TrackStatusWatcher(debounce=1)
        out = feed(w, snap(3), snap(3), snap(0), snap(0))
        self.assertEqual(out, [])
        self.assertEqual(w.phase, PHASE_GREEN)

    def test_missing_or_bad_data_changes_nothing(self) -> None:
        w = TrackStatusWatcher(debounce=1)
        feed(w, snap(0))
        self.assertEqual(w.update(None), [])
        self.assertEqual(w.update({}), [])
        self.assertEqual(w.update({"session_uid": 111, "session_data": {"safety_car_status": 9}}), [])
        self.assertEqual(w.update({"session_uid": 111, "session_data": {"safety_car_status": "x"}}), [])
        self.assertEqual(w.phase, PHASE_GREEN)

    def test_a_missing_packet_is_not_a_new_session(self) -> None:
        self.assertTrue(is_telemetry_gap(None))
        self.assertTrue(is_telemetry_gap({}))
        self.assertTrue(is_telemetry_gap({"session_uid": 0, "session_data": {"safety_car_status": 0}}))
        self.assertFalse(is_telemetry_gap(snap(1)))
        w = TrackStatusWatcher(debounce=1)
        feed(w, snap(0), snap(1))
        self.assertEqual(w.phase, PHASE_SC)
        # uid 0 is an empty listener value. It must not clear the safety car.
        self.assertEqual(w.update({"session_uid": 0}), [])
        self.assertEqual(w.phase, PHASE_SC)
        self.assertEqual(w._session_uid, 111)

    def test_new_session_resets_the_watcher(self) -> None:
        w = TrackStatusWatcher(debounce=1)
        feed(w, snap(0, uid=1), snap(1, uid=1))
        self.assertEqual(w.phase, PHASE_SC)
        self.assertEqual(w.update(snap(0, uid=2)), [])
        self.assertEqual(w.phase, PHASE_GREEN)
        self.assertEqual(kinds(feed(w, snap(1, uid=2))), [KIND_SC_DEPLOYED])


class VirtualSafetyCarTests(unittest.TestCase):
    def test_vsc_deployed_and_over(self) -> None:
        w = TrackStatusWatcher(debounce=1)
        out = feed(w, snap(0), snap(2), snap(2), snap(0))
        self.assertEqual(kinds(out), [KIND_VSC_DEPLOYED, KIND_RESTART])

    def test_vsc_upgrades_to_full_safety_car(self) -> None:
        w = TrackStatusWatcher(debounce=1)
        out = feed(w, snap(0), snap(2), snap(1))
        self.assertEqual(kinds(out), [KIND_VSC_DEPLOYED, KIND_SC_DEPLOYED])
        self.assertEqual(w.phase, PHASE_SC)

    def test_vsc_phase(self) -> None:
        w = TrackStatusWatcher(debounce=1)
        feed(w, snap(0), snap(2))
        self.assertEqual(w.phase, PHASE_VSC)


class RedFlagTests(unittest.TestCase):
    def test_red_flag_lasts_until_lights_out(self) -> None:
        w = TrackStatusWatcher(debounce=1)
        red = {"event_type": "RDFL", "event_details": {}, "timestamp": 200.0}
        lights = {"event_type": "LGOT", "event_details": {}, "timestamp": 500.0}
        out = feed(
            w,
            snap(0),
            snap(0, events=[red]),
            snap(0, events=[red]),
            snap(0, events=[red, lights]),
            snap(0, events=[red, lights]),
        )
        self.assertEqual(kinds(out), [KIND_RED_FLAG, KIND_RESTART])
        self.assertEqual(w.phase, PHASE_GREEN)

    def test_red_flag_phase_is_active(self) -> None:
        w = TrackStatusWatcher(debounce=1)
        feed(w, snap(0), snap(0, events=[{"event_type": "RDFL", "event_details": {}, "timestamp": 1.0}]))
        self.assertEqual(w.phase, PHASE_RED)
        self.assertTrue(w.active)

    def test_lights_out_at_race_start_is_ignored(self) -> None:
        w = TrackStatusWatcher(debounce=1)
        lights = {"event_type": "LGOT", "event_details": {}, "timestamp": 3.0}
        self.assertEqual(feed(w, snap(0), snap(0, events=[lights])), [])


class LiveStatusTests(unittest.TestCase):
    def test_live_status(self) -> None:
        self.assertEqual(live_status(snap(2)), 2)
        self.assertIsNone(live_status({}))
        self.assertIsNone(live_status(None))


class StateBufferTests(unittest.TestCase):
    """The watcher relies on TelemetryState keeping more than the newest event."""

    def test_events_are_kept_in_order(self) -> None:
        st = TelemetryState()
        st.update({"events": {"event_type": "SCAR", "timestamp": 1.0, "event_details": {"event_type": 0}}})
        st.update({"events": {"event_type": "COLL", "timestamp": 2.0, "event_details": {}}})
        latest = st.get_latest()
        self.assertEqual(latest["events"]["event_type"], "COLL")
        self.assertEqual([e["event_type"] for e in latest["events_recent"]], ["SCAR", "COLL"])

    def test_buffer_is_bounded(self) -> None:
        st = TelemetryState()
        for i in range(EVENTS_RECENT_MAX + 10):
            st.update({"events": {"event_type": "SPTP", "timestamp": float(i), "event_details": {}}})
        recent = st.get_latest()["events_recent"]
        self.assertEqual(len(recent), EVENTS_RECENT_MAX)
        self.assertEqual(recent[-1]["timestamp"], float(EVENTS_RECENT_MAX + 9))

    def test_update_without_event_keeps_buffer(self) -> None:
        st = TelemetryState()
        st.update({"events": {"event_type": "RDFL", "timestamp": 1.0, "event_details": {}}})
        st.update({"speed": 100})
        self.assertEqual(len(st.get_latest()["events_recent"]), 1)

    def test_watcher_sees_scar_after_newer_event(self) -> None:
        st = TelemetryState()
        w = TrackStatusWatcher(debounce=1)
        base = {"session_uid": 7, "session_data": {"safety_car_status": 0}}
        st.update(base)
        w.update(st.get_latest())
        st.update({"session_data": {"safety_car_status": 1}})
        st.update({"events": {"event_type": "SCAR", "timestamp": 1.0, "event_details": {"safety_car_type": 1, "event_type": 0}}})
        st.update({"events": {"event_type": "COLL", "timestamp": 2.0, "event_details": {}}})
        self.assertEqual(kinds(w.update(st.get_latest())), [KIND_SC_DEPLOYED])


if __name__ == "__main__":
    unittest.main()
