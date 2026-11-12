# Telemetry query mapping

Every spoken number comes from one labelled source. A missing or stale source produces a short refusal. Phase 5 is the only pit authority. Phase 8 is described as a shadow estimate.

A decision written after completed lap L is a pit entry at the end of lap L+1. Talkback says that lap number. It does not say "box now" for lap L, and it does not add one more lap.

The Phase 5 call is current only when the brief timestamp is inside `TALKBACK_DECISION_STALE_S` (180 s), the session matches, and the live lap is not already past the brief's live lap. A call that fails those checks is "The last strategy call is not current."

| Intent | Source | Freshness | Spoken when the data is good | Spoken when it is not |
| --- | --- | --- | --- | --- |
| `TYRE_STATUS` | Live tyre wear, plus the brief wear delta | Latest UDP snapshot | "Tyres look stable..." or "Tyre wear is manageable." | "No tyre figure yet." |
| `TYRE_LIFE` | Phase 5 `forecast.tyre_laps_to_cliff` | Brief must be current and `forecast.available` | "Estimated life is another 8 laps." | "No tyre-life estimate from the model." |
| `FUEL_STATUS` | Live `fuel.remaining_laps` if it is above zero, otherwise the Phase 5 fuel margin | Zero tank and zero laps are treated as restricted, not as an empty tank | "Fuel is on target." or "Fuel forecast is on target." | "No reliable fuel figure." |
| `GAP_AHEAD` / `GAP_BEHIND` | Player or following car `delta_source = observed_udp` | Progress sample within 5 s, same lap | "Gap ahead, six tenths." | "Stand by. No reliable gap available." |
| `CAR_AHEAD` / `CAR_BEHIND` | Same cars, name only from the participant packet | Same as the gap | "Norris is ahead, P1." or "The car ahead is P1." | No invented name |
| `CURRENT_POSITION` | Observed UDP position | Same 5 s window | "P5." | Brief position is labelled "as of the last completed lap." Otherwise "No reliable position." |
| `PIT_WINDOW` | Phase 5 `strategy.pit_window` | Decision must be current | "Current pit window opens on lap 24." or the lap range | "No current pit window." |
| `SHOULD_BOX` | Phase 5 `action` only | Decision must be current | "Box at the end of lap 24." or "Stay out." | Stale call, or "No current call. Stand by." |
| `CURRENT_STRATEGY` | Phase 5 plan and action | Decision must be current | "Stay out. Plan is ..." | "No current strategy call." |
| `UNDERCUT_OPPORTUNITY` / `OVERCUT_OPPORTUNITY` | Latest Phase 8.4 row for this session | Same session, not more than one lap behind the brief | "Undercut looks possible on the shadow model. It is not a pit call." | "Not enough data for a reliable undercut call." |
| `PIT_REJOIN` | Phase 8.3 row in the same file | Same session rule | "Estimated pit exit is P9." | "Not enough data for a rejoin estimate." |
| `RACE_LAPS_REMAINING` | Live lap and session total laps | Live lap preferred | "48 laps remaining." Remaining is `total - live lap + 1` | "No lap count available." |
| `DAMAGE_STATUS` | `car_damage` percentages that are greater than zero | Latest damage snapshot | "Front wing 12 percent." | "No damage reported." This reply never boxes |
| `WEATHER_STATUS` | Session weather code, track temperature, forecast rain percentage | Latest session packet | "Clear. Track 28 degrees." | "No weather figure." |
| `RACE_CONTROL` | Brief track phase, otherwise the UDP safety-car status | Whichever of those is present | "Safety car is out." | "No safety car or flag called." |
| `REPEAT_LAST_MESSAGE` | Last talkback line that was actually played | This session only | The previous line | "Nothing to repeat." |

## Gaps

`estimated_from_distance` is never spoken as a time. A car on a different lap is not given a gap. If the driver is P1 on a fresh observed sample, the answer is "You are leading. No car ahead."

## Shadow

An undercut or overcut line always says it is a shadow estimate and that it is not a pit call. High rejoin traffic (`pit_train`, `close_group`, `close_traffic`, `slower_traffic`) is "Undercut looks marginal. Traffic risk is high."

A rejoin whose pit-loss reliability is `fallback`, or whose evidence quality is `measured_gaps_fallback_pit_loss`, is spoken as an estimate. Mexico uses that fallback. The line says the place is not verified.

A shadow file from another session UID is ignored. A missing file is "not enough data", not a guess.

## No-stop races

When the Phase 5 strategy says `call_reason = no_stop` or the plan is "no stop", both "Should I box?" and the pit window say "No stop needed. Stay out."
