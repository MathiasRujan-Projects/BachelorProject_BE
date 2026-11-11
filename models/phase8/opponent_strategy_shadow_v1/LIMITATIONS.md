# Limitations

- Mexico pit loss is the pooled fallback, about 20.855 s, with no measured Hermanos Rodríguez stops.
- A later pit entry does not resimulate the laps before the stop. Gaps stay at decision time.
- Rival fresh pace is the rival's last lap. A single slow lap can move the end gap.
- Traffic delay is a one-lap bound, not a probability of passing.
- The 0.45 field-stop share in `track_position.estimate_rejoin` is from 18 safety-car stops. This shadow model does not use that share.
- Synthetic lap-boundary order is not pit-exit ground truth.
- The five-lap Mexico race cannot validate an undercut. The correct shadow call there is `not_eligible`.
- No new SQL table. Shadow rows are JSONL only. Migration 12 is not involved.
