# Opponent pipeline architecture — Phase 8.0

## What already existed (do not rebuild)

UDP listener → `parse_f1_packet` → `TelemetryState` (dashboard / live engineer) and `TelemetryPgSink` (Postgres).

`TelemetryPgSink` owns an `OpponentTracker` (`telemetry/opponent_telemetry.py`). On each parsed packet it may emit **change-only** upserts into:

| Table | Key | Source packets |
|---|---|---|
| `opponent_participant` | session, vehicle | 4 Participants |
| `opponent_lap` | session, vehicle, lap | 2 Lap Data (line crossing) **merged with** 11 Session History |
| `opponent_stint` | session, vehicle, source, stint_idx | 11 History (`history`) and 8 Classification (`classification`) |
| `opponent_result` | session, vehicle | 8 Final classification |

Schema: `database/11_opponent_telemetry.sql`. Player car is skipped in Python **and** by trigger `opponent_skip_player` using `session.primary_vehicle_idx`.

Flashbacks: tracker `reset_session` + rewind SQL/pending; history is resent by the game and upserted again.

`F1_PG_OPPONENTS` (default true) can disable opponent writes. Player tables are flushed in a separate transaction so opponent errors do not drop player telemetry.

## Live memory (not the opponent_* tables)

| Key | Packet | Notes |
|---|---|---|
| `cars_progress` | 2 | all 24 cars: position, gaps, pit, lap, distances |
| `cars_compounds` | 7 | compounds, tyre age; 8.0 also fuel (restricted-aware) |
| `cars_telemetry` | 6 | **8.0** compact speed/throttle/brake/steer/gear/DRS |
| `cars_telemetry_2` | 16 | **8.0** overtake / aero / wrong-way |
| `cars_damage` | 10 | **8.0** raw tyre wear; quality layer may drop it |
| `session_history_by_car` | 11 | **8.0** cycling cache; raw `session_history` still not in live state |
| `lap_positions` | 15 | **8.0** merged segments |
| `participants` | 4 | includes `your_telemetry` |
| `session` | 1 | pit window, game rejoin, **8.0** forecast + SC period counts |
| `events_recent` | 3 | last 32 events so SCAR is not overwritten by BUTN |

`LiveOrchestrator.update_field` already copies `cars_progress` / `cars_compounds` into `field_cars`, `field_laps`, `field_tyres` for SC rejoin speech. It does **not** import `opponent_field` (8.0 snapshot is opt-in).

`track_position.estimate_rejoin` uses live gaps and a 0.45 others-pit share. It explicitly does **not** use `m_pitStopRejoinPosition`.

Offline analyses that **explicitly** call `load_opponent_laps`: `sc_pit_loss.py`, `overtake_model.py`. Player ML (`feature_builder`, `lap_builder`, `strategy_model`, `ml_models`, `decision_engine`, PDM lifecycle) does not read `opponent_*`.

View `all_car_lap` unions player `lap` and `opponent_lap`. Default training does not use it.

## Missing before 8.0 / still missing

| Gap | 8.0 action |
|---|---|
| Packet 15 | decoder + live merge; DB table prepared, **not applied** |
| Historical gaps | SQL prepared, tracker **not** wired until migration |
| Weather forecast / SC period counts | live session only |
| All-car telemetry / damage / telemetry 2 | live only, not persisted (rate) |
| Restricted 0 mistaken for a measurement | `opponent_field.snapshot_from_telemetry` evidence labels |
| Packet 9/14 | still unimplemented (not required) |
| Opponent tyre-set packets | still dropped (player only) |
| High-frequency opponent DB | still not written (by design) |

## Bugs fixed in 8.0

1. Packet 15 unsupported.
2. Session forecast and SC/VSC/red-flag counters ignored.
3. Reconstructed positions/gaps had no source flag.
4. RDFL / TMPT events fell through to `raw_hex` (type string was still stored).
5. Session History never stayed in live state, so a live stint board had to hit Postgres. A flashback now clears that cache and the Packet 15 merge.
6. Opponent wear/inputs were decoded only for the player, so a live snapshot could not even **see** restricted zeros.

## Remaining risks

- Packet 15 may not be emitted by this F1 26 build; fixtures are not evidence.
- Online restricted humans: corpus has none. Wear/fuel 0 must stay “restricted/unknown”.
- `cars_progress` distance-rank gaps assume 83.3 m/s; labelled reconstructed.
- Game rejoin column looks authoritative in Grafana; it is not.
- Austria opponent race is short (35/36 player laps) — missing line samples on some laps.
- No FLBK rows in `session_event`; flashback handling is tested synthetically.
- Enabling `12_opponent_foundation.sql` without sink optional-column guards would break inserts. Do not apply until the sink is wired the same way as migration 10.
