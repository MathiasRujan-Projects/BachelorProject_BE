# D05 UDP packet → table mapping (compact)

- **Placement:** Project Report §3.5, **Fig 3.5**. Final, set by the Report Writer 2026-11-14.
- **Files:** `src/D05_packet_table_map.puml` → `export/png/D05_packet_table_map.png`, `export/svg/D05_packet_table_map.svg`
- **Type:** compact mapping diagram (packets left, tables right). A table version is below for use in the text if preferred.
- **Status label:** UDP ingestion = "Live data captured (recorded real sessions)" (prescribed). DB sink opt-in.
- **Tables are labelled "from writer code, DDL unverified".**
- **Time:** ≈ 15 min agent time.

## Sources
- Packet ids and contents: EA SPORTS (2025). *Data Output from F1® 25: 2026 Season Pack* (v1.1) [UDP specification]. Copy: `/workspace/reports/_evidence/udp_spec.txt`; repo PDF "Data Output from F1 25 2026 Season Pack (1).pdf". Descriptions are paraphrased in our own words; spec tables are not reproduced.
- Packet → table mapping: BE @287f213 `FULL ARCHITECTURE.md` §2 (audit 10 Nov 2026).
- Table names cross-checked against the writers' `INSERT … ON CONFLICT` targets by the Report Writer (F3; `pg_sink.py`, `opponent_telemetry.py`, `lap_builder.py`, `feature_builder.py` @287f213). I could not read `pg_sink.py` in full myself (connector truncation) → partial independent check only.
- Packet id at header byte 6: `udp_listener.py` @287f213.
- Packets 9/14/15 not parsed: audit §2; packet-15 decoder for Phase 8: `models/phase8/opponent_foundation_v1/OPPONENT_PIPELINE_ARCHITECTURE.md`.

## Table version (own words)
| Packet | Content (paraphrased) | Table(s) |
|---|---|---|
| 0 Motion | car positions | `car_motion` |
| 1 Session | weather, track, laps, SC status | `session_condition`, `session`, `track` |
| 2 Lap data | timing/progress, all cars | `race_state`, `opponent_lap` |
| 3 Event | race-control events | `session_event` |
| 4 Participants | driver list | `session_participant` (player), `opponent_participant` |
| 5 Car setups | setup values | `car_setup` |
| 6 Car telemetry | inputs, tyres (player) | `driver_input`, `tyre_state` |
| 7 Car status | fuel, ERS, compound | `strategy_state` |
| 8 Final classification | results | `opponent_result`, `opponent_stint` |
| 10 Car damage | damage (player) | `car_damage` |
| 11 Session history | lap/stint history | `opponent_lap`, `opponent_stint` |
| 12 Tyre sets | available sets (player) | `tyre_set` |
| 13 Motion extended | – | debug log only |
| 16 Car telemetry 2 | – | merged into live state |
| derived | – | `lap` → `lap_feature` (lap_builder, feature_builder from `race_state`) |

## Flags
- Conflict: audit §3 says `database/docker-compose.yml` mounts SQL files 00–08; `via_answers.md` (Q-G1) says there is **no** Timescale SQL or docker-compose in the tree at 287f213. D05 avoids any DDL claim. D06 stays blocked until a schema dump exists.
- ~~Never-written tables (`recommendations`, `session_summary`, `setup_adjust`, `team`, `driver`) are omitted.~~ Corrected Round 4: `setup_adjust`, `driver` and `team` ARE written by `pg_sink.py` and are now shown. `recommendations` / `session_summary` were not part of Grok's review and stay omitted.

## Round 4 — Grok accuracy review applied (`pg_sink.py` @7e631d3, also re-read in full by Dev Lead: `_src/code/pg_sink_7e631d3.py`)

| Change | Evidence |
|---|---|
| Added `driver · team (catalog upsert, player)` fed by packet 4 | `pg_sink.py` L858–879, L869–877, L1279–1284; SQL `INSERT INTO driver` L429, `INSERT INTO team` L437 |
| Added `setup_adjust (flush, on lap / MFD / setup change; no single packet)` — no packet edge | L1103–1161, L1294–1295, SQL L445–461; parser `car_setup_live` L1165–1167 |
| Packet 1 → `session · track` now labelled "session_data → flush meta" | L808–818, L843–856, flush L1278–1295; SQL `track` L420–423, `session` L468–499 |
| Packet 2 edges labelled "player" (race_state) and "cars_progress" (opponent_lap) | `mysql_sink.py` L184–187; `opponent_telemetry.py` L235–236 |
| Packet 7 → `tyre_state` added (label "tyre status") next to `strategy_state` | `mysql_sink.py` L154–183; `_MYSQL_TO_PG` `tyre_data→tyre_state`, `strategy_data→strategy_state` L57–67 |
| Not-stored box: 16 → merged into TelemetryState (battery, cars_telemetry_2) | `parser.py` L1170–1217, L1700–1701 |
| Header comment: table names now from full `pg_sink.py` read, not RW F3 | L57–67, L834–856 |
| Kept title "from writer code, DDL unverified" | DDL still not in repo |

Confirmed unchanged: packets 0, 3, 5, 6, 10, 12, 13; opponent tables (`opponent_telemetry.py` L50–108, L233–242); 8 → opponent_result, 11 → opponent_lap/opponent_stint (L237–238); derived lap/lap_feature; 9/14/15 not parsed (`parser.py` L1682–1711).


Verified by Dev Lead 2026-11-14

## Round 5 — readability pass (no fact changes)

Long packet names and package titles wrapped on two lines, legend wrapped, fonts 15–16 px, `derived` edge drawn `[norank]` so Hypertables and Relational stack in one column. Graphviz dot. Prints at 13.2 × 24 cm, smallest text ≈ 7.1 pt.

## Round 6 — opponent_stint edges labelled (Grok-confirmed)

`opponent_stint` has two sources, now labelled on the edges: packet 11 → `history` (during the race) and packet 8 → `classification` (at the end). Evidence: `telemetry/opponent_telemetry.py` `_observe_classification` (≈ L391–411) writes one `opponent_result` row per car plus one `opponent_stint` row per stint with `source='classification'`; module docstring L12–13 says the same (Grok, 2026-11-14). The Round 5 open flag on `8 → opponent_stint` is closed; the edge is correct. Re-exported; still 13.2 × 24 cm, ≈ 7.1 pt.

Verified by Dev Lead 2026-11-14
