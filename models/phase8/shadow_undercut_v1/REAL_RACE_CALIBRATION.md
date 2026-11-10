# Real-race calibration

Read-only scan of the five races that already have opponent laps. No rows were updated.

| Race | Laps stored | Safety car | Compounds on clean laps | Notes |
|---|---|---|---|---|
| Madrid | 57 / 57 | full SC and a trace of VSC | C5, C4, C3 | Interrupted |
| Baku | 51 / 51 | long full SC (8 SCAR) | C4, C3 | Interrupted |
| **Singapore** | **62 / 62** | **none** | **C5, C4, C3** | **Selected** |
| Texas | 56 / 56 | none | C4, C3 only | Clean, but no C5 |
| Austria | 35 of 36 | SC, formation, red flag | C5, C4, C3 | Incomplete |

Singapore session `-4194572955582415123`, track id 12. A read-only re-check reproduced: player laps 62, opponent cars 21, opponent rows 1274 (1274 lap times, 1273 compounds), safety-car status only 0 (12107 rows), no SCAR and no red flag. Clean-lap compound medians: C5 96298.5 ms, C4 97206 ms, C3 97481.5 ms. Within-stint slope, 46 stints: median 37.54 ms per lap. Non-pit field median 97303.5 ms. Player median 96632 ms, which is 671.5 ms faster. Car medians span −737 to +524.5 ms around that field. The sim rounds these to 97304 ms, −908 ms, +276 ms, and 37.5 ms/lap.

## What was measured

- Dry race, full distance, no safety car, no red flag.
- Level of lap time, spread of car pace, a single degradation slope, and the descriptive C5/C4/C3 medians (C5 −908 ms and C3 +276 ms versus C4). Those compound gaps are confounded with which cars ran them.

## What was not measured

- Singapore pit loss. The frozen Phase 6 fit does not include this race. The sim uses the **pooled** pit loss from other circuits, **20855 ms**.
- Fuel load and burn. The sim uses 100 kg at the start and 1.4 kg per lap. The 30 ms/kg fuel term is the project constant, not a new fit.
- Lap-to-lap correlation. Noise is AR(1) with sigma 250 ms and rho 0.35. That is an assumption.
- The base lap subtracts 10 laps of degradation and 50 kg of fuel from the measured median so those terms are not added twice. That base is not a measured zero-fuel lap.
- Individual real driver names are not copied. The 21 opponent offsets are evenly spaced across the measured range and shuffled by the seed.
