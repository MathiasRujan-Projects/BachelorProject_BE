# Weather validation

`tests/test_weather.py` builds session packets to the 2026 layout. Those packets are fixtures, not recordings from the Mexican Grand Prix.

| Case | Result in the fixture |
| --- | --- |
| Clear sample, rain percentage 0 | shadow `continue_dry_strategy` |
| Light rain, 40 percent, 15 minutes, before a stop 10 laps away | shadow `extend_stint_for_weather`, crossover uncertain, Phase 5 action left as given |
| Heavy rain after the planned stop | `wet_sample_after_planned_stop` |
| 40 percent rain while the condition is still overcast | `monitor_weather`, not a wet crossover |
| No forecast samples | "Forecast is unavailable. Stand by." |
| New session UID without a session packet | previous forecast and temperatures dropped |
| BOX with `recommended_tyre` mediums | sentence names Mediums and the MFD |
| BOX with only a C3 code | generic MFD check, the word mediums is not invented |
| "Is the pit stop confirmed?" | the engineer says it cannot verify the MFD |

Phase 5 `decide` is not called. The shadow result stores the action it was given and does not emit BOX.
