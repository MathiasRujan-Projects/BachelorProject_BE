"""Weather snapshot, shadow strategy, and pit wording. Fixtures are not live F1 26 captures."""
from __future__ import annotations

import struct
import unittest

from telemetry.parser import PACKET_HEADER_SIZE, SESSION_2026_SIZE, parse_f1_packet
from telemetry.pit_instruction import append_box_reminder, box_reminder
from telemetry.state import TelemetryState
from telemetry.voice_talkback.context import build_context
from telemetry.voice_talkback.intents import classify
from telemetry.voice_talkback.query import answer_text
from telemetry.weather_snapshot import snapshot_from_telemetry
from telemetry.weather_strategy_shadow import evaluate


def _header(packet_id: int, uid: int = 42, t: float = 10.0) -> bytes:
    from telemetry.parser import HEADER_FORMAT
    return struct.pack(HEADER_FORMAT, 2026, 26, 1, 0, 1, packet_id, uid, t, 1, 1, 0, 255)


def _session_packet(samples, *, weather: int = 0, track: int = 32, air: int = 24, accuracy: int = 1) -> bytes:
    body = bytearray(SESSION_2026_SIZE - PACKET_HEADER_SIZE)
    body[0] = weather
    body[1] = track & 0xFF
    body[2] = air & 0xFF
    body[6] = 15
    body[126] = len(samples)
    for index, sample in enumerate(samples):
        struct.pack_into("<BBBbbbbB", body, 127 + index * 8, *sample)
    body[639] = accuracy
    return _header(1) + bytes(body)


def _tel(**extra):
    base = {
        "session_uid": 42,
        "session_time": 100.0,
        "weather_session_time": 100.0,
        "player_car_index": 0,
        "lap": {"current_lap_num": 20},
        "session": {"session_type": 15, "total_laps": 71, "weather": 0, "track_temperature": 32, "air_temperature": 24},
        "cars_progress": [{
            "index": 0,
            "position": 4,
            "position_source": "observed_udp",
            "delta_source": "observed_udp",
            "delta_to_car_in_front_ms": 1200,
            "delta_to_leader_ms": 3000,
            "current_lap_num": 20,
            "result_status": 2,
            "last_lap_time_ms": 80000,
        }],
        "cars_progress_session_time": 100.0,
    }
    base.update(extra)
    return base


def _brief(**extra):
    from datetime import datetime, timezone
    base = {
        "updated_utc": datetime.now(timezone.utc).isoformat(),
        "session_uid": "42",
        "lap": 19,
        "live_lap": 20,
        "action": "STAY_OUT",
        "strategy": {
            "available": True,
            "total_laps": 71,
            "call": "STAY_OUT",
            "pit_window": {"first_lap": 30, "last_lap": 34},
            "recommended_tyre": None,
        },
    }
    base.update(extra)
    return base


class PacketTests(unittest.TestCase):
    def test_forecast_sample_layout(self):
        packet = _session_packet([(15, 15, 3, 28, 1, 22, 2, 40)], weather=1, track=32, air=24)
        parsed = parse_f1_packet(packet)
        sample = parsed["session"]["weather_forecast"][0]
        self.assertEqual(sample["time_offset_min"], 15)
        self.assertEqual(sample["weather"], 3)
        self.assertEqual(sample["rain_percentage"], 40)
        self.assertEqual(sample["track_temperature"], 28)
        self.assertEqual(parsed["session_data"]["weather"], 1)
        self.assertNotIn("weather_forecast", parsed["session_data"])

    def test_zero_samples_and_a_short_packet(self):
        parsed = parse_f1_packet(_session_packet([]))
        self.assertEqual(parsed["session"]["weather_forecast"], [])
        short = parse_f1_packet(_header(1) + b"\x00" * 20)
        self.assertTrue(short is None or "weather_forecast" not in (short.get("session") or {}))


