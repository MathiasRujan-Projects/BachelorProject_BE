# Recommended new F1 26 recordings for ns1 validation

These are collection targets, not a promise of statistical significance.

## Minimum to *run* the procedure

- 1 new F1 26 race (game_version F1 26, race session).
- At least one measured dry tyre stop (`pit_loss` status ok) with ≥4 clean laps on the next stint.
- Locked ns1 and phase5_v2 calibrations that already have a box threshold (fitted on development).

## Minimum to *interpret* the result

- **6** new measured dry transitions across **≥4** circuits.
- At least one compound-change stop and one same-compound stop if the weekend allows it.
- Full race distance (typical 50–70 laps) so a 1- or 2-stop plan is actually available.

## Preferred for stronger evidence

- **10–12** new races, about **12–16** dry transitions (similar size to the current 16-stint replay).
- **≥6** distinct circuits, preferably ones thin or absent in the pit-window replay:
  Austria, Catalunya, Silverstone, Spa, Baku, Singapore, Melbourne, Texas, Madrid.
- Compound coverage beyond C4: include C2 and C5; C1 if allocated. Do not expect C0/C6 unless the game issues them.
- Mix one-stop and two-stop weekends; avoid only sprint-length run-ins.

## Safety car / VSC / red flag

- Record those sessions; they are useful for the separate SC/red-flag modules.
- **Do not** fold SC/VSC in-laps into ns1 slope labels or the green pit-window judge.
- Evaluate green-flag ns1 validation and SC strategy as different tests.

## What not to do

- Do not re-record the exploratory matched set (Montreal, Monaco, Monza, Hungaroring, Zandvoort) as a substitute for unseen circuits.
- Do not retune ns1 coefficients after seeing the new races and then score the same races.
