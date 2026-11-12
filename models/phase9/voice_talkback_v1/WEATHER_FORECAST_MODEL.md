# Weather forecast model

`telemetry/weather_snapshot.py` reads the session packet fields the parser already produced.

A sample is kept when:

- its session type matches the current session, or is 0
- `m_timeOffset` is between 0 and 120 minutes
- the weather code is 0 through 5
- rain percentage, when present, is 0 through 100
- temperatures, when present, are between -20 and 80 °C

Codes: 0 clear, 1 light cloud, 2 overcast, 3 light rain, 4 heavy rain, 5 storm. Codes 3–5 are the only ones marked wet. That matches the existing `WET_WEATHER` set in the strategy simulator.

Freshness uses the game session clock. The state stamps `weather_session_time` when a session packet arrives. The snapshot is fresh when that stamp is within 30 seconds of `session_time`. Older than that is stale. If either clock is missing, the status is `unclocked` and the shadow strategy abstains.

A new session or a flashback clears the forecast, the current temperatures, and the stamp when the packet that changed the session is not itself a session packet. The next session packet fills them again.

The shadow evaluator in `telemetry/weather_strategy_shadow.py` does not choose a pit call. It only compares the forecast offset with the Phase 5 pit lap when a lap time is known. Five minutes is the coarse band, because the game's offset is not a measured start time. A rain percentage on a still-dry condition does not become a wet crossover. Current wet weather is reported as already wet, with crossover grip marked not measured.
