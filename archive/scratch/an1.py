import json, sys
sys.path.insert(0, '.')
from telemetry import pit_window as pw

d = json.load(open('models/phase6/pit_window/replay_off.json'))
cal = pw.load_active()


def curve(c):
    return {(k if k == 'none' else int(k)): v for k, v in c.items()}


rows = []
for r in d['races']:
    for st in r['stints']:
        P = st['in_lap']
        T = r['total_laps']
        seq = []
        old_call = None
        new_call = None
        for l in st['laps']:
            L = l['lap']
            c = curve(l['base'])
            best = min(c, key=c.get)
            seq.append((L, best))
            if old_call is None and best == L + 1:
                old_call = L + 1
            dec = pw.decide(c, L, T, cal)
            if new_call is None and dec['call'] == 'BOX':
                new_call = L + 1
        j = None
        for l in st['laps']:
            if l['tyre_age'] >= 5:
                jc = curve(l['judge'])
                j = min(jc, key=jc.get)
                break
        rows.append((r['track'], P, st['driver_stops'], old_call, new_call, j, seq))
for t, P, ds, o, n, j, seq in rows:
    print(f"{t:18s} inlap={P:3d} old_call={o} v1_call={n} judge_best@age5={j}  p* path: {[(L, b) for L, b in seq][::2]}")
