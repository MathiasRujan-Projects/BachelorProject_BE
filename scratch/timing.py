import sys, time
sys.path.insert(0, '.')
sys.path.insert(0, 'scratch')
from harness import *  # noqa

w = World()
for track, lap in (('Monaco', 20), ('Jeddah', 15), ('Montreal', 25), ('Madrid', 20)):
    idx = next(i for i, r in enumerate(w.races) if r.track == track)
    race = w.races[idx]
    snaps = w.race_snaps(race.session_uid)
    (uid, vid), hist = next(iter(group_by_car(snaps).items()))
    hist = sorted(hist, key=lambda s: s.lap_number)
    total = session_total_laps(uid) or max(s.lap_number for s in hist)
    prior = w.prior_before(idx)
    cur = next(s for s in hist if s.lap_number == lap)
    t = time.time()
    r = simulate(cur, hist, prior, total_laps=total, pit_loss=w.pit_loss(idx))
    dt = time.time() - t
    print(track, 'lap', lap, 'total', total, 'n_plans', r.get('n_plans'), f'{dt:.2f}s', 'compounds', [c['compound_name'] for c in r.get('compounds_considered', [])])
# DB side timing
from telemetry.feature_builder import process_session_txn as uf
from telemetry.lap_builder import process_session_txn as ul
uid = w.races[-1].session_uid
t = time.time(); ul(uid); t1 = time.time() - t
t = time.time(); uf(uid); t2 = time.time() - t
t = time.time(); s = snapshots_from_db(uid); t3 = time.time() - t
print('refresh (lap_builder %.2fs, feature_builder %.2fs), snapshots_from_db(session) %.2fs, n=%d' % (t1, t2, t3, len(s)))
t = time.time(); s = snapshots_from_db(); print('snapshots_from_db(all) %.2fs n=%d' % (time.time() - t, len(s)))
