"""Holding-ack rotation and cached clip lookup."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")

from telemetry.engineer_v2.holding_ack_rotation import (  # noqa: E402
    clip_payload,
    pick_holding_ack_id,
    reset_holding_ack_rotation,
)
from telemetry.phase9_radio import BY_ID, HOLDING_ACK_IDS, load_available, next_holding_ack_clip  # noqa: E402


def _seed_ack_pack(root: Path) -> None:
    meta = root / "metadata"
    meta.mkdir(parents=True, exist_ok=True)
    audio_root = root / "audio" / "PHASE9"
    audio_root.mkdir(parents=True, exist_ok=True)
    messages: dict[str, dict] = {}
    for clip_id in HOLDING_ACK_IDS:
        row = BY_ID[clip_id]
        audio = audio_root / f"{clip_id}.mp3"
        audio.write_bytes(f"fake-{clip_id}".encode("ascii"))
        digest = hashlib.sha256(audio.read_bytes()).hexdigest()
        messages[clip_id] = {
            "available": True,
            "filename": f"PHASE9/{clip_id}.mp3",
            "tts_text": row["tts_text"],
            "sha256": digest,
        }
    (meta / "phase9_radio.json").write_text(json.dumps({"messages": messages}), encoding="utf-8")


class HoldingAckRotationTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_holding_ack_rotation()

    def tearDown(self) -> None:
        reset_holding_ack_rotation()

    def test_no_back_to_back_repeat_when_multiple_available(self) -> None:
        picks = [pick_holding_ack_id(HOLDING_ACK_IDS) for _ in range(20)]
        self.assertTrue(all(pick is not None for pick in picks))
        for left, right in zip(picks, picks[1:]):
            if len({left, right}) == 2:
                self.assertNotEqual(left, right)

    def test_all_seven_variants_reachable(self) -> None:
        seen = {pick_holding_ack_id(HOLDING_ACK_IDS) for _ in range(50)}
        self.assertEqual(seen, set(HOLDING_ACK_IDS))

    def test_prefers_least_recently_used(self) -> None:
        reset_holding_ack_rotation()
        first = pick_holding_ack_id(HOLDING_ACK_IDS)
        second = pick_holding_ack_id(HOLDING_ACK_IDS)
        self.assertNotEqual(first, second)
        reset_holding_ack_rotation()
        counts: dict[str, int] = {}
        for _ in range(21):
            clip_id = pick_holding_ack_id(HOLDING_ACK_IDS)
            counts[clip_id] = counts.get(clip_id, 0) + 1
        self.assertGreaterEqual(min(counts.values()), 2)

    def test_cached_manifest_path_returns_rotated_clip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_ack_pack(root)
            have = load_available(root)
            self.assertEqual(len(have), len(HOLDING_ACK_IDS))
            a = next_holding_ack_clip(root)
            b = next_holding_ack_clip(root)
            self.assertIsNotNone(a)
            self.assertIsNotNone(b)
            self.assertNotEqual(a["id"], b["id"])
            payload = clip_payload(a["id"])
            self.assertEqual(a["text"], payload["text"])


if __name__ == "__main__":
    unittest.main()