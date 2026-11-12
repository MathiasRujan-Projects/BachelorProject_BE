# Weather strategy shadow

Schema `weather_aware_strategy_v1`. Mode is always `shadow`. The Phase 5 action is copied onto the result and is not replaced.

| Situation | Shadow label | Crossover |
| --- | --- | --- |
| No rain percentage and no wet sample | `continue_dry_strategy` | not measured |
| Rain percentage while the condition is still dry | `monitor_weather` | uncertain |
| Wet sample more than five minutes before the planned stop, and a lap time exists | `extend_stint_for_weather` | uncertain |
| Wet sample more than five minutes after the planned stop | `continue_dry_strategy` | not measured |
| Wet sample within five minutes of the stop | `monitor_weather` | uncertain |
| Current conditions already wet | `monitor_weather` | uncertain |
| Stale clock, missing clock, or no pit time | `insufficient_evidence` | not measured |

`consider_intermediates` and `consider_full_wets` are reserved and are not emitted. The UDP stream has no measurement that intermediates are faster than the fitted slick, so the shadow abstains instead of naming a wet compound as the plan.

The result does not call the decision engine and does not publish a radio clip. Talkback may quote it only with the words "not a pit call" or "Phase 5 is unchanged."
