"""In-race setup advisor: telemetry-grounded rules, persistence, no spam, no auto-apply."""
from __future__ import annotations

import struct
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.parser import HEADER_FORMAT, parse_f1_packet  # noqa: E402
from telemetry.setup_advisor import MIN_LAPS_BETWEEN, SetupAdvisor, classify_frame  # noqa: E402
from telemetry.state import TelemetryState  # noqa: E402
from telemetry.decision_engine import PRIORITY_SETUP, PRIORITY_STRATEGY, decide  # noqa: E402
from tests.test_decision_engine import _pred, _s  # noqa: E402
from telemetry.ml_models import extract_features  # noqa: E402
from telemetry.race_state import build_race_state  # noqa: E402

UID = 1234567
PLAYER = 3


def _header(packet_id: int) -> bytes:
    return struct.pack(HEADER_FORMAT, 2025, 25, 1, 0, 1, packet_id, UID, 321.5, 500, 900, PLAYER, 255)


def _motion_ex(speed=(50, 50, 50, 50), slip_ratio=(0.0, 0.0, 0.0, 0.0), slip_angle=(0.0, 0.0, 0.0, 0.0)) -> bytes:
    body = bytearray(96)
    struct.pack_into("<4f", body, 48, *speed)
    struct.pack_into("<4f", body, 64, *slip_ratio)
    struct.pack_into("<4f", body, 80, *slip_angle)
    return _header(13) + bytes(body)


def _evidence(n=80, spin=0.0, front_lock=0.0, rear_lock=0.0, understeer=0.0) -> dict:
    return {
        "n": n,
        "has_wheel": True,
        "spin_frac": spin,
        "front_lock_frac": front_lock,
        "rear_lock_frac": rear_lock,
        "understeer_frac": understeer,
    }


def _tel(**kwargs) -> dict:
    base = {
        "session_uid": 1,
        "setup_evidence": _evidence(spin=0.2),
        "car_setup": {"on_throttle_diff": 58, "brake_bias": 56, "front_wing": 8},
    }
    base.update(kwargs)
    return base


class ClassifyTests(unittest.TestCase):
    def test_rear_spin_on_exit(self) -> None:
        f = classify_frame(0.8, 0.0, 0.1, 90.0, [0.15, 0.12, 0.01, 0.01], [0.02, 0.02, 0.03, 0.03])
        self.assertTrue(f["spin"])
        self.assertFalse(f["front_lock"])

    def test_front_lock_under_braking(self) -> None:
        f = classify_frame(0.0, 0.7, 0.0, 180.0, [-0.02, -0.02, -0.12, -0.14], None)
        self.assertTrue(f["front_lock"])
        self.assertFalse(f["spin"])

    def test_no_invented_understeer_without_slip_angle(self) -> None:
        f = classify_frame(0.4, 0.0, 0.6, 120.0, [0.02, 0.02, 0.02, 0.02], None)
        self.assertFalse(f["understeer"])


class ParserMotionExTests(unittest.TestCase):
    def test_slip_channels(self) -> None:
        parsed = parse_f1_packet(_motion_ex(slip_ratio=(0.1, 0.2, 0.3, 0.4), slip_angle=(0.01, 0.02, 0.03, 0.04)))
        self.assertEqual(parsed["wheel"]["slip_ratio"], [0.1, 0.2, 0.3, 0.4])
        self.assertEqual(parsed["wheel"]["slip_angle"], [0.01, 0.02, 0.03, 0.04])

    def test_short_packet_is_ignored(self) -> None:
        self.assertIsNone(parse_f1_packet(_header(13) + bytes(40)))


class StateEvidenceTests(unittest.TestCase):
    def test_live_state_accumulates_wheel_and_inputs(self) -> None:
        st = TelemetryState()
        st.update({"session_uid": 1, "driver_inputs": {"throttle": 0.8, "brake": 0.0, "steer": 0.1, "speed": 90}})
        st.update(parse_f1_packet(_motion_ex(slip_ratio=(0.2, 0.18, 0.01, 0.01))))
        ev = st.get_latest()["setup_evidence"]
        self.assertTrue(ev["has_wheel"])
        self.assertEqual(ev["n"], 1)
        self.assertGreater(ev["spin_frac"], 0)

    def test_session_change_clears_evidence(self) -> None:
        st = TelemetryState()
        st.update({"session_uid": 1, "driver_inputs": {"throttle": 0.8, "brake": 0.0, "steer": 0.0, "speed": 90}})
        st.update(parse_f1_packet(_motion_ex(slip_ratio=(0.2, 0.2, 0.0, 0.0))))
        st.update({"session_uid": 2})
        self.assertEqual(st.get_latest()["setup_evidence"]["n"], 0)


