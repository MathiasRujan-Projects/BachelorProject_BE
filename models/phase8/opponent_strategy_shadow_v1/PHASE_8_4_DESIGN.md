# Phase 8.4 design

Shadow only. `evaluate_strategy` compares pit entry at the end of L+1, L+2, and L+3. When eight or more laps remain, the shared horizon is 8 laps, so the L+3 stop still has five laps after the pit inside the window. A shorter remainder uses that remainder and is labeled `partial` when all three stops no longer fit with two post-pit laps.

Opponent behaviour is three named scenarios: stays out, pits next lap, pits in two laps. None of them is an observed plan. The primary rival pace after a stop is that car's last lap, labeled `last_lap_persists`. A second pass resets tyre age with the forecast degradation slope and is labeled as not an opponent fit. If that pass changes an undercut or overcut call, the result is `insufficient_evidence`. The 16 / 20.855 / 26 s pit-loss band does the same when it changes the call.

A positional undercut requires all of: the target is the car ahead, the player's stop is faster than the player's own no-stop window, the player is ahead of the rival on that scenario's clock, and the player stops before the rival in that scenario. A faster stop that leaves the rival ahead is `pit_timing_advantage` or `hold_strategy`, not an undercut.

A five-lap race returns `not_eligible`. A missing fresh pace returns `insufficient_evidence`.
