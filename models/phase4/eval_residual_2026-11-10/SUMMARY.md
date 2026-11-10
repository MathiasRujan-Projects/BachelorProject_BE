# Residual lap-time experiment — 2026-11-10 02:51 UTC

Offline only. Live Decision Engine scoring was not modified.

This 20-race corpus already informed Phase 4 naive-vs-Ridge selection.
**These numbers are exploratory, not independent confirmation.**

## Locked promotion criteria

- Candidate: residual `ridge`
- Reconstructed pooled MAE strictly better than zero residual
- At least 12 / 20 folds beat zero residual
- No severe unexplained circuit degradation (MAE ≥ 1.5× zero residual **and** excess ≥ 200.0 ms)
- No future-information leakage
- No live scoring change
- A pass does **not** deploy live

## Dataset

- Sessions: 20
- Residual-evaluated samples: 938
- Phase 4 `next_lap_time_ms` rows: 938
- Paired with Phase 4 lap-time filter: True
- LORO folds: 20

## Pooled LORO

Zero residual reconstructed MAE **is** naive previous on these rows.

| model | n | residual MAE | residual RMSE | residual bias | reconstructed MAE | folds beating zero residual |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `zero_residual` | 938 | 789.1 | 1314.3 | -49.8 | 789.1 | 0 |
| `previous_change` | 938 | 1664.0 | 4117.9 | -350.6 | 1664.0 | 0 |
| `mean_reversion` | 938 | 1188.2 | 3023.6 | 440.9 | 1188.2 | 4 |
| `ridge` | 938 | 834.6 | 1349.1 | 10.7 | 834.6 | 9 |
| `random_forest` | 938 | 662.0 | 1103.0 | 1.4 | 662.0 | 15 |
| `hist_gradient_boosting` | 938 | 677.1 | 1075.4 | 2.0 | 677.1 | 16 |
| `absolute_ridge` | 938 | 851.4 | 1364.5 | 9.0 | 851.4 | 6 |
| `absolute_random_forest` | 938 | 1419.1 | 2046.8 | -61.5 | 1419.1 | 4 |
| `absolute_hist_gradient_boosting` | 938 | 1387.4 | 2019.9 | -147.1 | 1387.4 | 6 |

Published full-corpus Phase 4 LORO (n=938): naive previous MAE 789.1 ms; absolute Ridge MAE 851.4 ms.

Paired comparison with those published aggregates is valid: **True**.

This-run zero residual reconstructed MAE: **789.1 ms**.  
This-run residual Ridge reconstructed MAE: **834.6 ms**.  
This-run paired absolute Ridge MAE: **851.4 ms**.

## Per race (reconstructed MAE, ms)

| track | n | zero residual | residual ridge | absolute ridge | ridge beats zero |
| --- | ---: | ---: | ---: | ---: | --- |
| Zandvoort | 62 | 796.3 | 833.3 | 851.7 | False |
| Melbourne | 53 | 1047.2 | 969.5 | 987.1 | True |
| Shanghai | 41 | 1060.5 | 1138.4 | 1146.7 | False |
| Monaco | 70 | 1046.2 | 992.4 | 1029.4 | True |
| Singapore | 48 | 424.8 | 493.9 | 500.7 | False |
| Catalunya | 56 | 910.9 | 886.8 | 913.2 | True |
| Jeddah | 36 | 966.2 | 930.7 | 924.3 | True |
| Madrid | 42 | 671.4 | 667.1 | 668.0 | True |
| Austria | 21 | 395.6 | 602.1 | 608.7 | False |
| Hungaroring | 53 | 727.3 | 835.8 | 851.5 | False |
| Spa | 38 | 1030.8 | 975.5 | 1032.6 | True |
| Baku (Azerbaijan) | 36 | 596.6 | 883.0 | 899.7 | False |
| Suzuka | 43 | 868.3 | 971.5 | 988.9 | False |
| Austria | 55 | 1219.3 | 1532.4 | 1580.9 | False |
| Silverstone | 46 | 519.9 | 672.8 | 681.8 | False |
| Montreal | 59 | 621.1 | 561.1 | 574.3 | True |
| Monza | 39 | 551.3 | 547.8 | 560.5 | True |
| Sakhir (Bahrain) | 47 | 529.2 | 568.6 | 577.3 | False |
| Texas | 46 | 355.0 | 429.2 | 424.3 | False |
| Miami | 47 | 1043.2 | 958.9 | 959.7 | True |

## Promotion verdict

Ridge residual **does not meet** the locked exploratory promotion criteria. Retain naive previous-lap scoring for live PUSH/ATTACK.

- Reconstructed MAE strictly better: False
- Fold-win rule passed: False (9 wins, n_folds=20)
- No severe degradation: False
- Eligible for independent validation: False
- Eligible for live deployment: False

Severe folds:

[
  {
    "test_track": "Austria",
    "test_session_uid": "2700679692537707",
    "zero_residual_mae_ms": 395.6190476190476,
    "candidate_mae_ms": 602.093036663492,
    "ratio": 1.5219010315278445,
    "excess_ms": 206.47398904444435
  }
]

## Recommendation

Retain naive live scoring. Do not start residual live wiring.
