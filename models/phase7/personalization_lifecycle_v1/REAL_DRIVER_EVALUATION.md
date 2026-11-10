# Real-driver evaluation

Exploratory. Not independent confirmation.

- Holdout: {'session_uid': '2700679692537707', 'track': 'Austria'}
- Subset A (earliest five earlier): ['Melbourne', 'Shanghai', 'Suzuka', 'Sakhir (Bahrain)', 'Jeddah']
- Subset B (latest five earlier): ['Monza', 'Madrid', 'Baku (Azerbaijan)', 'Singapore', 'Texas']
- Slope fallback A/B: 119.7 vs 140.2 ms/lap (Δ 20.5)
- Distinguishable subsets: True
- Holdout h=1 MAE Phase 5 (all earlier): 436.3 ms (n=21)
- Holdout h=1 MAE model A: 442.6 ms
- Holdout h=1 MAE model B: 508.7 ms
- Mean live slope-weight share on holdout traces: 0.21

A lower MAE is **not** required. Different calibration windows are expected to move historical priors; live blending still dominates later in a stint.
