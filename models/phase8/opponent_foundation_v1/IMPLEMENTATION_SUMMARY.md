# Implementation summary — Phase 8.0

Audit first, then small decoder/state improvements. **No new strategy model. Live BOX/STAY_OUT unchanged. No commit/push. No migration executed.**

## Existing capabilities (unchanged)

- 24-car lap data and compounds already decoded; `OpponentTracker` persists laps/stints/results/participants.
- Game pit rejoin already decoded and stored on `session_condition`.
- Session History cycling already merged into `opponent_lap`.
- `track_position.estimate_rejoin` already uses live gaps (not the game field).
- Player ML and PDM lifecycle untouched.

## Missing before this milestone

- Packet 15 Lap Positions
- Weather forecast and SC/VSC/red-flag **counts**
- All-car telemetry / damage / telemetry 2 in live state
- Source flags on reconstructed positions
- Live Session History cache
- Explicit restricted-vs-zero policy

## Review fixes (same milestone)

- A leader’s measured gap of 0 ms is `observed_udp`. It is not treated as missing.
- Distance-rank gaps are `estimated_from_distance`. `strategy_gap_to_leader_ms` is null unless `gap_usable` (fresh `observed_udp`).
- Inactive slots (`result_status` 0/1) are left out of the opponent snapshot even if telemetry arrays contain them.
- A flashback clears the live Session History cache and Packet 15 merge until the game resends them.
- Migration 12’s trigger is created with `EXECUTE` (a bare `CREATE TRIGGER` inside `DO` does not run). The file is still not applied, and Phase 8.1 should not depend on it.

## New code

| Path | Role |
|---|---|
| `telemetry/parser.py` | Packet 15; session extras; all-car compact arrays; progress source flags; RDFL/TMPT |
| `telemetry/state.py` | Merge lap-position segments; `session_history_by_car`; family timestamps |
| `telemetry/opponent_field.py` | Read-only snapshot + evidence labels |
| `database/12_opponent_foundation.sql` | Additive schema **prepared, not applied** |
| `tests/test_opponent_foundation.py` | Decoder, 24 slots, UID isolation, restricted zeros, stale, segments |
| `models/phase8/opponent_foundation_v1/` | This research pack |

## Unsupported assumptions

- That Packet 15 is emitted by our F1 26 build (unobserved).
- That opponent inputs/wear are public online (corpus is AI/public only).
- That game rejoin is a label.
- That 15 older races can be used for opponent strategy (they have no `opponent_*` rows).
- That 0 wear or 0 fuel means empty.

## Dataset limits

20 races, **5** with opponent telemetry (Madrid, Baku, Singapore, Texas, Austria), all AI, dry C3–C5. See `DATABASE_COVERAGE.md`.

## Reproduction

```text
python -m unittest tests.test_opponent_foundation tests.test_opponent_telemetry tests.test_pit_telemetry -q
python models/phase8/opponent_foundation_v1/run_safe_regression.py
```

Read-only coverage (does not write):

```text
python -c "from telemetry.lap_builder import connect; ..."
```

Do not run `database/12_opponent_foundation.sql` without authorization.
