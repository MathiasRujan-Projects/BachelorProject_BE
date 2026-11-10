# Phase 8.1 specification — not implemented

Decision-time strategic snapshots, then a shadow undercut against the car immediately ahead.

Live BOX/STAY_OUT, Phase 5 `fit_prior`, radio, and PDM activation stay as they are. The shadow result is a log row. It is not a call.

Do not apply `database/12_opponent_foundation.sql` for this milestone. That file stores line-crossing gaps and an unconfirmed Packet 15 table. It cannot rebuild a decision frame, and Packet 15 has not been seen from this F1 26 install.

## Why a snapshot

The five stored opponent races have lap times, compounds, age, pit flags, and position at the line. They do not have the gap at the moment the engineer would have decided. Final classification is an outcome. Reconstructed 83.3 m/s gaps are not measurements. Phase 8.1 must **write the live snapshot when the lap completes**, and only then evaluate later races. Older races stay unevaluable for decision-time gaps.

## Capture

Trigger: the existing completed-lap boundary (first `race_state` row of lap L+1 with `last_lap_time` > 500). One snapshot per `(session_uid, completed_lap)`. A second pass updates nothing (`ON CONFLICT DO NOTHING`).

Build the row from `snapshot_from_telemetry` of the live `/telemetry` poll at that trigger, plus the player lap row and the Phase 5 forecast **already computed for that lap**. Do not read laps after L. Do not read `opponent_result` or classification stints.

If live telemetry is missing, write the snapshot with `available: false` and the missing-source list. Do not invent gaps.

## Schema `strategy_snapshot_v1` (proposed, not created)

One JSON document per completed lap, plus indexed columns for lookup. Suggested table `strategy_snapshot` (additive, after authorization):

| Column | Meaning |
|---|---|
| `session_uid` | BIGINT, FK to `session` |
| `completed_lap` | SMALLINT, the lap just finished |
| `session_time` | DOUBLE PRECISION, poll time |
| `schema_version` | `strategy_snapshot_v1` |
| `payload` | JSONB, the document below |
| `created_at` | TIMESTAMPTZ default `now()` |

Primary key `(session_uid, completed_lap)`. Index `(session_uid, created_at)`. No hypertable required (one row per lap, ~70 per race).

Retention: keep with the session (`ON DELETE CASCADE`). Do not TTL these; they are the evaluation set.

### Payload — session

`session_uid`, `completed_lap`, `session_time`, `track_id`, `total_laps`, `safety_car_status` (`none` / `safety_car` / `vsc` / `formation` / null), `weather`, `snapshot_version`.

### Payload — player

`position`, `compound_actual`, `tyre_age_laps`, `last_lap_time_ms`, `pit_loss_s` from the existing per-track estimate, `phase5_forecast` copied from the lap’s current Phase 5 output (do not refit), `fuel_in_tank` and tyre wear only when the player row is observed. Each field has the Phase 8.0 evidence category. Null stays null.

### Payload — opponents

Only cars in the Phase 8.0 snapshot (`result_status` ≥ 2, player excluded). For each:

`vehicle_idx`, `driver_id`, `team_id` (not the display name), `position`, `position_source`, `gap_source`, `gap_usable`, `strategy_gap_to_leader_ms` (null unless `observed_udp` and fresh), `delta_to_leader_ms` retained as raw, `last_lap_time_ms`, `compound_actual`, `tyre_age_laps`, `pit_status`, `in_pit`, `source_session_time`, `stale` (progress older than 5 s), `missing` (list of absent fields).

### Payload — reference, not a label

`pit_rejoin_position_game`, `game_rejoin_session_time`, `game_rejoin_source: "m_pitStopRejoinPosition"`. Never the target of the undercut. Unsupported Packet 15 positions are omitted, not zero-filled.

No future outcome keys: no finishing position, no “did they pit next lap”, no classification stint.

## Writer order

1. Land the snapshot table in a new SQL file after review. Do not reuse migration 12.
2. Insert from the completed-lap worker, same process that already calls the Decision Engine, **after** the decision is computed, copying the decision that was actually used. The snapshot does not change that decision.
3. If the table is absent, skip the insert and log once. Same optional-schema pattern as migration 10.

## Replay

`load_strategy_snapshots(conn, session_uid)` returns rows in lap order. Read-only. Training code must not import it until an evaluation script asks.