class SnapshotTests(unittest.TestCase):
    def test_names_and_session_filter(self):
        tel = _tel(session={
            "session_type": 15,
            "weather": 0,
            "track_temperature": 32,
            "air_temperature": 24,
            "forecast_accuracy": 1,
            "weather_forecast": [
                {"session_type": 15, "time_offset_min": 15, "weather": 3, "rain_percentage": 40, "track_temperature": 28, "air_temperature": 22, "track_temperature_change": 1, "air_temperature_change": 2},
                {"session_type": 1, "time_offset_min": 5, "weather": 5, "rain_percentage": 90, "track_temperature": 20, "air_temperature": 18, "track_temperature_change": 2, "air_temperature_change": 2},
            ],
        })
        snap = snapshot_from_telemetry(tel)
        self.assertEqual(snap["current_weather"], "Clear")
        self.assertEqual(snap["freshness_status"], "fresh")
        self.assertEqual(len(snap["forecast_samples"]), 1)
        self.assertEqual(snap["forecast_samples"][0]["minutes_ahead"], 15)
        self.assertEqual(snap["forecast_accuracy"], "game_marks_approximate")

    def test_stale_clock(self):
        snap = snapshot_from_telemetry(_tel(session_time=200.0, weather_session_time=100.0))
        self.assertEqual(snap["freshness_status"], "stale")


class ShadowTests(unittest.TestCase):
    def _snap(self, samples, **extra):
        tel = _tel(session={
            "session_type": 15,
            "weather": extra.get("weather", 0),
            "track_temperature": 32,
            "air_temperature": 24,
            "forecast_accuracy": 1,
            "weather_forecast": samples,
        })
        return snapshot_from_telemetry(tel)

    def test_rain_before_stop_does_not_box(self):
        snap = self._snap([
            {"session_type": 15, "time_offset_min": 5, "weather": 3, "rain_percentage": 40, "track_temperature": 28, "air_temperature": 22, "track_temperature_change": 2, "air_temperature_change": 2},
        ])
        result = evaluate(snap, live_lap=20, pit_lap=30, lap_time_s=80.0, phase5_action="STAY_OUT")
        self.assertEqual(result["recommended_scenario_shadow"], "extend_stint_for_weather")
        self.assertEqual(result["dry_to_wet_crossover_status"], "uncertain")
        self.assertEqual(result["phase5_action"], "STAY_OUT")
        self.assertNotIn("BOX", result["recommended_scenario_shadow"])

    def test_rain_after_stop(self):
        snap = self._snap([
            {"session_type": 15, "time_offset_min": 40, "weather": 4, "rain_percentage": 70, "track_temperature": 26, "air_temperature": 20, "track_temperature_change": 1, "air_temperature_change": 1},
        ])
        result = evaluate(snap, live_lap=20, pit_lap=24, lap_time_s=80.0, phase5_action="BOX")
        self.assertEqual(result["pit_window_weather_risk"], "wet_sample_after_planned_stop")
        self.assertEqual(result["recommended_scenario_shadow"], "continue_dry_strategy")

    def test_percentage_without_wet_condition_abstains(self):
        snap = self._snap([
            {"session_type": 15, "time_offset_min": 15, "weather": 2, "rain_percentage": 40, "track_temperature": 30, "air_temperature": 22, "track_temperature_change": 2, "air_temperature_change": 2},
        ])
        result = evaluate(snap, live_lap=20, pit_lap=30, lap_time_s=80.0, phase5_action="STAY_OUT")
        self.assertEqual(result["recommended_scenario_shadow"], "monitor_weather")
        self.assertEqual(result["dry_to_wet_crossover_status"], "uncertain")

    def test_clear_race(self):
        snap = self._snap([
            {"session_type": 15, "time_offset_min": 30, "weather": 0, "rain_percentage": 0, "track_temperature": 32, "air_temperature": 24, "track_temperature_change": 2, "air_temperature_change": 2},
        ])
        result = evaluate(snap, live_lap=20, pit_lap=30, lap_time_s=80.0, phase5_action="STAY_OUT")
        self.assertEqual(result["recommended_scenario_shadow"], "continue_dry_strategy")


