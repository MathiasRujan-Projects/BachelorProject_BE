# Pre-race checklist

Status: a five-lap Mexico session has been stored. A full-distance race can be recorded on this build. Mexico pit loss is still the pooled fallback, not a measured Hermanos Rodríguez stop.

- [x] Phase 8.1 PR #8 is merged (`80c01df` on `main`).
- [x] Live capture is after the completed-lap decision and does not edit that decision.
- [x] Queue is bounded (32). Overflow is a logged failure.
- [x] Missing table is a logged error, not a silent success.
- [x] Synthetic rows are refused.
- [x] Mexico is track id 19, name `Mexico`, when the UDP session says so. Lap count comes from `m_totalLaps`.
- [x] Apply `database/13_strategy_snapshot.sql`.
- [x] Start one UDP listener from this working tree, then the live engineer.
- [x] Session `8855599828151813276` logged `inserted` for laps 1–4, with `observed_udp` gaps.

Keep a single process on port 8000. An older listener omits `delta_source` and the snapshots then mark every gap unavailable.
