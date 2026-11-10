# Opponent data-quality policy — Phase 8.0

No numeric confidence scores. Every opponent field in `snapshot_from_telemetry` carries an **evidence** object:

```text
{ "category": <one of below>, "reason": <plain sentence>, "source": <packet name>, "session_time": <optional> }
```

## Categories

| Category | Meaning |
|---|---|
| `observed` | Value came from the named packet and is in range. |
| `reconstructed` | UDP left position/delta at 0 for every active car; ranked by `total_distance_m` at 83.3 m/s. `gap_source` = `estimated_from_distance`. |
| `restricted` | `your_telemetry = 0`. Spec zeros fuel/ERS/wear/damage. A 0 is **not** a measurement. |
| `missing` | Packet or row not present in this snapshot. |
| `invalid` | Sent but illegal (actual compound 0 on an active car; compound outside {7,8,16–22}). |
| `stale` | Source family older than 5 s vs current `session_time`. |
| `unavailable` | Slot empty, inactive, or participant setting unknown so a 0 cannot be trusted. |

Unknown is never stored as zero. `tyre_wear` and `fuel_in_tank` are set to JSON `null` unless evidence is `observed`. Tyre **age** 0 is allowed (`observed`) because a fresh set is age 0.

## Per-prediction bundle (for later 8.1 features)

A future undercut/rejoin output must attach:

- evidence map for every input used
- missing fields
- `cars_*_session_time` vs snapshot time
- packet coverage (`coverage` block)
- whether the car is active, in pit, under SC/VSC
- whether a fallback ran (`gap_source=estimated_from_distance`, or “no session history yet”)

`gap_source` is one of `observed_udp`, `estimated_from_distance`, `unavailable`. Older labels `udp` and `distance_rank` still map to the first two. `gap_usable` is true only for a fresh observed UDP gap. `strategy_gap_to_leader_ms` is null otherwise, including when the raw `delta_to_leader_ms` still holds the 83.3 m/s estimate for inspection. Do not feed that estimate into an undercut.

Do not average these into a 0–1 score until a calibration set of **outcomes** exists (actual rejoin position, actual undercut yes/no). The five-race corpus can start that calibration; it cannot finish it for wet, VSC, or online restricted play.

## Game fields that look like labels

| Field | Treat as |
|---|---|
| `m_pitStopRejoinPosition` | External reference, player only |
| Classification stints | Outcome |
| Session History stints | During-race, still game-reported |
| Distance-rank gaps | Reconstructed, not measured |

## Isolation

`player_ml_must_not_import()` lists Phase 4/5/7 modules that must not import `opponent_field`. Live BOX/STAY_OUT stays on `load_strategy_excluding` / Decision Engine.
