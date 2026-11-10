# Counterfactual validation

At completed lap L the race is cloned twice. BOX pits at L+1. STAY pits at L+2. Opponent pit tuples and the pre-drawn noise table are the same object contents on both branches. A lap is excluded if either branch does not actually take that one stop. The baseline run excluded none. L+2 is not allowed to fall on the last lap, because the sim refuses a pit there; those laps are not scored.

The shadow is computed from the snapshot before either branch runs.

## What is matched

- Same cars, fuel, compound, age, and elapsed time at the decision.
- Same future noise, indexed by car and lap, so a different pit lap does not shift the random stream.
- One pit loss on each branch, inside the same two-lap scoring window.
- The car ahead is whoever is immediately in front at L. The shadow does not learn that they pit inside the window.

## What is not matched

Traffic depends on who is ahead, so a stop can change later lap times of other cars. The terminal state is "both have pitted once," not "both are on the same tyre." Position after the window is reported separately as `actual_position_gain`.

## Baseline seed 810

| Item | Value |
|---|---|
| Decision laps | 58 |
| box_shadow | 16 |
| stay_out_shadow | 0 |
| near_tie | 42 |
| insufficient_evidence | 0 |
| Coverage (a box or stay call) | 16/58 |
| Box calls whose branch was faster | 16 |
| Box calls whose stay branch was faster | 0 |
| Stay-call false-negative rate | not defined |
| Near-ties where the branches differed by more than 0.5 s | 0 |
| Mean / median box−stay | −330 ms / −313 ms |
| Mean regret on the 16 calls | 0 ms |
| Undercut feasible in the horizon | 0 |
| Mean rejoin-position error | 0.43 |

The 16/16 figure is only the box calls. It is not accuracy on the 58 laps, and it is not an undercut result. Zero false negatives cannot be claimed: the evaluator never emitted `stay_out_shadow` on this seed, and the near-ties are outside the false-negative count.

Rejoin error compares a predicted rank (places lost to cars currently within one pit loss) with the rank after every car has also finished the pit lap. Cars do not rejoin into a field that is still mid-lap. A small error here does not validate a pit-exit model.
