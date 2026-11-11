# Traffic assumptions

Classes: `clean_air` (gap ahead at least 2 s, or no car), `close_group` (cars both sides inside 1 s), `pit_train` (two or more cars inside 1.5 s ahead), `slower_traffic`, `different_lap`, `rival_in_pit`, `close_traffic`.

`bounded_delay_ms` is set only for `slower_traffic`. It is one lap of the pace gap, capped at 1.5 s. The cap is a hand-set heuristic, `delay_role = heuristic_not_calibrated`. It is not added to the strategy time.

A close gap with no evidence the car ahead is slower does not invent lost time. The class is then `close_traffic` and the delay is null.
