# Personal Track Engineer — System Overview

> Status document prepared for the thesis supervision meeting.
> Covers the Backend, the database layer, and the Frontend, with an explicit
> separation between what is implemented and what is planned.

---

## Table of contents

1. [The system in one sentence](#the-system-in-one-sentence)
2. [Backend — the telemetry bridge](#1-backend--the-telemetry-bridge)
3. [Database — TimescaleDB in Docker](#2-database--timescaledb-in-docker)
4. [Frontend](#3-frontend)
5. [Status summary](#4-status-summary)
6. [Likely questions and prepared answers](#5-likely-questions-and-prepared-answers)

---

## The system in one sentence

A real-time pipeline that receives the UDP telemetry broadcast by the F1 25/26 game, decodes the raw binary protocol, streams it live to a web dashboard, and simultaneously persists it into a time-series database designed to feed machine-learning-based race-engineering recommendations.

It is split into three deployable pieces communicating over well-defined interfaces:

```mermaid
flowchart LR
    G[F1 25/26 Game] -->|UDP :20777 binary| B
    subgraph B[Backend - FastAPI :8000]
      L[UDP listener thread] --> P[Binary parser]
      P --> S[In-memory live state]
      P --> K[Batching DB sink thread]
      A[Analytics read layer]
    end
    S -->|WebSocket /ws, 10 Hz| F
    A -->|REST JSON| F
    K -->|batched INSERT/UPSERT| D[(TimescaleDB :5433<br/>Docker)]
    D --> A
    subgraph F[Frontend :5173]
      F1[Live dashboards]
      F2[3D car model]
      F3[React analytics app]
    end
```

The central architectural decision is the **decoupling of ingestion from persistence**. The game emits packets at roughly 20–60 Hz per car. If the receiving thread had to wait on a database write, packets would be lost in the OS socket buffer. The UDP thread therefore does only two cheap operations — parse and hand off — while everything slow happens on separate threads.

---

# 1. Backend — the telemetry bridge

Python 3.11, FastAPI + uvicorn, psycopg3 as the database driver. Roughly 4,000 lines of application code across seven modules in the `telemetry` package plus `main.py`.

## 1.1 Ingestion — `telemetry/udp_listener.py`

A single daemon thread binds a UDP socket to `0.0.0.0:20777` (the game's default telemetry port) and loops on `recvfrom(4096)`. The socket carries a 0.5-second timeout, which exists so shutdown is clean: the loop checks a stop flag twice per second rather than blocking indefinitely on a dead socket.

The listener maintains counters (`_packet_counter`, `_parsed_counter`, `_last_source`, `_last_received_at`) exposed through a diagnostics endpoint, so the UI can distinguish "the game is actually transmitting" from "telemetry is disabled in the game settings." That distinction saves considerable debugging time during a live demo.

## 1.2 Decoding — `telemetry/parser.py`

The largest and most technically involved module, around 1,200 lines. It implements EA's F1 UDP specification: a 29-byte header (`<HBBBBBQfIIBB`) followed by a packet-type-specific payload, all little-endian C structs.

Nine packet types are handled:

| ID | Packet | Content extracted |
|---|---|---|
| 0 | Motion | World position, velocity, G-forces, yaw/pitch/roll |
| 1 | Session | Track, session type, weather, temperatures, safety car status |
| 2 | Lap Data | Lap number, sector, position, deltas, pit status |
| 3 | Event | Fastest lap, collisions, overtakes, penalties, retirements |
| 4 | Participants | Driver names, teams, race numbers, AI-vs-human flag |
| 6 | Car Telemetry | Speed, throttle, brake, steering, gear, RPM, DRS, tyre temps |
| 7 | Car Status | Fuel, ERS energy and deploy mode, tyre compound and age |
| 10 | Car Damage | Per-corner tyre wear, wings, floor, engine, gearbox |
| 16 | Car Telemetry 2 | F1 26 only: active aero, overtake mode |

Three details are worth highlighting, since they reflect engineering judgement rather than mechanical transcription of a spec:

**Dual-format support.** F1 2025 and F1 2026 differ on the wire — 2026 carries 24 cars instead of 22, quantizes G-forces, and widens participant IDs. Instead of forking the parser, a `UdpLayout` dataclass holds struct sizes and offsets, with two instances (`LAYOUT_2025`, `LAYOUT_2026`). The parser reads the `packet_format` field from the first two header bytes and selects the layout at runtime. One codebase covers both games.

**The session UID problem.** The game's session identifier is an unsigned 64-bit integer; PostgreSQL's `BIGINT` is *signed* 64-bit, so roughly half of all session UIDs overflow it. The solution is `session_uid_to_pg()`, which reinterprets the same 64 bits as signed for storage, paired with `session_uid_to_api_str()`, which converts back to the unsigned decimal string for API and UI. The bit pattern is preserved, so the transformation is lossless — a purely representational change at the storage boundary, and a clean concrete example of an impedance mismatch between two systems.

**A fallback for missing data.** When the game reports `position = 0` (which occurs during formation laps and in certain session types), `_parse_lap_data` ranks active cars by total distance travelled and estimates time gaps assuming ~300 km/h. The live timing tower stays populated instead of collapsing to zeros.

## 1.3 Live state — `telemetry/state.py`

Packet types arrive at different rates and each carries only a fragment of the overall picture. `TelemetryState` merges them into one coherent dictionary — the exact shape the WebSocket transmits — guarded by a `threading.Lock`, since the UDP thread writes it while the async event loop reads it.

The same module contains a **track-map builder**: as the car drives, `(x, z)` coordinates are appended whenever the car has moved more than 0.5 m, capped at 2,500 points. When the car returns near the recording origin, loop closure is detected and the map is frozen. This yields a circuit outline without shipping any licensed track data — the geometry is learned from a single lap. Captured centrelines are saved as JSON under `track-models/`.

## 1.4 Persistence — `telemetry/pg_sink.py` (780 lines)

This is the piece worth walking through in the most depth, because it is where most of the non-obvious engineering lives. It is a classic **producer/consumer** with a bounded queue: the UDP thread calls `offer()`, and a dedicated daemon thread named `telemetry-pg-sink` batches and flushes.

**Deduplication.** The game re-sends packets, and UDP itself may deliver out of order. An in-memory dictionary maps `(session_uid, vehicle_idx, packet_id) → last_frame_id`; any packet whose frame ID is not strictly greater is dropped before it ever reaches the queue. Including `packet_id` in the key matters: several packet types share the same frame ID within a single UDP burst, and without it they would suppress one another. The cache is capped at 50,000 entries with eviction of the oldest half, so a long session cannot leak memory.

This dedup exists in the application rather than the database for a specific reason: TimescaleDB cannot enforce a `UNIQUE` constraint that does not include the partitioning column, so a natural `UNIQUE (session_uid, vehicle_idx, frame_id)` is impossible on the hypertables. The constraint is pushed up one layer, and the reasoning is documented in both `02_tables.sql` and `SCHEMA.md`.

**Backpressure.** The queue is bounded (default 8,000 items). On overflow, the *oldest* item is discarded and the new one is retried, with a `_dropped` counter incremented. The choice is deliberate: for live telemetry, recent data is more valuable than old data, so the system degrades by losing history rather than by falling behind in real time.

**Translation.** `parsed_to_pg_ops()` converts one parsed packet into a list of `(operation_type, row_tuple)` pairs across thirteen operation types. It absorbs several real-world irregularities: tyre state can arrive from three different packet sources (full data, partial wear, or status only), so missing fields are filled from a `_TYRE_NULLS` template; and driver/team IDs of 65535 (the F1 spec's marker for a human player) exceed PostgreSQL's `SMALLINT` range and are clamped to `NULL` rather than being allowed to abort an entire batch with a `DataError`.

**Ordered flushing.** `_flush()` executes a batch in strict referential order inside one transaction: ensure sessions exist (an `ON CONFLICT DO NOTHING` guard so foreign keys from the hypertables cannot fail), then track upserts, session upserts, driver/team/participant upserts, and finally the eight time-series inserts. On any exception, the transaction rolls back and the error is logged.

**Fault isolation.** In the worker loop, each operation type flushes on its own connection and transaction. A malformed `driver_input` row therefore cannot roll back valid `car_damage` or `tyre_state` rows. The trade-off — more transactions in exchange for blast-radius containment — is the right one for a data-collection system where partial data beats no data.

**Two flush triggers.** A time trigger (default every 50 ms) and a size trigger (default 250 rows for a given table) each cause a flush. Low-traffic periods stay responsive; high-traffic bursts do not accumulate unbounded memory.

**Tunable subsampling.** `F1_PG_WRITE_EVERY_N` keeps only 1-in-N rows for the six high-rate tables, using `frame_id % N`. It defaults to 1 (keep everything), but provides a single knob to trade storage against resolution if a full race proves too large.

## 1.5 Read path — `telemetry/analytics_db.py`

The post-session query layer. It lists sessions, resolves which car to analyse (`vehicle_idx = -1` auto-selects the car with the most samples, which is normally the player), and returns time series for driver inputs, tyre state, strategy, race state, and motion. Every series is **downsampled** by stride to a `max_points` ceiling of 8,000–12,000 — a full race would otherwise return millions of rows and stall the browser — and each series carries a relative `t` axis so charts share a common origin.

`compute_summary()` derives best and average lap, tyre wear rate per hour, fuel consumption per lap, pit stop count, and ERS deploy-mode distribution. These are currently hand-written SQL aggregates, and they are precisely the quantities a future model would predict rather than merely report.

## 1.6 Supporting modules

`pg_pool.py` provides a process-wide psycopg3 connection pool (1–5 connections), shared between the sink thread and the analytics read path. `db_admin.py` inserts and deletes a full set of test rows across all thirteen ingest tables in foreign-key order, driven from a button in the UI, which makes database connectivity verifiable without launching the game. `mysql_sink.py` is the earlier MySQL implementation, retained for comparison but no longer imported.

## 1.7 API surface — `main.py`

FastAPI, roughly 516 lines, served on port 8000.

| Category | Endpoints |
|---|---|
| Live | `GET /telemetry`, `WS /ws` (snapshot every 100 ms) |
| Diagnostics | `GET /api/udp/status` |
| Analytics | `GET /sessions`, and per session `/driver-inputs`, `/tyre-data`, `/strategy-data`, `/race-state`, `/car-motion`, `/summary`, `/meta` |
| Track assets | `GET /track-model/{slug}`, `GET\|PUT /track-map-config/{slug}`, `GET /track-image/{slug}` |
| Track capture | `POST /track-model/capture/start`, `GET .../status`, `POST .../stop` |
| DB testing | `POST /api/db/test-insert`, `POST /api/db/test-delete` |

Blocking database calls are dispatched via `asyncio.to_thread()` so a slow query never stalls the event loop or the WebSocket stream. The concurrency model overall: one async event loop, one UDP thread, one sink thread, a lock-protected shared state object, and a thread-safe connection pool.

## 1.8 Validation

`validate_e2e.py` is a 763-line integration harness. It synthesises F1 2026 UDP packets byte by byte, pushes them through the real parser and the real sink, then verifies row counts across all tables, checks that deduplication actually rejects replays, measures burst latency, exercises the analytics functions, and confirms the WebSocket payload is JSON-serialisable. It runs end to end without the game installed — useful both for CI and for demonstrating correctness in a defence.

---

# 2. Database — TimescaleDB in Docker

## 2.1 Why Docker

The database runs as a single Docker Compose service. The reasons are worth stating explicitly, because they are defensible engineering choices rather than convenience:

**Reproducibility.** `docker compose up -d` produces a byte-identical database on any machine: same PostgreSQL 17, same TimescaleDB 2.22.1, same extensions, same schema. There is no "works on my laptop" gap between development and the machine used for the defence.

**Schema as code, versioned in git.** Six SQL files are bind-mounted read-only into `/docker-entrypoint-initdb.d/` and executed in lexicographic order on first startup. The schema lives in the repository rather than in someone's pgAdmin history, and it is reviewable in a diff.

**No conflict with the host.** The container maps host port **5433** to container port 5432, so an existing local PostgreSQL installation on 5432 is untouched.

**Disposability with intent.** Data lives in a named volume `timescale_data`, so container restarts preserve it, while `docker compose down --volumes` gives a clean slate on demand. During schema iteration that distinction is what makes rapid change safe.

**Isolation of a specialised extension.** TimescaleDB is not a stock PostgreSQL feature; installing it natively on Windows is awkward. The official image removes that entirely.

The service also declares a healthcheck (`pg_isready` every 10 s), `restart: unless-stopped`, and `TIMESCALEDB_TELEMETRY=off`.

### Init script order

| Order | File | Creates |
|---|---|---|
| 1 | `00_extensions.sql` | `timescaledb` extension |
| 2 | `01_types.sql` | 4 ENUM types |
| 3 | `02_tables.sql` | 17 tables |
| 4 | `03_indexes.sql` | 39 named indexes |
| 5 | `04_hypertables.sql` | 8 hypertables + compression layout |
| 6 | `05_policies.sql` | 8 compression + 6 retention policies |

## 2.2 Why TimescaleDB rather than plain PostgreSQL or InfluxDB

The workload is genuinely hybrid. Tick telemetry at 20–60 Hz per car across up to 24 cars is a time-series problem. But sessions, drivers, teams, tracks, laps, and recommendations are relational, with real foreign keys and joins. A pure time-series database would handle the first half and force the second half into the application. Plain PostgreSQL would handle the second half and struggle with the first at scale.

TimescaleDB is a PostgreSQL extension, so the relational half is unchanged — ordinary tables, ordinary constraints, ordinary SQL — while eight tables become **hypertables**, transparently partitioned into time-based chunks with automatic compression and retention. One database, one driver, one query language, both workloads.

## 2.3 Schema — 17 tables in four layers

### Layer 1 — Reference catalogues

Small, slowly-changing lookup tables, populated lazily by upsert as the game reveals them.

| Table | Key columns |
|---|---|
| `track` | `track_id` PK, `name`, `slug` UNIQUE, `length_m`, `country`, `circuit_type` (CHECK: permanent / street / hybrid) |
| `team` | `team_id` PK, `name` |
| `driver` | `driver_id` PK, `name`, `nationality` |

### Layer 2 — Session entities

| Table | Key columns |
|---|---|
| `session` | `session_uid` BIGINT PK, `track_id` FK, `session_type`, `total_laps_configured`, `game_version`, `primary_vehicle_idx`, `first_seen_at` / `last_seen_at`, `first_session_time` / `last_session_time`, `status` (ENUM: active / completed / abandoned) |
| `session_participant` | Composite PK `(session_uid, vehicle_idx)`, FKs to `driver` and `team`, `race_number`, `display_name`, `ai_controlled`, timestamps |

`session_participant` is the join table representing "this car, in this session, driven by this driver, for this team" — the entity that laps and recommendations ultimately hang off.

### Layer 3 — Time-series hypertables (8)

Every hypertable shares a common spine: a `BIGSERIAL id`, `session_uid` (FK, `ON DELETE CASCADE`), `vehicle_idx`, `session_time` (game-relative seconds, used for ordering in the API), `frame_id` (the monotonic game frame, which is the join key for feature engineering), and `created_at` (wall-clock ingest time, which is the **partitioning column**). The primary key is `(id, created_at)`, because TimescaleDB requires the partitioning column to participate in any unique constraint.

| Table | Chunk | Content |
|---|---|---|
| `driver_input` | 1 day | Speed, throttle, brake, steer, clutch, gear, RPM, DRS, suggested gear |
| `tyre_state` | 1 day | Wear, surface temp, inner temp, pressure — all per corner — plus age and compound |
| `strategy_state` | 1 day | Fuel in tank / capacity / remaining laps, fuel mix, ERS energy, deploy mode, MGU-K and MGU-H harvest, energy deployed this lap |
| `race_state` | 1 day | Lap number, lap and total distance, current and last lap time, sector, position, delta to car ahead and to leader, pit status, pit stops, penalties, warnings, result and driver status |
| `car_motion` | 1 day | Position, velocity, lateral/longitudinal/vertical G, yaw, pitch, roll |
| `car_damage` | 1 day | Per-corner tyre damage plus wings, floor, diffuser, sidepod, engine, gearbox |
| `session_condition` | 7 days | Weather, track and air temperature, time remaining, duration, safety car status (session-scoped, no `vehicle_idx`) |
| `session_event` | 7 days | `event_type CHAR(4)` (FTLP, PITS, CHQF, …) plus a `JSONB` details column for the variable payload |

39 named indexes are defined in `03_indexes.sql`, following three consistent patterns: an API index `(session_uid, session_time DESC)` for chart queries, a frame index for feature joins, and a dedup index `(session_uid, frame_id)`. Two are **partial** indexes — `idx_race_state_lap_time WHERE last_lap_time > 0` and `idx_rec_pending WHERE recommendation_status = 'pending'` — which index only the rows actually queried and stay small.

### Layer 4 — Derived and ML tables (schema defined, not yet populated)

| Table | Purpose |
|---|---|
| `lap` | One row per completed lap: lap and sector times, validity, in/out-lap flags, compound and tyre age at start, fuel at start, session time bounds. UNIQUE on `(session_uid, vehicle_idx, lap_number)` |
| `lap_feature` | 1:1 with `lap`, keyed by `lap_id`. ~35 typed feature columns grouped as driver inputs (average and max speed, throttle/brake/coast/DRS percentages, steering RMS), tyres (wear deltas, average temperature and pressure), strategy (fuel consumed, ERS deployed and harvested), racing (positions gained, average delta to leader), dynamics (lateral and longitudinal G, yaw rate), damage, and environment. Carries a `feature_version` string so multiple feature generations can coexist |
| `session_summary` | Cached per-session-per-car aggregates, with `ers_deploy_mode_counts` as JSONB |
| `recommendations` | The output surface: `recommendation_type`, free-text `recommendation_text`, `severity` (LOW/MEDIUM/HIGH/CRITICAL), `confidence` with a CHECK constraint on 0.0–1.0, `source_model`, plus `recommendation_source` (rule_engine / ml_model / hybrid / manual) and a lifecycle `recommendation_status` (pending / shown / accepted / ignored / expired) |

The `recommendations` design is worth pointing out: tracking whether a recommendation was *accepted* or *ignored* creates a feedback signal, which is what would eventually allow the system to be evaluated rather than merely demonstrated.

Four ENUM types (`session_status`, `recommendation_status`, `recommendation_source`, `recommendation_severity`) enforce these vocabularies at the type level rather than in application code.

## 2.4 Data lifecycle

`05_policies.sql` declares automatic policies:

- **Compression** — the six high-rate vehicle tables compress after 7 days, `session_condition` and `session_event` after 30 days. Compression is configured with `segmentby = session_uid` and `orderby = vehicle_idx, frame_id`, which matches the natural query pattern and yields high compression ratios on columnar-similar data.
- **Retention** — the six high-rate tables drop chunks after 180 days. The condition and event tables, and every Layer 1/2/4 table, are kept indefinitely: raw ticks are expendable once features are extracted, but laps, features, and summaries are the actual research artefacts.

That policy pair is the concrete justification for choosing TimescaleDB, and it is a clean answer to "what happens when the database fills up."

## 2.5 Current usage

Thirteen tables are written live by the sink; eleven are read by the analytics endpoints. The four Layer-4 tables are fully specified but not yet written — `compute_summary()` currently aggregates directly from the hypertables at query time instead of reading `session_summary`. Documentation lives in `README.md`, `SCHEMA.md` (616 lines covering column semantics and the dedup rationale), and `ER_DIAGRAM.md` (a Mermaid entity-relationship diagram).

---

# 3. Frontend

Deliberately split by workload: the live surfaces are dependency-free static pages so that nothing sits between the WebSocket and the screen, while the post-session analytics is a React + TypeScript + Vite application where a component model and a charting library genuinely pay for themselves. Served on port 5173.

## 3.1 Live dashboards (three variants)

All three connect to `ws://localhost:8000/ws`, receive a JSON snapshot ten times per second, pass it to a central `render(data)` function, and auto-reconnect on disconnect.

**Classic dashboard** (`index.html`) — the original full-coverage view. A live timing tower with positions, gaps and tyre compounds; a 2D SVG car schematic showing per-corner wear, temperature, pressure and brake temperature alongside wing, engine and gearbox damage; speed, pedals, gear, lap and sector times, fuel; the 2026 hybrid readouts (ICE and MGU-K power, overtake mode, active aero, harvest limit); a canvas track map with all cars plotted; and the database test controls.

**Pit wall** (`pitwall/`) — a full-screen race-engineer layout. Left column carries speed, gear, an RPM bar, vertical throttle and brake bars, a rotating SVG steering wheel, DRS and tyre state. Centre holds the live track map with an order board overlay. Right column holds the 3D car, damage readouts, the ERS battery bar, fuel load and engine mode controls.

**Simulated final / PTE** (`simulated_final/`) — the layout closest to the thesis vision. It adds a rolling 180-sample canvas time-series chart with sector grid lines, lap-delta sparklines, a 14-segment RPM gauge, and a sector-coloured racing line. It boots into a built-in simulator (`makeSimFrame()` generating sinusoidal telemetry) and transparently upgrades to live data when the backend starts sending — meaning the interface is always demonstrable, with or without the game running.

## 3.2 The 3D model

Three.js 0.165 loaded from CDN as ES modules, with `GLTFLoader` for GLB assets and `OrbitControls` for camera manipulation (damping, auto-rotate, distance clamps). The module is `pitwall/chassis3d.js`, shared by both the pit wall and the PTE dashboard.

The part that goes beyond decoration is the **telemetry binding**. A `MESH_EXACT` table maps GLB mesh names to logical car parts — front wing, rear wing, body, suspension, the four tyres and the four brake discs — and `applyDamage()` writes emissive material colours on those meshes on every WebSocket frame. Damage percentage drives a green/yellow/red ramp on the bodywork; measured surface temperature drives the tyre colours; brake temperature drives the discs. The 3D car is a live telemetry visualisation, not a static prop.

A companion tool, `tools/glb-inspector.html`, walks the meshes of an arbitrary GLB and lets each one be assigned to a logical part, exporting the mapping. Swapping in a different car model is a configuration step rather than a code change.

**Current limitations, stated plainly:** the model still needs refinement. The GLB asset is loaded opportunistically by probing several candidate filenames and is not version-controlled, so the pit wall falls back to the 2D SVG schematic when it is absent. There are no animations — wheels do not rotate, suspension does not travel, steering is not applied to the front wheels. Colour mapping is the only channel currently bound. Lighting and materials are functional rather than presentable. Refining this is a natural next milestone and an easy one to show progress on.

## 3.3 Analytics application

React 18 + TypeScript + Vite 6, with Recharts for plotting, built into `analytics/`. Two custom hooks (`useSessionList`, `useSessionAnalytics`) fetch five time series plus a summary in parallel for the selected session; state is plain `useState`/`useEffect` with no external state library, which is proportionate to the scope.

Sections cover a session header (track, length, laps, weather, temperatures, best and average lap), driving inputs (throttle versus brake as step lines with a brush for time-zooming, plus speed and steering), tyres (wear and surface temperature per corner), fuel and ERS (including a deploy-mode bar chart), laps (lap times, delta to leader, position over time, with pit stops as reference lines), a canvas racing line reconstructed from `pos_x`/`pos_z`, and the derived summary metrics. A lap filter narrows every chart to a single lap.

Two utilities matter for usability at scale: `decimatePedalSeries` downsamples pedal traces while preserving the step edges (naive subsampling destroys the visual character of a brake application), and `lapFilter` handles time windowing and pit-stop markers.

## 3.4 AI integration — the planned direction

This is currently the least-built area, and it is the right one to frame as the next phase.

**What exists today.** The pit wall contains a "Race Engineer · Team Radio" panel — a chat surface with a message area, a microphone button and a disabled input, labelled as coming soon. The PTE dashboard has an "AI Engineer" panel that produces genuinely useful text, but through **rule-based heuristics**: it compares sector times against baselines and emits coaching messages such as "losing time in Sector 2," plus setup suggestions derived from speed and damage thresholds. No LLM, no speech recognition, no wake word. The backend contains no AI or ML code at all.

**Where it is heading.** The intended end state is a conversational race engineer with **Alexa-style wake-word activation** — hands-free by necessity, since the driver's hands are on the wheel. Speaking a trigger phrase opens a listening window, speech is transcribed, and the question is answered in voice by a model grounded in the live telemetry state and the historical session data already in the database.

**Why the current architecture already supports this.** This is the strongest point to make, because it shows the groundwork was intentional rather than incidental:

- The live `TelemetryState` dictionary is exactly the context object an assistant needs for "how are my tyres?"
- The analytics layer already answers historical questions in structured form, which is what a retrieval or tool-calling layer would consume for "was I quicker on the medium?"
- The `recommendations` table is already designed as the assistant's output surface, with severity, confidence, source attribution and an acceptance lifecycle — so responses become persisted, evaluable artefacts rather than transient chat.
- The `lap_feature` table is the training and grounding substrate, versioned so feature generations can be compared.
- Both the chat panel and the microphone affordance already exist in the UI, so integration is wiring rather than redesign.

---

# 4. Status summary

| Area | State |
|---|---|
| UDP ingestion, dual 2025/2026 format | Complete |
| Binary parsing, 9 packet types | Complete |
| Live WebSocket streaming at 10 Hz | Complete |
| Batched, deduplicated, fault-isolated persistence | Complete |
| Database schema, 17 tables, compression and retention policies | Complete |
| Post-session analytics API and React dashboard | Complete |
| Automatic track-map learning and calibration tooling | Complete |
| End-to-end validation harness | Complete |
| 3D car with live damage and temperature binding | Working, needs refinement |
| Lap segmentation → `lap` table | Schema ready, not implemented |
| Feature engineering → `lap_feature` | Schema ready, not implemented |
| ML models and `recommendations` pipeline | Schema ready, not implemented |
| Conversational AI with wake-word activation | UI placeholder only |

The natural narrative for the meeting: the **data infrastructure is finished and validated end to end** — ingestion, decoding, streaming, storage and analysis all work against the real game. The remaining thesis contribution sits in the layer above it: turning stored telemetry into lap-level features, features into models, and models into recommendations delivered through a voice-activated engineer. The schema for that layer is already designed, which means the next phase is implementation against a fixed target rather than exploratory design.

---

# 5. Likely questions and prepared answers

**Why not use an existing telemetry tool?** Existing tools display data. This system stores it in an ML-ready relational schema and is built to close the loop from telemetry to advice, with the recommendation acceptance lifecycle providing an evaluation signal.

**Why a video game rather than real data?** F1 game telemetry follows the same protocol structure and semantics as real FIA telemetry, provides ground truth unavailable from real teams, and allows controlled, repeatable experiments — the same conditions can be re-run to isolate a single variable.

**How much data does a race produce?** Six high-rate tables at roughly 20 Hz per car; the `F1_PG_WRITE_EVERY_N` knob trades resolution for volume, Timescale compression handles medium-term storage, and 180-day retention on tick data bounds the long term while the derived lap-level artefacts are kept indefinitely.

**What happens if the database goes down?** Live streaming is entirely unaffected — the sink is on a separate thread with a bounded queue, and flush failures are logged and rolled back per operation type rather than crashing ingestion. The dashboard keeps running; only persistence pauses.

**Is any of it tested?** `validate_e2e.py` synthesises real UDP packets and asserts on parsing, deduplication, all seventeen tables, burst latency and analytics correctness, without requiring the game.

---

## Appendix — running the system

```powershell
# 1. Database
cd database
docker compose up -d

# 2. Backend  (http://localhost:8000)
cd Backend
.\start-dev.ps1

# 3. Frontend (http://localhost:5173)
cd Frontend
.\start-dev.ps1
```

Backend configuration is read from `Backend/.env`:

| Variable | Default | Purpose |
|---|---|---|
| `F1_PG_ENABLED` | off | Master switch for database persistence |
| `F1_PG_HOST` / `F1_PG_PORT` | `127.0.0.1` / `5433` | Database endpoint |
| `F1_PG_USER` / `F1_PG_PASSWORD` / `F1_PG_DATABASE` | `postgres` / `postgres` / `telemetry` | Credentials |
| `F1_PG_WRITE_EVERY_N` | `1` | Keep 1-in-N rows on high-rate tables |
| `F1_PG_QUEUE_MAX` | `8000` | Bounded queue size |
| `F1_PG_BATCH_MS` | `50` | Time-based flush interval |
| `F1_PG_BATCH_ROWS` | `250` | Size-based flush threshold |
