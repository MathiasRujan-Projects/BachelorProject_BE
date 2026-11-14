# D18 Conceptual domain model (UML class diagram)

- **Placement:** Project Report §3.2, **Fig 3.2**. Final, set by the Report Writer 2026-11-14. Covers the VIA IT-BPR2 "domain model / object analysis" objective (`/workspace/pm/via-official/web/Software_Engineering_2024-26-08-2024.txt`, Appendix 2).
- **Files:** `src/D18_domain_model.puml` → `export/png/D18_domain_model.png` (150 dpi), `export/svg/D18_domain_model.svg`
- **Style:** Plant & Go Fig 3.3.1 (yellow classes, orange «actor», green notes, verb labels with ▶). Conceptual level: methods hidden, 2–4 key attributes per class.
- **Status labels:** DriverProposal = «AT» "Automated-tested (PR #40, not yet integrated)", dashed border. Every other class: status per PM. No live-validated label is used.
- **Time:** ≈ 25 min agent time (evidence reads 10, drawing and two renders 10, notes 5). Well under the 3 h cap.

## Classes and attributes (BE @287f2131c477 unless noted)
| Class | Attributes → code field | Evidence |
|---|---|---|
| Driver «actor» | – | `use_cases.md` actor "Driver (Mathias)"; player car = `player_car_index` (`live_race_engineer --vehicle-idx` help text) |
| DriverProfile | profile_id, archetype, n_races | `driver_dna.py` l.159 (`profile["profile_id"]`, `profile["archetype"]["primary"]`, `profile["n_races"]`); also read by PR #40 `model_facts._apply_profile` |
| Track | track_id, name, length_m | writer columns `track (track_id PK, name, slug, length_m)`, `ON CONFLICT (track_id)` (RW F3 from `pg_sink.py`) |
| Session | session_uid, session_type, total_laps | `session` writer columns (RW F3: `session_uid`, `session_type`, `total_laps_configured`); `LapSnapshot.session_uid`; `strategy_sim.simulate(session_type=…, total_laps=…)` |
| Participant | vehicle_idx, role (player / opponent) | `session_participant` (player only) vs `opponent_participant` (both keyed `session_uid, vehicle_idx`; audit §2 packet 4); `LapSnapshot.vehicle_idx`. *role is a conceptual merge of the two tables* |
| Lap | lap_number, lap_time_ms, pit_this_lap, end_position | `race_state.LapSnapshot` fields; `lap` table `UNIQUE (session_uid, vehicle_idx, lap_number)` (RW F3) |
| Stint | stint_id, compound, tyre_age_at_start | `LapSnapshot.stint_id`, `compound_at_start`, `tyre_age_at_start`, `lap_in_stint`; `opponent_stint` (`stint_idx`) |
| TyreState | session_time, tyre_wear (per wheel), tyre_age_laps | `tyre_state` writer columns (`session_time`, `tyre_wear_fl`, `tyre_age_laps`, `tyre_compound_actual`; RW F3). Per-wheel set fl/fr/rl/rr from `engineer_v2/context.py` `_WEAR_KEYS` (PR #40) and audit §2 packet 6 |
| CarDamage | session_time, front_wing_damage | `car_damage` writer columns (RW F3); `strategy_sim.Damage.front_wing_pct`; `InLapPulser` reads `car_damage` |
| TyreSet | set_idx, compound, wear_pct, available | `pit_context.TyreSet` dataclass (`set_idx, compound, wear_pct, available, fitted, …`) |
| RaceEvent | kind, phase, lap | `track_status.TrackEvent(kind, phase, lap, session_time)`; kinds `sc_deployed, vsc_deployed, sc_ending, restart, red_flag`; persisted events in `session_event (event_type, lap_number)` |
| StrategyPlan | stops (lap + compound), total_ms, repair_front_wing | `strategy_sim.Plan` (`stops: list[(lap, compound)]`, `total_ms`, `repair_front_wing`) |
| PitWindowDecision | call, reason, window (first..last lap), target_lap | `pit_window.decide` output (`call`, `reason`, `window.first_lap/last_lap`, `target_lap`) |
| EngineerDecision | action, reason, confidence, box_source | `decision_engine.decide` return dict |
| RadioMessage | event_id, kind, priority, playback | `live_message_feed.publish_live_message` entry (l.117–153: `kind`, `text`, `playback`, `priority`, `event_id`, `lap_number`) |
| DriverProposal «AT» | requested_lap, compound, delta_s, adopted_by_strategy = false | PR #40 @2e816d4 `engineer_v2/proposals.confirm_pending` record; `memory.ConfirmedProposal` (`adopted_by_strategy: bool = False`) |

## Associations
| Association (multiplicity) | Evidence |
|---|---|
| Track 1 — 0..* Session (hosts) | `session.track_id` logical FK (RW F3, "writer checks existence") |
| Session 1 ◆ 1..* Participant | participant tables keyed by `session_uid` |
| Session 1 ◆ 0..* RaceEvent | `session_event` keyed by `session_uid`; `TrackStatusWatcher` resets per session |
| Participant 1 ◆ 0..* Lap | `lap` key `(session_uid, vehicle_idx, lap_number)` |
| Participant 1 ◆ 1..* Stint; Stint 1 ◇ 1..* Lap | `LapSnapshot.stint_id`, `lap_in_stint`; `race_state` "Race stint" docstring |
| Participant 1 — 0..* TyreState / CarDamage (samples) | hypertables keyed `(session_uid, session_time, vehicle_idx)` (RW F3); player only (audit §2 packets 6, 10) |
| Participant 1 — 0..* TyreSet | `tyre_set` keyed by `session_uid, vehicle_idx` (`pit_context.TYRE_SET_SQL`) |
| Lap 1 — 0..1 PitWindowDecision | `simulate` / `decide` run at the end of completed lap L; skipped laps get no decision (`tick` docstring) |
| PitWindowDecision 1 — 1..* StrategyPlan (compares) | `pit_window.decide(pit_window.cost_curve(plans), …)` in `simulate`; no plans → no decision |
| StrategyPlan 0..* — 0..* TyreSet (fits) | `tyre_choice(code, compounds, pit_context)` and `set_wear` in `enumerate_plans`; `PitContext.spare_sets` |
| Lap 1 — 0..1 EngineerDecision | `process_completed_lap` → `decide(...)`; `_decided` set per lap key |
| EngineerDecision 0..* — 0..1 PitWindowDecision | `decide(strategy=brief_strategy(sim))`; `box_source = phase5_strategy_sim` |
| EngineerDecision 0..1 — 0..* RadioMessage | `radio_from_completed` → `publish_radio(kind="lap_radio")` |
| RaceEvent 0..1 — 0..* RadioMessage | `react_to_track_events` / `radio_from_track` (live_race_engineer l.855–868) |
| Driver 1 — 0..* RadioMessage (hears) | race-control page plays feed rows (FE `race-radio.js`; RW F5) |
| Driver 1 — 1 Participant (is player) | `player_car_index` |
| Driver 1 — 0..1 DriverProfile | single-user Phase 7 profile (`driver_dna.py`, `/api/profile`) |
| Driver 1 — 0..* DriverProposal; DriverProposal 0..* — 0..1 EngineerDecision (compared with published) | PR #40 `proposals.py` (`published_action`, `evaluate_proposal`); docstring "does not write brief action" |

## Dropped / merged / not traceable
- **No candidate entity was dropped.** All 15 are traced.
- **Merged:** player and opponent participants into one `Participant` with a conceptual `role` (two tables in code). RaceEvent merges the live `TrackEvent` and the persisted `session_event` (persisted event codes such as FTLP/OVTK are not shown as attributes).
- **Attributes left out because not confirmed at the baseline:** DriverProfile `radio_style` (`load_preferences` is imported by PR #40 `model_facts` but I could not read it in the truncated `driver_dna.py`); DriverProposal `kind`/`two_stop`/`extend` (kept out for size).
- **Partially independent:** Track/Session/TyreState/CarDamage column names rely on the Report Writer's reading of writer `INSERT … ON CONFLICT` code (RW F3), because the connector truncated `pg_sink.py` for me. The DDL is not in the repo (types and FKs unverified).
- **Not modelled (out of conceptual scope):** CarSetup, opponent results, session conditions/weather, ML models (Phase 4/5 priors), Phase 8 shadow outputs, Phase 10 pre-race plans (pending Q13).

## Round 4 — column names now verified from full `pg_sink.py` @7e631d3 (Dev Lead read + Grok)

| Element | Writer evidence |
|---|---|
| Track: track_id, name, length_m | `INSERT INTO track (track_id, name, slug, length_m)` L420–423, `ON CONFLICT (track_id)` L422 |
| Session: session_uid, session_type, total_laps | `INSERT INTO session (session_uid, track_id, session_type, total_laps_configured, …)` L468–499, `ON CONFLICT (session_uid)` L490; flush meta L808–818, L843–856, L1278–1295 |
| TyreState: session_time, tyre_wear per wheel, tyre_age_laps | `_TYRE_STATE_COLS` L84ff (`tyre_wear_fl/fr/rl/rr`, `tyre_age_laps`, `tyre_compound_actual`); `tyre_data → tyre_state` L57–67 |
| CarDamage: session_time, front_wing_damage | `_CAR_DAMAGE_COLS` L176ff, `INSERT INTO car_damage` L391–395 |
| Participant (player) also backs `driver` / `team` catalog | L429–439, L858–879 |

The "Partially independent (RW F3)" caveat above is superseded: column names are now verified from writer code. DDL is still not in the repo, so types and FKs remain unverified. No diagram change needed.


Verified by Dev Lead 2026-11-14

## Round 5 — readability pass (no fact changes)

Fonts 15–16 px, tighter node/rank spacing, legend wrapped. Graphviz dot. Prints at 16 × 22.6 cm, smallest text ≈ 6.6 pt.
