-- F1 user database (SQLite, phase 1). Separate from ML/telemetry stores.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_version (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    version INTEGER NOT NULL,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT,
    password_hash TEXT,
    is_active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS auth_sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    token_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT,
    revoked_at TEXT
);

CREATE TABLE IF NOT EXISTS user_preferences (
    user_id TEXT PRIMARY KEY REFERENCES users(id),
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_driver_profile (
    user_id TEXT PRIMARY KEY REFERENCES users(id),
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_strategy_priors (
    user_id TEXT NOT NULL REFERENCES users(id),
    strategy_key TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, strategy_key)
);

CREATE TABLE IF NOT EXISTS race_sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    session_uid TEXT NOT NULL,
    track_id INTEGER,
    track_name TEXT,
    session_type INTEGER,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    outcome TEXT,
    result_position INTEGER,
    total_laps INTEGER,
    player_car_idx INTEGER,
    build_tag TEXT,
    UNIQUE (user_id, session_uid)
);

CREATE TABLE IF NOT EXISTS session_cars (
    session_id TEXT NOT NULL REFERENCES race_sessions(id) ON DELETE CASCADE,
    car_idx INTEGER NOT NULL,
    driver_id INTEGER,
    name TEXT,
    team_id INTEGER,
    is_player INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (session_id, car_idx)
);

CREATE TABLE IF NOT EXISTS player_udp_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES race_sessions(id) ON DELETE CASCADE,
    session_uid TEXT NOT NULL,
    car_idx INTEGER NOT NULL,
    frame_id INTEGER,
    session_time REAL,
    received_at TEXT,
    lap_number INTEGER,
    sector INTEGER,
    lap_distance REAL,
    total_distance REAL,
    current_lap_time REAL,
    last_lap_time REAL,
    delta_to_car_in_front REAL,
    delta_to_leader REAL,
    pit_status INTEGER,
    num_pit_stops INTEGER,
    penalties INTEGER,
    warnings INTEGER,
    driver_status INTEGER,
    result_status INTEGER,
    speed REAL,
    throttle REAL,
    brake REAL,
    steer REAL,
    clutch REAL,
    gear INTEGER,
    engine_rpm INTEGER,
    drs INTEGER,
    fuel_in_tank REAL,
    fuel_remaining_laps REAL,
    ers_energy REAL,
    tyre_wear_fl REAL,
    tyre_wear_fr REAL,
    tyre_wear_rl REAL,
    tyre_wear_rr REAL,
    tyre_temp_surface_fl REAL,
    tyre_temp_surface_fr REAL,
    tyre_temp_surface_rl REAL,
    tyre_temp_surface_rr REAL,
    tyre_pressure_fl REAL,
    tyre_pressure_fr REAL,
    tyre_pressure_rl REAL,
    tyre_pressure_rr REAL,
    tyre_age_laps INTEGER,
    tyre_compound_actual INTEGER,
    tyre_compound_visual INTEGER,
    front_wing_damage REAL,
    rear_wing_damage REAL,
    pos_x REAL,
    pos_y REAL,
    pos_z REAL,
    g_force_lat REAL,
    g_force_long REAL,
    g_force_vert REAL,
    position INTEGER,
    extra_json TEXT
);

CREATE TABLE IF NOT EXISTS opponent_udp_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES race_sessions(id) ON DELETE CASCADE,
    session_uid TEXT NOT NULL,
    car_idx INTEGER NOT NULL,
    frame_id INTEGER,
    session_time REAL,
    received_at TEXT,
    lap_number INTEGER,
    sector INTEGER,
    lap_distance REAL,
    total_distance REAL,
    current_lap_time REAL,
    last_lap_time REAL,
    delta_to_car_in_front REAL,
    delta_to_leader REAL,
    pit_status INTEGER,
    num_pit_stops INTEGER,
    penalties INTEGER,
    warnings INTEGER,
    driver_status INTEGER,
    result_status INTEGER,
    speed REAL,
    throttle REAL,
    brake REAL,
    steer REAL,
    clutch REAL,
    gear INTEGER,
    engine_rpm INTEGER,
    drs INTEGER,
    fuel_in_tank REAL,
    fuel_remaining_laps REAL,
    ers_energy REAL,
    tyre_wear_fl REAL,
    tyre_wear_fr REAL,
    tyre_wear_rl REAL,
    tyre_wear_rr REAL,
    tyre_temp_surface_fl REAL,
    tyre_temp_surface_fr REAL,
    tyre_temp_surface_rl REAL,
    tyre_temp_surface_rr REAL,
    tyre_pressure_fl REAL,
    tyre_pressure_fr REAL,
    tyre_pressure_rl REAL,
    tyre_pressure_rr REAL,
    tyre_age_laps INTEGER,
    tyre_compound_actual INTEGER,
    tyre_compound_visual INTEGER,
    front_wing_damage REAL,
    rear_wing_damage REAL,
    pos_x REAL,
    pos_y REAL,
    pos_z REAL,
    g_force_lat REAL,
    g_force_long REAL,
    g_force_vert REAL,
    position INTEGER,
    extra_json TEXT
);

