"""Window-based call rules on the stored replay."""
import json
import statistics
import sys

sys.path.insert(0, '.')
from telemetry import pit_window as pw

d = json.load(open('models/phase6/pit_window/replay_off.json'))
cal = pw.load_active()


def curve(c):
    return {(k if k == 'none' else int(k)): v for k, v in c.items()}


def ref_judge(st):
    for l in st['laps']:
        if l['tyre_age'] >= 5:
            return curve(l['judge'])
    return curve(st['laps'][-1]['judge'])


def window_of(c, T):
    dec = pw.decide(c, 0, T, cal)  # window independent of lap, call ignored
    return dec.get('window'), dec.get('target_lap'), dec.get('best_is_no_stop')


def rule_win_end(c, L, T, hist):
    w, tgt, nostop = window_of(c, T)
    if w is None:
        return False
    return (L + 1) >= w['last_lap']


def rule_win_center(c, L, T, hist):
    w, tgt, nostop = window_of(c, T)
    if w is None:
        return False
    return (L + 1) >= (w['first_lap'] + w['last_lap']) / 2


def rule_win_start(c, L, T, hist):
    w, tgt, nostop = window_of(c, T)
    if w is None:
        return False
    return (L + 1) >= w['first_lap']


def rule_win_end_minus(k):
    def r(c, L, T, hist):
        w, tgt, nostop = window_of(c, T)
        if w is None:
            return False
        return (L + 1) >= w['last_lap'] - k
    return r


def rule_old(c, L, T, hist):
    return min(c, key=c.get) == L + 1


RULES = {
    'old': rule_old,
    'win_start': rule_win_start,
    'win_center': rule_win_center,
    'win_end-2': rule_win_end_minus(2),
    'win_end': rule_win_end,
}
res = {k: [] for k in RULES}
wid = []
for r in d['races']:
    T = r['total_laps']
    for st in r['stints']:
        P = st['in_lap']
        jc = ref_judge(st)
        jbest = min(jc, key=jc.get)
        row = [r['track'][:10], P, jbest]
        for name, rule in RULES.items():
            call = None
            for l in st['laps']:
                c = curve(l['base'])
                if rule(c, l['lap'], T, None):
                    call = l['lap'] + 1
                    break
            eff = call if call is not None else P
            reg = (jc[eff] - min(jc.values())) / 1000.0 if eff in jc else None
            res[name].append((eff - P, reg, call is None, eff - (jbest if jbest != 'none' else T)))
            row.append(call)
        # window width at the ref lap
        for l in st['laps']:
            if l['tyre_age'] >= 5:
                w, _, _ = window_of(curve(l['base']), T)
                wid.append(None if w is None else w['last_lap'] - w['first_lap'] + 1)
                break
        print(row)
print()
print('window widths at age>=5:', wid)
print(f"{'rule':12s} {'med(call-drv)':>14s} {'mean|c-d|':>10s} {'med(c-judge)':>13s} {'sum regret':>11s} {'nocall':>7s}")
for name, rows in res.items():
    dd = [x[0] for x in rows]
    rg = [x[1] for x in rows if x[1] is not None]
    jj = [x[3] for x in rows]
    print(f"{name:12s} {statistics.median(dd):14.1f} {statistics.mean(abs(x) for x in dd):10.1f} {statistics.median(jj):13.1f} {sum(rg):11.1f} {sum(1 for x in rows if x[2]):7d}")
