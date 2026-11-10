# Sensitivity analysis

Predefined grid, seed 810 unless noted. Every row is in `SENSITIVITY_GRID.json`. None was dropped for looking better or worse. The baseline is pit loss 20.855 s, degradation 37.5 ms/lap, traffic scale 1, C3 offset +276 ms, deadband 0.5 s.

| Change | What happened |
|---|---|
| Pit loss 16, 18.855, 20.855, 24, 28 s | Time delta stays −330 ms. Box calls stay 16, except 24 s which is 16 box and 41 near-tie. No undercut becomes feasible. |
| Degradation 0, 20, 37.5, 80 ms/lap | 0 box / 58 near-tie; then 10, 16, and 40 box calls. This is the term that moves the decision. |
| Traffic scale 0, 1, 2 | 16 or 15–16 box calls. The two-lap gap is not a traffic result. |
| C3 offset 0, +276, +600 ms | 21, 16, and 21 box calls. Only +600 ms produces stay calls (2). |
| Opponent pits shifted −4, 0, +4 laps | 16, 16, 15 box calls. The shadow does not see those pits. |
| Deadband 0.25, 0.5, 1.0 s | 32, 16, 2 box calls. The count is the threshold, not new evidence. |
| Seeds 810, 811, 812 | 16, 18, 16 box calls. No stay calls. |

All 24 runs passed the consistency checks. Undercut feasibility stayed 0.

Reading: over two laps the pit loss cancels, so the borrowed 20.855 s is not identified by this experiment and was not adjusted to create undercuts. The evaluator recommends an earlier stop when one extra lap of wear exceeds the deadband. It almost never recommends waiting, unless the fresh compound is made several tenths slower than the measured C3 gap. That is a property of the two-lap horizon, not a claim about Singapore strategy.
