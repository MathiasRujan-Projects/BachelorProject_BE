-- F1 25 telemetry storage (MySQL 8+)
-- Run: mysql -u root -p < schema_f1_telemetry_mysql.sql
-- Or paste into MySQL Workbench.
--
-- Automatic inserts from the FastAPI backend (telemetry.mysql_sink):
--   set F1_MYSQL_ENABLED=1
--   set F1_MYSQL_PASSWORD=yourpassword
--   optional: F1_MYSQL_HOST, F1_MYSQL_PORT, F1_MYSQL_USER, F1_MYSQL_DATABASE
--   optional: F1_MYSQL_WRITE_EVERY_N=2   (keep 1 of every 2 high-rate rows)
--   optional: F1_MYSQL_BATCH_MS=50, F1_MYSQL_QUEUE_MAX=8000

CREATE DATABASE IF NOT EXISTS f1_telemetry
  DEFAULT CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE f1_telemetry;

-- ---------------------------------------------------------------------------
-- Time-series facts (high volume): index by session + time for range queries
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS driver_inputs (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  session_uid   BIGINT UNSIGNED NOT NULL,
  session_time  DOUBLE NOT NULL,
  frame_id      INT UNSIGNED NOT NULL,
  vehicle_idx   TINYINT UNSIGNED NOT NULL,
  speed         SMALLINT UNSIGNED NOT NULL,
  throttle      DOUBLE NOT NULL,
  brake         DOUBLE NOT NULL,
  steer         DOUBLE NOT NULL,
  clutch        TINYINT UNSIGNED NOT NULL,
  gear          TINYINT NOT NULL,
  engine_rpm    SMALLINT UNSIGNED NOT NULL,
  drs           TINYINT UNSIGNED NOT NULL,
  suggested_gear TINYINT NOT NULL,
  KEY idx_session_time (session_uid, session_time),
  KEY idx_session_frame (session_uid, frame_id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS tyre_data (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  session_uid   BIGINT UNSIGNED NOT NULL,
  session_time  DOUBLE NOT NULL,
  frame_id      INT UNSIGNED NOT NULL,
  vehicle_idx   TINYINT UNSIGNED NOT NULL,
  tyre_wear_fl  DOUBLE NULL,
  tyre_wear_fr  DOUBLE NULL,
  tyre_wear_rl  DOUBLE NULL,
  tyre_wear_rr  DOUBLE NULL,
  tyre_temp_surface_fl TINYINT UNSIGNED NULL,
  tyre_temp_surface_fr TINYINT UNSIGNED NULL,
  tyre_temp_surface_rl TINYINT UNSIGNED NULL,
  tyre_temp_surface_rr TINYINT UNSIGNED NULL,
  tyre_temp_inner_fl   TINYINT UNSIGNED NULL,
  tyre_temp_inner_fr   TINYINT UNSIGNED NULL,
  tyre_temp_inner_rl   TINYINT UNSIGNED NULL,
  tyre_temp_inner_rr   TINYINT UNSIGNED NULL,
  tyre_pressure_fl     DOUBLE NULL,
  tyre_pressure_fr     DOUBLE NULL,
  tyre_pressure_rl     DOUBLE NULL,
  tyre_pressure_rr     DOUBLE NULL,
  tyre_age_laps        TINYINT UNSIGNED NULL,
  tyre_compound_actual TINYINT UNSIGNED NULL,
  tyre_compound_visual TINYINT UNSIGNED NULL,
  KEY idx_session_time (session_uid, session_time)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS strategy_data (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  session_uid   BIGINT UNSIGNED NOT NULL,
  session_time  DOUBLE NOT NULL,
  frame_id      INT UNSIGNED NOT NULL,
  vehicle_idx   TINYINT UNSIGNED NOT NULL,
  fuel_in_tank  DOUBLE NOT NULL,
  fuel_capacity DOUBLE NOT NULL,
  fuel_remaining_laps DOUBLE NOT NULL,
  fuel_mix      TINYINT UNSIGNED NOT NULL,
  ers_energy    DOUBLE NOT NULL,
  ers_deploy_mode TINYINT UNSIGNED NOT NULL,
  ers_harvested_mguk DOUBLE NOT NULL,
  ers_harvested_mguh DOUBLE NOT NULL,
  ers_deployed_this_lap DOUBLE NOT NULL,
  KEY idx_session_time (session_uid, session_time)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS race_state (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  session_uid   BIGINT UNSIGNED NOT NULL,
  session_time  DOUBLE NOT NULL,
  frame_id      INT UNSIGNED NOT NULL,
  vehicle_idx   TINYINT UNSIGNED NOT NULL,
  lap_number    TINYINT UNSIGNED NOT NULL,
  lap_distance  DOUBLE NOT NULL,
  total_distance DOUBLE NOT NULL,
  current_lap_time INT UNSIGNED NOT NULL,
  last_lap_time    INT UNSIGNED NOT NULL,
  sector        TINYINT UNSIGNED NOT NULL,
  position      TINYINT UNSIGNED NOT NULL,
  delta_to_car_in_front INT NOT NULL,
  delta_to_leader       INT NOT NULL,
  pit_status    TINYINT UNSIGNED NOT NULL,
  num_pit_stops TINYINT UNSIGNED NOT NULL,
  penalties     TINYINT UNSIGNED NOT NULL,
  warnings      TINYINT UNSIGNED NOT NULL,
  result_status TINYINT UNSIGNED NOT NULL,
  driver_status TINYINT UNSIGNED NOT NULL,
  KEY idx_session_time (session_uid, session_time)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS car_motion (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  session_uid   BIGINT UNSIGNED NOT NULL,
  session_time  DOUBLE NOT NULL,
  frame_id      INT UNSIGNED NOT NULL,
  vehicle_idx   TINYINT UNSIGNED NOT NULL,
  pos_x         DOUBLE NOT NULL,
  pos_y         DOUBLE NOT NULL,
  pos_z         DOUBLE NOT NULL,
  vel_x         DOUBLE NOT NULL,
  vel_y         DOUBLE NOT NULL,
  vel_z         DOUBLE NOT NULL,
  g_force_lat   DOUBLE NOT NULL,
  g_force_long  DOUBLE NOT NULL,
  g_force_vert  DOUBLE NOT NULL,
  yaw           DOUBLE NOT NULL,
  pitch         DOUBLE NOT NULL,
  roll          DOUBLE NOT NULL,
  KEY idx_session_time (session_uid, session_time)
) ENGINE=InnoDB;

-- Session packet snapshots (low rate)
CREATE TABLE IF NOT EXISTS session_data (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  session_uid   BIGINT UNSIGNED NOT NULL,
  session_time  DOUBLE NOT NULL,
  frame_id      INT UNSIGNED NOT NULL,
  track_id      TINYINT NOT NULL,
  track_length  SMALLINT UNSIGNED NOT NULL,
  total_laps    TINYINT UNSIGNED NOT NULL,
  weather       TINYINT UNSIGNED NOT NULL,
  track_temperature TINYINT NOT NULL,
  air_temperature   TINYINT NOT NULL,
  session_type  TINYINT UNSIGNED NOT NULL,
  session_time_left  SMALLINT UNSIGNED NOT NULL,
  session_duration   SMALLINT UNSIGNED NOT NULL,
  safety_car_status  TINYINT UNSIGNED NOT NULL,
  KEY idx_session_time (session_uid, session_time)
) ENGINE=InnoDB;

-- Discrete events
CREATE TABLE IF NOT EXISTS events (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  session_uid   BIGINT UNSIGNED NOT NULL,
  session_time  DOUBLE NOT NULL,
  frame_id      INT UNSIGNED NOT NULL,
  vehicle_idx   TINYINT NULL,
  other_vehicle_idx TINYINT NULL,
  lap_number    SMALLINT NULL,
  event_type    CHAR(4) NOT NULL,
  event_details JSON NULL,
  KEY idx_session (session_uid, event_type),
  KEY idx_session_time (session_uid, session_time)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS car_damage (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  session_uid   BIGINT UNSIGNED NOT NULL,
  session_time  DOUBLE NOT NULL,
  frame_id      INT UNSIGNED NOT NULL,
  vehicle_idx   TINYINT UNSIGNED NOT NULL,
  tyre_damage_fl TINYINT UNSIGNED NOT NULL,
  tyre_damage_fr TINYINT UNSIGNED NOT NULL,
  tyre_damage_rl TINYINT UNSIGNED NOT NULL,
  tyre_damage_rr TINYINT UNSIGNED NOT NULL,
  front_wing_damage TINYINT UNSIGNED NOT NULL,
  rear_wing_damage  TINYINT UNSIGNED NOT NULL,
  floor_damage      TINYINT UNSIGNED NOT NULL,
  diffuser_damage   TINYINT UNSIGNED NOT NULL,
  sidepod_damage    TINYINT UNSIGNED NOT NULL,
  engine_damage     TINYINT UNSIGNED NOT NULL,
  gearbox_damage    TINYINT UNSIGNED NOT NULL,
  KEY idx_session_time (session_uid, session_time)
) ENGINE=InnoDB;

-- Slowly changing roster per session (upsert when Participants packet arrives)
CREATE TABLE IF NOT EXISTS participants (
  session_uid   BIGINT UNSIGNED NOT NULL,
  vehicle_idx   TINYINT UNSIGNED NOT NULL,
  driver_id     TINYINT UNSIGNED NOT NULL,
  name          VARCHAR(64) NOT NULL,
  team_id       TINYINT UNSIGNED NOT NULL,
  race_number   TINYINT UNSIGNED NOT NULL,
  nationality   TINYINT UNSIGNED NOT NULL,
  ai_controlled TINYINT UNSIGNED NOT NULL,
  updated_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (session_uid, vehicle_idx),
  KEY idx_session (session_uid)
) ENGINE=InnoDB;
