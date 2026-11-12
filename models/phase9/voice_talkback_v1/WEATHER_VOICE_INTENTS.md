# Weather voice intents

These sit on the existing talkback classifier. A sentence that matches none of them still gets "Stand by. Say that again."

| Intent | Example | Grounding |
| --- | --- | --- |
| `CURRENT_WEATHER` | "What's the weather?" | Current condition and track temperature |
| `WEATHER_FORECAST` | "What's the forecast?" | First relevant sample, or the first wet sample |
| `RAIN_ETA` | "When is the rain coming?" | Earliest wet sample, spoken as "around N minutes" |
| `RAIN_PROBABILITY` | "What's the chance of rain?" | The game's rain percentage, with that caveat in the sentence |
| `TRACK_TEMPERATURE` | "What's the track temperature?" | Current track temperature only |
| `AIR_TEMPERATURE` | "What's the air temperature?" | Current air temperature only |
| `RAIN_BEFORE_PIT` | "Will it rain before our pit stop?" | Shadow comparison with the Phase 5 window |
| `WEATHER_STRATEGY` | "Should we wait for the rain?" | Shadow label, always "not a pit call" |
| `NEXT_COMPOUND` | "What tyres should we use next?" | Phase 5 `recommended_tyre` only |
| `MFD_STATUS` | "Is the pit stop confirmed?" | Always says the MFD cannot be verified |

Example, from the fixture in `tests/test_weather.py` (not a real race):

"Light rain forecast around 15 minutes. The forecast shows 40 percent rain. The game marks the forecast as approximate."

Missing or stale forecast: "Forecast is unavailable. Stand by."

A 40 in `m_rainPercentage` is spoken as the game's figure. The sentence does not call it a measured probability.
