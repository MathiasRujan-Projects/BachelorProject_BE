# Summary

Phase 8.3 estimates where a stop at the end of lap L+1 would rejoin, using fresh measured gaps and an explicit pit loss. Phase 8.4 compares L+1, L+2, and L+3 on one horizon and three rival-pit scenarios. Both are shadow results in `shadow_strategy.jsonl`.

Seed 810, lap 20: lap-boundary P12, shadow pit exit P18 (P18–P20 across 16–26 s), strategy `hold_strategy` when fresh pace equals the last lap. The comparison horizon on a long race is 8 laps.

Mexico `8855599828151813276`: 21 usable observed gaps per lap, strategy `not_eligible`, rejoin P22/P21/P21 on laps 1–3, lap 4 rejected because the entry would be the final lap.

Reproduce with `python models/phase8/opponent_strategy_shadow_v1/run_eval.py`. Numbers are in `eval_summary.json`.
