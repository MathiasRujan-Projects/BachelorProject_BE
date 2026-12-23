"""Compare call rules on the stored replay (base curves = engineer, judge = observed tyre behaviour)."""
import json
import statistics
import sys

sys.path.insert(0, '.')
from telemetry import pit_window as pw

d = json.load(open('models/phase6/pit_window/replay_off.json'))
cal = pw.load_active()


def curve(c):
    return {(k if k == 'none' else int(k)): v for k, v in c.items()}


def stints():
    for r in d['races']:
        for st in r['stints']:
            yield r, st


def ref_judge(st):
    for l in st['laps']:
        if l['tyre_age'] >= 5:
            return curve(l['judge'])
    return curve(st['laps'][-1]['judge'])


def regret(jc, p, fallback):
    best = min(jc.values())
    key = p if p in jc else fallback
    if key not in jc:
        return None
    return (jc[key] - best) / 1000.0


def rule_old(l, hist, T):
    c = curve(l['base'])
    return min(c, key=c.get) == l['lap'] + 1


def rule_v1(l, hist, T):
    return pw.decide(curve(l['base']), l['lap'], T, cal)['call'] == 'BOX'


def make_smooth(k, need):
    def rule(l, hist, T):
        # hist: list of p* (absolute lap, 'none'->T+1) for laps up to and including this one
        vals = [T + 1 if v == 'none' else v for v in hist[-k:]]
        if len(vals) < need:
            return False
        return statistics.median(vals) <= l['lap'] + 1
    return rule


RULES = {
    'old(argmin==L+1)': rule_old,
    'v1 isotonic (active)': rule_v1,
    'median5<=L+1': make_smooth(5, 3),
    'median3<=L+1': make_smooth(3, 2),
    'median7<=L+1': make_smooth(7, 4),
}

res = {k: [] for k in RULES}
print(f"{'track':16s} {'in_lap':>6s} {'judge*':>6s} " + ' '.join(f'{k[:14]:>14s}' for k in RULES))
for r, st in stints():
    T = r['total_laps']
    P = st['in_lap']
    jc = ref_judge(st)
    jbest = min(jc, key=jc.get)
    calls = {}
    for name, rule in RULES.items():
        hist = []
        call = None
        for l in st['laps']:
            c = curve(l['base'])
            hist.append(min(c, key=c.get))
            if rule(l, hist, T):
                call = l['lap'] + 1
                break
        eff = call if call is not None else P
        calls[name] = (call, eff)
        rg = regret(jc, eff, P)
        res[name].append((eff - P, eff - (jbest if jbest != 'none' else T), rg, call is None))
    print(f"{r['track'][:16]:16s} {P:6d} {str(jbest):>6s} " + ' '.join(f"{str(calls[k][0]):>14s}" for k in RULES))

print()
print(f"{'rule':24s} {'med(call-driver)':>16s} {'mean|call-driver|':>18s} {'med(call-judge*)':>17s} {'sum regret s':>13s} {'median regret':>14s} {'n_nocall':>8s}")
for name, rows in res.items():
    dd = [x[0] for x in rows]
    jj = [x[1] for x in rows if isinstance(x[1], int)]
    rg = [x[2] for x in rows if x[2] is not None]
    print(f"{name:24s} {statistics.median(dd):16.1f} {statistics.mean(abs(x) for x in dd):18.1f} {statistics.median(jj):17.1f} {sum(rg):13.1f} {statistics.median(rg):14.2f} {sum(1 for x in rows if x[3]):8d}")
print('driver in-lap regret under judge ref: sum', round(sum(regret(ref_judge(st), st['in_lap'], st['in_lap']) or 0 for _, st in stints()), 1))
