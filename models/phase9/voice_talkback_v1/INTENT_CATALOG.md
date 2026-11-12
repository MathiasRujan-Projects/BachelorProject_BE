# Intent catalog

Classification is a phrase table in `telemetry/voice_talkback/intents.py`. Intents are checked in the order below. Inside one intent, the longest phrase wins. Matching uses word boundaries, so "gearbox" is not a pit call.

There is no model that can emit a tool call or change strategy. An unknown sentence becomes `UNKNOWN_INTENT` and the reply is "Stand by. Say that again."

`RACE_CONTROL` is included because the existing radio already answers safety-car questions from the brief. It is not an operational pit call.

| Intent | Example phrases |
| --- | --- |
| `REPEAT_LAST_MESSAGE` | say that again, what did you say, come again, repeat |
| `UNDERCUT_OPPORTUNITY` | can we undercut, undercut |
| `OVERCUT_OPPORTUNITY` | what about an overcut, overcut |
| `PIT_REJOIN` | where would we rejoin, pit exit, rejoin |
| `PIT_WINDOW` | what's our pit window, when should I pit, pit window |
| `SHOULD_BOX` | should I box, box now, box this lap |
| `CURRENT_STRATEGY` | what's our strategy, what's the plan |
| `TYRE_LIFE` | how many laps can these tyres last, tyre life |
| `FUEL_STATUS` | how's my fuel, do I need to save fuel |
| `DAMAGE_STATUS` | any damage, how bad is the front wing, DRS |
| `WEATHER_STATUS` | what's the weather, rain |
| `RACE_CONTROL` | safety car, VSC, red flag |
| `GAP_AHEAD` | what's the gap ahead, how close is the car ahead |
| `GAP_BEHIND` | what's the gap behind, how close is the car behind |
| `CAR_AHEAD` | who's ahead, car ahead |
| `CAR_BEHIND` | who's behind me, car behind |
| `TYRE_STATUS` | how are my tyres, degradation |
| `RACE_LAPS_REMAINING` | how many laps remaining, laps to go |
| `CURRENT_POSITION` | what position am I, where am I |
| `UNKNOWN_INTENT` | anything that matched none of the phrases |

Tyre-life phrases are checked before "how many laps", so a tyre question is not answered with the race distance. Pit-window phrases are checked before "should I box", so "when should I pit?" asks for the window rather than a yes or no.

Weather questions are listed in `WEATHER_VOICE_INTENTS.md`. "What's the weather?" is the current condition. "What's the forecast?" is the forecast. A bare "weather" no longer swallows a forecast or a rain-timing question.
