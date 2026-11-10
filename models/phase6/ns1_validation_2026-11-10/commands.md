# Reproducible ns1 validation commands

From the Backend directory, on `feature/ml-improvements`:

```
python -m telemetry.ns1_validation prepare
python -m telemetry.ns1_validation status
python -m telemetry.ns1_validation evaluate
```

`evaluate` writes scores only for races after the frozen cutoff.
If none exist it records `validation_ready: false` and does not invent metrics.

Do not run `python -m telemetry.next_stint` write/promote.
Do not run `python -m telemetry.pit_window_study promote`.
