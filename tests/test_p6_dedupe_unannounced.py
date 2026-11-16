import unittest
from datetime import datetime, timezone

from telemetry.engineer_v2.p6_dedupe import v1_recent_overlap


class P6DedupeUnannouncedTests(unittest.TestCase):
    def test_unannounced_stop_matches_v1_stop_line(self) -> None:
        now = datetime.now(timezone.utc).isoformat()
        feed = {
            "messages": [
                {
                    "kind": "lap_radio",
                    "planner": "rules",
                    "text": "New plan after your stop.",
                    "emitted_utc": now,
                    "session_uid": "sess-1",
                }
            ]
        }
        reason = v1_recent_overlap(
            "Unannounced stop on lap 12 with soft tyres.",
            detector_id="unannounced_stop",
            session_uid="sess-1",
            feed=feed,
        )
        self.assertEqual(reason, "v1_stop_announced")


if __name__ == "__main__":
    unittest.main()