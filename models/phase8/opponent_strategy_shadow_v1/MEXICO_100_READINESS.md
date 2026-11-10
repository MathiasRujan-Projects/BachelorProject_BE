# Mexico 100% shadow readiness

Status: **READY WITH LIMITATIONS** for shadow recording on a full-distance race.

Phase 5 remains the only operational decision. Radio is unchanged. The shadow file is written beside the live diagnostics and does not block the snapshot insert.

What will be recorded if the current telemetry server is the only process on port 8000:

- Rejoin position, nearby cars, traffic class, and the 16 / 20.855 / 26 s position range.
- Opponent-strategy scenarios, or `not_eligible` / `insufficient_evidence` when the inputs are not there.
- The pit-loss source. For Mexico that source is still the pooled fallback until a real stop is measured.

Do not read a shadow undercut label as a radio call or as a confirmed pass.
