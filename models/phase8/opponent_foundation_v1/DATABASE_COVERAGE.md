# Historical database coverage — Phase 8.0

Read-only audit against local Postgres (`F1_PG_*` / port 5433). No writes, no migrations applied.

Review re-check (transaction read-only): 20 races, 5 opponent sessions, 5239 `opponent_lap` rows, 0 duplicate `(session, car, lap)` keys, 0 player rows in `opponent_lap`, history/classification stint counts match per car, 105 participants and 105 results. `opponent_lap_position` does not exist. `delta_to_leader_ms_end` does not exist. Gaps and Packet 15 still cannot be reconstructed.

Query date: 2026-11-10. Session UIDs are signed BIGINT (F1 uint64 remapped). Participant names are not listed.

## Sessions

| Kind | Count |
|---|---|
| All `session` rows | 21 |
| Race (`session_type` 15) | 20 |
| Other / null type | 1 |
| Races with player `lap` rows | 20 |
| Races with `opponent_lap` rows | **5** |
| Races with `opponent_participant` / `stint` / `result` | 5 |
| Packet 15 / `opponent_lap_position` table | **does not exist** |

Opponent recording started with the opponent telemetry pipeline. The 15 earlier races have a complete **player** dataset and **no** other-car laps. They cannot be used for causal undercut/overcut evaluation.

## Five races with opponent telemetry

All five are AI grids: 21 other cars, `ai_controlled = true`, `your_telemetry = 1` (public). No restricted human opponents in this corpus.

| Track | Configured laps | Opponent cars | Opponent lap rows | History lap times | Line times | Compound at end | Pit laps (`pitted=1`) | Positions | Player laps |
|---|---|---|---|---|---|---|---|---|---|
| Madrid (42) | 57 | 21 | 1122 | 1122 | 1122 | 1122 | 92 | 1122 | 57 |
| Baku (20) | 51 | 21 | 995 | 995 | 995 | 995 | 76 | 995 | 51 |
| Singapore (12) | 62 | 21 | 1274 | 1274 | 1273 | 1273 | 86 | 1273 | 62 |
| Texas (15) | 56 | 21 | 1092 | 1092 | 1092 | 1092 | 97 | 1092 | 56 |
| Austria (17) | 36 | 21 | 756 | 756 | 735 | 735 | 84 | 735 | 35 |

Totals: **5239** `opponent_lap` rows. Sources of lap time:

| Source mix | Rows |
|---|---|
| Session History **and** Lap Data line time | 5217 |
| History only (no line crossing sample) | 22 |
| Line only | 0 |
| Neither | 0 |

Completed-lap times for opponents are available. Sector 1 is filled whenever history is (same 5239/history counts as above on the five races).

### Tyres

`compound_actual_end` in opponent laps: 16 (C5) 428, 17 (C4) 1985, 18 (C3) 2804. No inter/wet in this corpus.

`opponent_stint`: 323 history + 323 classification rows, both covering the same 5 sessions. Stint end laps and compounds exist from **during the race** (history) and as **final outcome** (classification). Do not treat classification stints as something the engineer knew at the moment of a stop.

Tyre age at lap start/end is stored on `opponent_lap` when the lap start was observed. Austria has more missing line/compound/pitted flags than the others (short/incomplete race: player 35/36).

### Pits

Pit laps can be reconstructed from `pitted`, `num_pit_stops_end`, and stint `end_lap` changes. 435 opponent pit-laps (`pitted=1`) across the five races. Stationary pit time of other cars is **not** stored (player-only pit timers on `race_state`).

### Gaps

`opponent_lap.position_end` is stored. **Delta to leader / car in front is not stored historically.** Live `cars_progress` has those fields every frame but they were never written. Retrospective undercut/overcut can use lap times and positions, not measured gaps at the stop.

Prepared (not applied): `database/12_opponent_foundation.sql` adds gap/distance columns on `opponent_lap`.

### Game pit rejoin position

`session_condition.pit_rejoin_position` is non-null in the **same 5** opponent races (thousands of 2 Hz samples per race, values 3–22). It is the **player** game estimate, not a measured rejoin, and not an opponent field.

The 15 older races have no pit-rejoin column samples.

### Safety car / VSC / red flag

`session_event` (all 20 races, including those without opponent laps):

| event_type | rows | sessions |
|---|---|---|
| OVTK | 20056 | 20 |
| COLL | 724 | 20 |
| RTMT | 129 | 16 |
| PENA | 119 | 19 |
| TMPT | 40 | 18 |
| SCAR | 40 | 10 |
| RDFL | 2 | 2 |
| FLBK | 0 | 0 |

SCAR with `safety_car_type=1` (full SC) appears on 9 of those 10 sessions; type=2 (VSC) appears once (Silverstone, **no** opponent laps). Overlap of SCAR with opponent laps: Madrid, Baku, Austria.

`session_condition.safety_car_status`: 0 green (20 sessions), 1 full SC (9 sessions), 2 VSC (2 sessions), 3 formation (1 session).

SC/VSC **periods** (`m_numSafetyCarPeriods`) were not decoded before 8.0 and are not in the database.

### Session History / Lap Positions / Packet 16

Session History **is** persisted, as merged lap/stint rows, for the five races. The cycling packets themselves are not stored.

Lap Positions (packet 15): not decoded before 8.0, no table, no samples.

Car Telemetry 2: not persisted.

## What exists vs what can be reconstructed

| Need | At the time (causal) | Reconstructable after the race | Final outcome only | Unavailable |
|---|---|---|---|---|
| Opponent lap times | yes (history + line) on 5 races | yes | classification best lap | 15 older races |
| Opponent compounds / age | yes on 5 races | stint tables | classification stints | older races; wear % |
| Opponent pit laps | yes (`pitted`, pit-stop count) | from stint end laps | result `num_pit_stops` | pit-lane time of others |
| Opponent position | yes, at line | Packet 15 not stored | classification position | intra-lap order history |
| Gaps (s) | live only, not stored | **not** from DB | no | historical gaps |
| Game rejoin (player) | yes, 5 races | session_condition | — | not ground truth |
| SC/VSC | session_condition + SCAR | periods from status timeline | — | VSC rare; period counts not stored |
| Opponent driving inputs / wear | never stored | no | no | restricted in MP anyway |
| Packet 15 chart | no | no | no | until live emission is confirmed **and** migration applied |

**Retrospective undercut/overcut on the five races:** lap times, compounds, ages, pit flags, and positions at line **are** enough for an *ex post* “who gained after a stop” study. They are **not** enough to replay the gaps the engineer would have seen at the decision frame, because those gaps were not written down.
