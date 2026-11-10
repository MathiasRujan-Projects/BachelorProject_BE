# UDP field matrix — Phase 8.0

Specification: *Data Output from F1 25: 2026 Season Pack — Version 1.1* (2026 UDP format; title still says F1 25). Packet sizes and 24-car arrays match our F1 26 decoder. Documented availability is **not** proof the installed game emits the packet.

Live availability for all-car arrays is confirmed in this project’s offline AI races (participant `your_telemetry = 1`). Online restricted humans were **not** present in the historical corpus.

Legend: **Full** = decoded and used. **Live** = in `TelemetryState`, not in Postgres. **Persisted** = written by `TelemetryPgSink`. **Discarded** = parsed then dropped. **Unobserved** = decoder exists or was added; no real capture of that packet/field.

| Packet | Field | Documented | Decoder | Live | Database | Quality | Strategic use |
|---|---|---|---|---|---|---|---|
| 1 Session | `m_totalLaps` | yes | full | session | `session.total_laps_configured` | observed | race distance |
| 1 Session | `m_trackLength` | yes | full | session | session / track | observed | pit-loss geometry |
| 1 Session | `m_safetyCarStatus` | yes | full | session + session_data | `session_condition.safety_car_status` | 0/1/2/3 observed | SC/VSC flag |
| 1 Session | weather now | yes | full | session_data | `session_condition.weather`, temps | observed | wet strategy |
| 1 Session | `m_weatherForecastSamples[64]` | yes | **added 8.0** live | session.weather_forecast | **not persisted** | empty when count=0 | rain risk |
| 1 Session | `m_numSafetyCarPeriods` / VSC / red flag | yes | **added 8.0** live | session | **not persisted** | 0 is a real count | SC awareness |
| 1 Session | `m_pitStopWindowIdealLap` / Latest | yes (player) | full | session | `session_condition` | 0 = unset → NULL | game strategy, not ours |
| 1 Session | `m_pitStopRejoinPosition` | yes (player) | full | session | `session_condition.pit_rejoin_position` | game estimate; SC races were wrong (P5/P9 vs P1) | **reference only**, never our answer |
| 2 Lap Data | 24 slots: last/current lap, sectors, deltas, distances, position, lap num, pit status, pit stops, driver/result status, penalties | yes | full 24 slots | `cars_progress` | player `race_state`; opponents at line crossing → `opponent_lap` (time, position, pits) | UDP position/delta labelled `observed_udp`. All-zero active field becomes `estimated_from_distance` (83.3 m/s). A real leader gap of 0 stays `observed_udp`. | live order, pits, pace |
| 2 Lap Data | `m_deltaToRaceLeader` / car in front | yes | full | cars_progress | **not on opponent_lap** (prepared in `12_opponent_foundation.sql`) | reconstructed ≠ measured | rejoin / traffic / undercut |
| 2 Lap Data | `m_safetyCarDelta` | yes | **added 8.0** to cars_progress | live | not persisted | raw float | SC bunching |
| 2 Lap Data | penalties, lap invalid, grid | yes | player race_state; **8.0** also on cars_progress | live | player race_state only | | penalties / grid |
| 3 Event | OVTK, SCAR, RDFL, PENA, RTMT, FLBK, TMPT, COLL, FTLP, … | yes | SCAR/OVTK/PENA/RTMT/FLBK/FTLP/COLL full; **8.0** RDFL + TMPT explicit | `events` + `events_recent` | `session_event` | BUTN/SPTP dominate volume | SC, retirements, overs |
| 3 Event | FLBK | yes | decoded | events | **0 rows** in corpus | flashbacks may be unused or not stored | rewind |
| 4 Participants | index, driver/team id, name, AI flag, `m_yourTelemetry` | yes | 24 slots; name + telemetry setting | participants | `opponent_participant` (not player); player `session_participant` | corpus: 105 AI rows, all public | identity, restricted flag |
| 4 Participants | car-index stability | spec: stable in session | sink keys `(session_uid, vehicle_idx)` | | | new session resets tracker | mapping |
| 6 Car Telemetry | speed, throttle, brake, steer, gear, DRS (all cars) | yes, 1448 B | player full; **8.0** compact `cars_telemetry` for 24 cars | live | **player `driver_input` only** | not on restricted list; online still unconfirmed | live pace, not ML |
| 6 Car Telemetry | tyre temps / pressures | yes | player only | live | player `tyre_state` | | player wear proxy |
| 7 Car Status | actual/visual compound, tyre age (all cars) | yes, 1445 B | `cars_compounds` 24 slots | live | `opponent_lap` start/end compound + age | 0 compound = unset, not C0 | stints, undercut |
| 7 Car Status | fuel, ERS, brake bias | yes; **restricted** in MP | player full; **8.0** fuel_in_tank / remaining laps on cars_compounds | live | player `strategy_state` | 0 fuel + restricted ≠ empty tank | opponent fuel weak |
| 8 Final classification | position, laps, pits, race time, penalties, 8 stints | yes, 1134 B | full, all classified cars | `last_final_classification` as of 8.0 | `opponent_result` + `opponent_stint` source=classification | end-of-race **outcome**, not causal during the stop | stint reconstruction |
| 9 Lobby | lobby roster | yes | **not implemented** | | | unused | none |
| 10 Car Damage | tyre wear all cars | yes, 1133 B; **restricted** in MP | player wear; **8.0** `cars_damage` 24 slots | live | player `car_damage` only | never treat 0 as zero wear if restricted/unknown | opponent wear **not** historically stored |
| 11 Session History | per-car laps, sectors, validity, 8 stints; cycles 1 car / packet | yes, 1460 B | full; completed laps only | `session_history_by_car` as of 8.0 (raw key still not live) | merged into `opponent_lap` / `opponent_stint` source=history | late updates upsert; flashback resends history | opponent pace + stints |
| 12 Tyre Sets | 20 sets, cycling cars | yes | **player car only**; other cars dropped | | `tyre_set` player | | player tyre inventory |
| 13 Motion Ex | player slip | yes | player | live | | | setup advisor |
| 14 Time Trial | TT | yes | **not implemented** | | | | none |
| 15 Lap Positions | `m_positionForVehicleIdx[50][24]`, `m_lapStart` segments | yes, 1231 B, 1 Hz | **added 8.0**; merge replaces a segment; 0 = no record | `lap_positions` | **not persisted** (SQL prepared, not applied) | **unobserved in real play** — fixtures only | retrospective position chart |
| 16 Car Telemetry 2 | aero, overtake, 2026 flag, wrong way (all cars) | yes, 269 B | player battery; **8.0** `cars_telemetry_2` | live | not persisted | | overtake mode, not strategy core |

## Decoder issues found (not all changed)

1. Packet 15 was missing. Decoder + live merge added. **No real packet sample** in the repo or database.
2. Packet 6/10/16 were player-only. Compact all-car live arrays added. **Not persisted** (high frequency).
3. Weather forecast and SC/VSC/red-flag period counters were sitting in the session packet unused. Live only.
4. UDP position/delta 0 was rewritten from distance without a source label. Labels are now `observed_udp`, `estimated_from_distance`, or `unavailable`. A leader gap of 0 is observed. `strategy_gap_*` is null unless the gap is a fresh `observed_udp` value.
5. Game `m_pitStopRejoinPosition` is persisted and is **not** ground truth (`track_position.py` already documents SC failures).
6. Packets 9 and 14 remain unimplemented (not needed for race strategy).
7. Restricted telemetry (spec): fuel/ERS/brake bias (status); almost all damage/wear; whole tyre-set packet for other humans. Compounds, lap times, positions, pit status are **not** on that list.

Little-endian, header 29 bytes, `packet_format` 2026, `max_cars` 24: already enforced. Player car index from the header. Session UID remapped to signed BIGINT for Postgres.
