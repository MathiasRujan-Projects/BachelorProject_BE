from __future__ import annotations

from telemetry.userdb.config import sample_every_n


def test_sample_every_n_defaults():
    assert sample_every_n(20) == 3
    assert sample_every_n(5) == 12
    assert sample_every_n(0) == 1


def test_downsample_keep_ratio():
    every_n = sample_every_n(20)
    frames = list(range(180))
    kept = [f for f in frames if (f % every_n) == 0]
    assert len(kept) == len([f for f in frames if f % 3 == 0])
    assert abs(len(kept) / len(frames) - 20 / 60) < 0.02