# Limitations

- One human driver in the real corpus. Historical priors cannot be split into driver vs F1 26 car.
- Phase 7.2/7.3 already showed that extra residual/DNA corrections and extra explicit parameters do not beat Phase 5 v2 on MAE.
- Synthetic scenarios share one Catalunya calibration. They are not four humans and not new circuits.
- Aggressive/smooth wear differences are **encoded** by `wear_scale`, not inferred from throttle.
- Seed + pit-script variants are same-track sensitivity tests.
- Closed-loop strategy results exist only inside the simulator. The three A_normal replays share the same initial world and RNGs; the matched Normal prior was slower because it executed a second pit (laps 28 and 44 vs 28), not because of unequal cost accounting.
- Live activation remains blocked until independent confirmation exists.
- Exploratory: the development corpus has been used for Phase 5, DNA, 7.2 and 7.3.