CREATE TABLE IF NOT EXISTS race_laps (
    session_id TEXT NOT NULL REFERENCES race_sessions(id) ON DELETE CASCADE,
    car_idx INTEGER NOT NULL,
    lap_number INTEGER NOT NULL,
    lap_time_ms INTEGER,
    sector1_ms INTEGER,
    sector2_ms INTEGER,
    sector3_ms INTEGER,
    lap_valid_flags INTEGER,
    position_end INTEGER,
    compound_actual INTEGER,
    compound_visual INTEGER,
    tyre_age_start INTEGER,
    tyre_age_end INTEGER,
    pitted INTEGER,
    PRIMARY KEY (session_id, car_idx, lap_number)
);

CREATE TABLE IF NOT EXISTS race_sectors (
    session_id TEXT NOT NULL REFERENCES race_sessions(id) ON DELETE CASCADE,
    car_idx INTEGER NOT NULL,
    lap_number INTEGER NOT NULL,
    sector INTEGER NOT NULL,
    sector_time_ms INTEGER,
    PRIMARY KEY (session_id, car_idx, lap_number, sector)
);

CREATE TABLE IF NOT EXISTS race_stints (
    session_id TEXT NOT NULL REFERENCES race_sessions(id) ON DELETE CASCADE,
    car_idx INTEGER NOT NULL,
    stint_idx INTEGER NOT NULL,
    start_lap INTEGER,
    end_lap INTEGER,
    compound_actual INTEGER,
    compound_visual INTEGER,
    source TEXT,
    PRIMARY KEY (session_id, car_idx, stint_idx)
);

CREATE TABLE IF NOT EXISTS radio_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES race_sessions(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    emitted_at TEXT NOT NULL,
    kind TEXT,
    source TEXT,
    text TEXT NOT NULL,
    lap_number INTEGER,
    event_id TEXT,
    extra_json TEXT
);

CREATE TABLE IF NOT EXISTS strategy_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES race_sessions(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    emitted_at TEXT NOT NULL,
    kind TEXT,
    source TEXT,
    text TEXT NOT NULL,
    lap_number INTEGER,
    event_id TEXT,
    extra_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_race_sessions_user_started ON race_sessions(user_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_session_cars_player ON session_cars(session_id, is_player);
CREATE INDEX IF NOT EXISTS idx_player_udp_session_time ON player_udp_entries(session_id, session_time);
CREATE INDEX IF NOT EXISTS idx_player_udp_lap ON player_udp_entries(session_id, lap_number, session_time);
CREATE INDEX IF NOT EXISTS idx_player_udp_user_session ON player_udp_entries(user_id, session_id);
CREATE INDEX IF NOT EXISTS idx_opponent_udp_car_time ON opponent_udp_entries(session_id, car_idx, session_time);
CREATE INDEX IF NOT EXISTS idx_opponent_udp_car_lap ON opponent_udp_entries(session_id, car_idx, lap_number, session_time);
CREATE INDEX IF NOT EXISTS idx_opponent_udp_session_time ON opponent_udp_entries(session_id, session_time);
CREATE INDEX IF NOT EXISTS idx_radio_session ON radio_events(session_id, emitted_at);
CREATE INDEX IF NOT EXISTS idx_strategy_session ON strategy_events(session_id, emitted_at);