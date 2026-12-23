import sys
sys.path.insert(0, '.')
sys.path.insert(0, 'scratch')
from harness import *  # noqa

w = World()
track = sys.argv[1] if len(sys.argv) > 1 else 'Jeddah'
laps = [int(x) for x in sys.argv[2].split(',')] if len(sys.argv) > 2 else [15, 17, 19, 21, 23]
idx = next(i for i, r in enumerate(w.races) if r.track == track)
race = w.races[idx]
snaps = w.race_snaps(race.session_uid)
(uid, vid), hist = next(iter(group_by_car(snaps).items()))
hist = sorted(hist, key=lambda s: s.lap_number)
total = session_total_laps(uid) or max(s.lap_number for s in hist)
prior = w.prior_before(idx)
pl = w.pit_loss(idx)
print(track, 'total', total, 'actual stops', actual_stops(hist), 'pit loss', pl['pit_loss_ms'], pl['source'])
by = {s.lap_number: s for s in hist}
for L in laps:
    cur = by[L]
    from telemetry.strategy_model import build_state
    seen = [s for s in hist if s.lap_number <= L]
    st = build_state(cur, seen, prior)
    if st is None:
        print(L, 'no state')
        continue
    used = {int(s.compound_at_start) for s in seen if s.compound_at_start is not None}
    comps = default_compounds(cur.compound_at_start)
    plans = enumerate_plans(st, prior, total_laps=total, current_compound=cur.compound_at_start, used_compounds=used,
                            compounds=comps, pit_loss_ms=pl['pit_loss_ms'])
    print(f"--- L{L} age={st.tyre_age_at_start} slope={st.slope_ms_per_lap:.0f} (prior {st.slope_prior_ms:.0f}, obs {st.slope_observed_ms}) wear={st.wear_end_pct} rate={st.wear_rate_pct:.2f} compounds={comps}")
    seen_k = set()
    n = 0
    for p in plans:
        key = (len(p.stops), tuple(c for _, c in p.stops), p.stops[0][0] if p.stops else None)
        if key in seen_k:
            continue
        seen_k.add(key)
        print(f"   {p.total_ms/1000:9.2f}s  {p.stops}  laps={p.laps_ms/1000:.1f} pit={p.pit_ms/1000:.1f} cliff={p.cliff_ms/1000:.1f} wear_end={p.stint_wear_end}")
        n += 1
        if n >= 8:
            break
