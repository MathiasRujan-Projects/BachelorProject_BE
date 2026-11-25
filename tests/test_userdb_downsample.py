from __future__ import annotations

import unittest

from telemetry.userdb.config import sample_every_n


class UserdbDownsampleTests(unittest.TestCase):
    def test_sample_every_n_defaults(self) -> None:
        self.assertEqual(sample_every_n(20), 3)
        self.assertEqual(sample_every_n(5), 12)
        self.assertEqual(sample_every_n(0), 1)

    def test_downsample_keep_ratio(self) -> None:
        every_n = sample_every_n(20)
        frames = list(range(180))
        kept = [f for f in frames if (f % every_n) == 0]
        self.assertEqual(len(kept), len([f for f in frames if f % 3 == 0]))
        self.assertLess(abs(len(kept) / len(frames) - 20 / 60), 0.02)


if __name__ == "__main__":
    unittest.main()