## Shadow undercut (car immediately ahead)

### Eligibility

Run only when all of these hold. Otherwise `status: "withheld"` and a reason list. No recommendation number.

- Race session, lap ≥ 2, not the last lap.
- Safety car status is `none`. Under SC, withhold (traffic is bunched; pit loss is a different model).
- Player has a Phase 5 forecast and a pit-loss estimate.
- Exactly one opponent has `position == player_position - 1`, is not `in_pit`, and has `last_lap_time_ms`.
- `gap_usable` is true for that car (`observed_udp`, progress age ≤ 5 s). If the only gap is `estimated_from_distance`, withhold. Do not convert metres at 83.3 m/s into a strategy delta.
- Opponent compound is in the known set and tyre age is present (age 0 is valid).

### Time boundary

Inputs are the snapshot for completed lap L. The candidate action is “box at the end of L” versus “stay out for the next H laps” with H = 2. Do not use lap L+1’s time as an input.

### Calculation (transparent, not ML)

Let `gap_s` be `strategy_gap_to_leader_ms / 1000` only when the car ahead is the leader; otherwise use `strategy_gap_to_car_in_front_ms` of the **player** if that value is `observed_udp`, else withhold. The opponent row’s gap to the leader is not the gap to the player.

`undercut_delta_s = pit_loss_s + (player_fresh_pace_s - opponent_recent_pace_s) * H - gap_s`

- `player_fresh_pace_s`: Phase 5 forecast for a new stint on the fitted-next compound, already produced for this lap.
- `opponent_recent_pace_s`: that car’s `last_lap_time_ms`. One lap, not a fitted slope. If session-history lap time for the same lap exists in the snapshot, prefer it and say so.
- Positive `undercut_delta_s` means the stop is expected to lose time to that car over H laps.

Traffic: if any other active car has `position` between the player and the predicted rejoin slot **and** `gap_usable`, add one line `traffic_cars: [...]` with their positions and gaps. Do not add a seconds penalty unless the car ahead of the rejoin slot has a last lap at least 1.0 s slower than the player’s fresh pace. That penalty is `min(1.5, their_last_lap - fresh_pace)` seconds, labelled `traffic_penalty_s`, and the reason is the lap-time difference. If those gaps are not `observed_udp`, set `traffic_penalty_s` null and `traffic_status: "unknown"`.

`net_s = undercut_delta_s + (traffic_penalty_s or 0)` when traffic is known. If traffic is unknown, `recommendation` is `insufficient_evidence` even if `undercut_delta_s` is negative.

### Output `shadow_undercut_v1`

`status` (`ok` / `withheld`), `recommendation` (`box_shadow` / `stay_out_shadow` / `insufficient_evidence`), `net_s`, `undercut_delta_s`, `traffic_penalty_s`, `horizon_laps: 2`, `ahead_vehicle_idx`, `gap_source`, `missing`, `reasons` (short strings). `box_shadow` only when `status` is `ok`, traffic is known, and `net_s < -0.5`. `stay_out_shadow` when `status` is `ok` and `net_s > 0.5`. Between those, `insufficient_evidence` (“inside the dead band”).

This recommendation is stored on the snapshot payload under `shadow_undercut`. It does not change `decision.action` and does not call radio.

### Errors

Missing forecast, missing pit loss, stale poll, or an exception: `status: withheld`, `reasons: [...]`. Do not default the gap to 0.

## Evaluation

On races recorded **after** snapshots exist:

- Join each snapshot to later `opponent_lap` / player `lap` rows.
- Outcome description, not a training label: position and time delta to that same car H laps later, split by whether the player actually boxed.
- Report agreement between `box_shadow` and the sign of the later time delta. Count withheld laps separately.
- Do not score the driver’s actual pit lap as the correct action.
- Do not score the 15 races without opponent rows, and do not score the existing 5 as if decision-time gaps had been stored.
- Synthetic packet tests prove decoding only.

## Tests to add when implementing

- One snapshot per completed lap; a replay does not insert a second row.
- Snapshot JSON has no key from lap L+1.
- `estimated_from_distance` withholds the undercut.
- Leader gap 0 stays usable.
- Stale progress withholds.
- Inactive car index is absent.
- SC status withholds.
- Phase 5 output byte-identical when the snapshot insert is skipped.
- Decision Engine action unchanged on a fixed fixture.