class VoiceTests(unittest.TestCase):
    def test_phrases(self):
        self.assertEqual(classify("What's the forecast?"), "WEATHER_FORECAST")
        self.assertEqual(classify("When is the rain coming?"), "RAIN_ETA")
        self.assertEqual(classify("What's the chance of rain?"), "RAIN_PROBABILITY")
        self.assertEqual(classify("What's the track temperature?"), "TRACK_TEMPERATURE")
        self.assertEqual(classify("Will it rain before our pit stop?"), "RAIN_BEFORE_PIT")
        self.assertEqual(classify("Should we wait for the rain?"), "WEATHER_STRATEGY")
        self.assertEqual(classify("Is the pit stop confirmed?"), "MFD_STATUS")

    def test_forecast_sentence_and_missing(self):
        tel = _tel(session={
            "session_type": 15,
            "weather": 0,
            "track_temperature": 32,
            "air_temperature": 24,
            "forecast_accuracy": 1,
            "weather_forecast": [{
                "session_type": 15,
                "time_offset_min": 15,
                "weather": 3,
                "rain_percentage": 40,
                "track_temperature": 28,
                "air_temperature": 22,
                "track_temperature_change": 1,
                "air_temperature_change": 2,
            }],
        })
        ctx = build_context(tel, _brief(), None)
        text = answer_text("What's the forecast?", ctx).text
        self.assertIn("Light rain", text)
        self.assertIn("around 15 minutes", text)
        self.assertIn("40 percent rain", text)
        self.assertNotIn("probability", text.lower())
        empty = build_context(_tel(), _brief(), None)
        self.assertIn("unavailable", answer_text("What's the forecast?", empty).text.lower())

    def test_mfd_is_not_invented(self):
        text = answer_text("Is the pit stop confirmed?", build_context(_tel(), _brief(), None)).text
        self.assertIn("can't verify", text)

    def test_box_names_only_the_operational_tyre(self):
        brief = _brief(action="BOX", strategy={
            "available": True,
            "total_laps": 71,
            "call": "BOX",
            "call_reason": "window_closing",
            "recommended_tyre": "mediums",
            "pit_window": {"first_lap": 20, "last_lap": 20},
        })
        text = answer_text("Should I box?", build_context(_tel(), brief, None)).text
        self.assertTrue(text.startswith("Box at the end of lap 20."))
        self.assertIn("Mediums", text)
        self.assertIn("MFD", text)
        unknown = _brief(action="BOX", strategy={"available": True, "total_laps": 71, "call": "BOX", "call_reason": "mandatory", "mandatory_stop": True})
        plain = answer_text("Should I box?", build_context(_tel(), unknown, None)).text
        self.assertIn("Check tyre selection", plain)
        self.assertNotIn("Mediums", plain)


class PitWordingTests(unittest.TestCase):
    def test_compounds_and_unknown(self):
        self.assertIn("Softs", box_reminder({"recommended_tyre": "softs"}))
        self.assertIn("Hards", box_reminder({"recommended_tyre": "hards"}))
        self.assertIn("Intermediates", box_reminder({"recommended_tyre": "inters"}))
        self.assertIn("Full wets", box_reminder({"recommended_tyre": "wets"}))
        self.assertIn("Check tyre selection", box_reminder({}))
        self.assertNotIn("medium", box_reminder({"recommended_compound": "C3"}).lower())

    def test_append_keeps_box_first_and_does_not_repeat(self):
        radio = {"action": "BOX", "radio_code": "box", "radio_line": "Box, box. This is the stop.", "strategy": {"recommended_tyre": "mediums"}}
        spoken = append_box_reminder("Box, box. This is the stop.", radio)
        self.assertTrue(spoken.startswith("Box, box."))
        self.assertIn("Mediums", spoken)
        self.assertEqual(spoken, append_box_reminder(spoken, radio))
        self.assertEqual(append_box_reminder("Stay out.", {"action": "STAY_OUT", "radio_line": "Stay out."}), "Stay out.")


class SessionTests(unittest.TestCase):
    def test_new_session_drops_the_previous_forecast(self):
        state = TelemetryState()
        packet = _session_packet([(15, 15, 3, 28, 0, 22, 2, 40)])
        parsed = parse_f1_packet(packet)
        state.update({"session_uid": 42, "session_time": 10.0, **parsed})
        self.assertEqual(state.get_latest()["session"]["weather_forecast"][0]["rain_percentage"], 40)
        state.update({"session_uid": 99, "session_time": 1.0, "lap": {"current_lap_num": 1}})
        latest = state.get_latest()
        self.assertNotIn("weather_forecast", latest["session"])
        self.assertIsNone(latest["session_data"].get("weather"))
        self.assertIsNone(latest.get("weather_session_time"))


if __name__ == "__main__":
    unittest.main()
