# Weather UDP audit

Specification used by this decoder: F1 26 `PacketSessionData`, 926 bytes, packet format 2026. The layout is the one already in `telemetry/parser.py` (`SESSION_2026_*`). It is not the F1 24 session packet. Current weather and the forecast array are decoded. The forecast is live-only.

`m_rainPercentage` is the game's forecast byte from 0 to 100. This project does not treat it as a measured probability that rain begins at that minute. `m_timeOffset` is stored as `time_offset_min` and spoken as "around N minutes". `m_forecastAccuracy` is 0 (game marks exact) or 1 (game marks approximate).

The rows below were checked against the parser, `TelemetryState`, `GET /telemetry`, `parsed_to_pg_rows`, Phase 5 (`strategy_sim` reads the current weather code only), and Phase 9 talkback.

| Field | Packet | Parsed | Live state | API | Stored | Phase 5 | Talkback | Work done here |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `m_weather` | Session | yes | `session_data.weather` | yes, inside `/telemetry` | `session_condition.weather` | yes, wet/dry compound rule | yes | named in the weather snapshot |
| `m_trackTemperature` | Session | yes | `session_data.track_temperature` | yes | `session_condition` | read on the lap state, not as a forecast | yes | snapshot |
| `m_airTemperature` | Session | yes | `session_data.air_temperature` | yes | `session_condition` | same as track temp | yes | snapshot |
| `m_numWeatherForecastSamples` | Session | yes, capped at 64 | via the sample list | yes | no | no | yes | existing cap kept |
| `m_weatherForecastSamples` | Session | yes | `session.weather_forecast` | yes | **no** | no | yes | snapshot, session reset |
| sample `m_sessionType` | forecast | yes | yes | yes | no | no | yes | samples for another session type are dropped |
| sample `m_timeOffset` | forecast | yes | `time_offset_min` | yes | no | no | yes | spoken as an offset, not an exact onset |
| sample `m_weather` | forecast | yes | yes | yes | no | no | yes | 0–5 named; other codes dropped |
| sample temps and change bytes | forecast | yes | yes | yes | no | no | used for the snapshot | out-of-range temps dropped |
| sample `m_rainPercentage` | forecast | yes | yes | yes | no | no | yes | 0–100 kept; not called a probability |
| `m_forecastAccuracy` | Session | yes | `session.forecast_accuracy` | yes | no | no | yes | 0/1 labelled, anything else "not set" |

No second weather decoder was added. A new session UID or a flashback drops the previous forecast until the next session packet arrives. Historical forecast rows were not found in the schema: `session_condition` stores the current weather and temperatures only.

Fixtures in `tests/test_weather.py` are built to this layout. They are not captures from a running game.
