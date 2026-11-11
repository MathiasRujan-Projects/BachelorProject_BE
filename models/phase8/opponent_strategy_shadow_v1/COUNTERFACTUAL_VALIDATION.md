# Counterfactual checks

These are constructed decision-time states in `tests/test_shadow_strategy.py`, not a fit to the simulator's future.

- A car 4 s behind with a 4 s/lap pace advantage passes during a 3 s stop. The frozen-gap test would have left them behind. Pit exit moves from P2 to P3.
- A small gap and a 70 s fresh lap, against a 90 s current lap, is `undercut_opportunity` only because the stop is also faster than staying out and the player ends ahead of the car in front.
- A 20 s gap with a fresh lap only 1 s faster stays `hold_strategy`.
- The leader has no undercut target. The car behind is the target, and the label is not an undercut.
- Traffic delay is stored and is not part of `player_time_ms`.
- On lap 10 of 71 the horizon is 8 laps. Stops at L+1, L+2, and L+3 have 7, 6, and 5 laps after the stop inside that horizon.

Seed 810 is reported in `SYNTHETIC_EVALUATION.md`. Its lap-boundary order is not used to score the rejoin. The strategy call there is `hold_strategy` when no faster fresh lap is invented.

No synthetic success rate is a claim about F1 26.