class AdvisorTests(unittest.TestCase):
    def test_wheelspin_drops_on_throttle_diff(self) -> None:
        rec = SetupAdvisor().recommend(_tel(setup_evidence=_evidence(spin=0.25)), lap=10)
        self.assertIsNotNone(rec)
        self.assertEqual(rec["control"], "on_throttle_diff")
        self.assertEqual(rec["delta"], -2)
        self.assertEqual(rec["from_value"], 58)
        self.assertEqual(rec["to_value"], 56)

    def test_no_call_without_wheel_or_sparse_samples(self) -> None:
        self.assertIsNone(SetupAdvisor().recommend({"setup_evidence": {"n": 5, "has_wheel": True, "spin_frac": 1.0}}, lap=10))
        self.assertIsNone(SetupAdvisor().recommend({"setup_evidence": {"n": 80, "has_wheel": False}}, lap=10))
        self.assertIsNone(SetupAdvisor().recommend(None, lap=10))

    def test_brake_bias_needs_a_clear_end(self) -> None:
        rec = SetupAdvisor().recommend(_tel(setup_evidence=_evidence(front_lock=0.2, rear_lock=0.19)), lap=10)
        self.assertIsNone(rec)
        rec = SetupAdvisor().recommend(_tel(setup_evidence=_evidence(front_lock=0.2, rear_lock=0.02)), lap=10)
        self.assertEqual(rec["control"], "brake_bias")
        self.assertEqual(rec["delta"], -1)

    def test_front_wing_only_at_a_stop_and_not_on_worn_tyres(self) -> None:
        tel = _tel(setup_evidence=_evidence(understeer=0.3))
        self.assertIsNone(SetupAdvisor().recommend(tel, lap=10, pit_this_lap=False, box_this_lap=False))
        rec = SetupAdvisor().recommend(tel, lap=10, box_this_lap=True)
        self.assertEqual(rec["control"], "front_wing")
        self.assertIsNone(
            SetupAdvisor().recommend(tel, lap=10, box_this_lap=True, tyre_wear=55.0)
        )
        self.assertIsNone(
            SetupAdvisor().recommend(tel, lap=10, box_this_lap=True, wing_damage=20.0)
        )

    def test_cooldown_and_no_instant_reverse(self) -> None:
        adv = SetupAdvisor()
        first = adv.recommend(_tel(setup_evidence=_evidence(front_lock=0.3)), lap=10)
        self.assertEqual(first["control"], "brake_bias")
        self.assertEqual(first["delta"], -1)
        self.assertIsNone(adv.recommend(_tel(setup_evidence=_evidence(front_lock=0.3)), lap=10 + MIN_LAPS_BETWEEN - 1))
        rear = _tel(setup_evidence=_evidence(rear_lock=0.3))
        self.assertIsNone(adv.recommend(rear, lap=10 + MIN_LAPS_BETWEEN))
        rec = adv.recommend(rear, lap=10 + MIN_LAPS_BETWEEN + 1)
        self.assertEqual(rec["control"], "brake_bias")
        self.assertEqual(rec["delta"], 1)

    def test_does_not_exceed_legal_range(self) -> None:
        rec = SetupAdvisor().recommend(
            _tel(car_setup={"on_throttle_diff": 50, "brake_bias": 56, "front_wing": 8},
                 setup_evidence=_evidence(spin=0.3)),
            lap=10,
        )
        self.assertIsNone(rec)

    def test_decision_engine_keeps_setup_below_box(self) -> None:
        cur = _s(20, tyre_age_at_start=22, lap_in_stint=20)
        setup = {
            "action": "on_throttle_diff_down",
            "control": "on_throttle_diff",
            "delta": -2,
            "from_value": 58,
            "to_value": 56,
            "reason": "spin",
            "confidence": 0.6,
            "evidence": {"n_samples": 80},
        }
        hist = [cur]
        d = decide(
            state=build_race_state(cur, hist),
            current=cur,
            features=extract_features(cur, hist),
            predictions=_pred(next_wear_delta=3.6),
            strategy={"available": True, "box_this_lap": True, "box_now_vs_stay_s": -4.0},
            setup=setup,
        )
        self.assertEqual(d["action"], "BOX")
        self.assertEqual(d["items"][0]["priority"], PRIORITY_STRATEGY)
        self.assertEqual(d["items"][1]["priority"], PRIORITY_SETUP)
        self.assertEqual(d["setup"]["control"], "on_throttle_diff")


class EarlyStintDecisionTests(unittest.TestCase):
    def test_strategy_cannot_box_before_early_stint_laps(self) -> None:
        cur = _s(3, tyre_age_at_start=2, lap_in_stint=3)
        hist = [cur]
        d = decide(
            state=build_race_state(cur, hist),
            current=cur,
            features=extract_features(cur, hist),
            predictions=_pred(),
            strategy={"available": True, "box_this_lap": True, "box_now_vs_stay_s": -8.0},
        )
        self.assertNotEqual(d["action"], "BOX")
        self.assertNotIn("BOX", d["scores"])


if __name__ == "__main__":
    unittest.main()
