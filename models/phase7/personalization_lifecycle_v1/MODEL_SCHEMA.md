# Model schema (`personalized_driver_model_v1`)

Each model directory contains `model.json` and `prior.joblib`.

JSON fields: `model_id`, `schema_version`, `implementation_version`, `phase5_version`, `kind` (`real`|`synthetic`), `created_utc`, `session_uids`, `data_fingerprint`, `parameters` (slope/wear/fuel with units and identifiability), `quality`, `dna_scores_used=false`, `activation_eligible=false`.

`prior.joblib` is the exact Phase 5 `StrategyPrior` dataclass (sklearn pipelines when sample sizes allow). Incompatible payloads fall back to corpus `fit_prior`.
