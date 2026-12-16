"""Can order flow, volume and time predict the PM US price a few seconds ahead by more than a taker pays?
DESIGN2, simulation, walk-forward by day (fit on earlier days only). Target: book mid H seconds
later minus mid now, in cents. Features: flowfeat.py and features.py terms, converted to cents
(x 100 x normal density at the current price). Cost of acting: (ask - mid) + fee at the ask.
"""
import sys, pickle, math
import numpy as np
from scipy.stats import norm
S = '/tmp/claude-0/s/731705863877/scratchpad/'
f, m = pickle.load(open(S + 'takerfeat-design2.pkl', 'rb')); z = dict(np.load(S + 'model/feat-design2.npz')); x = dict(np.load(S + 'model/flow-design2.npz'))
NAMES = ['bofi1', 'bofi5', 'bofi30', 'bofi120', 'sv5', 'br1', 'br5', 'br30', 'br120', 'hofi5', 'hofi30', 'hlead5', 'cbr5', 'bdev', 'gap', 'mom60', 'mom300', 'flow10', 'flow60', 'dm30', 'imb']
n = len(f['t']); mid = f['mid']; wi = f['wi']; day = x['day'].astype(int); blk = z['blk']
base = f['valid'] & x['ok'] & np.isfinite(z['zF']) & (mid >= 5) & (mid <= 95) & (f['tte'] >= 70)
dens = 100.0 * norm.pdf(z['zM']); X = np.column_stack([np.nan_to_num((z[k] if k in z else x[k]) * dens) for k in NAMES])
cost = (f['ba'] - mid) + 6.95 * (f['ba'] / 100) * (1 - f['ba'] / 100)
days = sorted(set(day[base]))
print(f'DESIGN2, SIMULATION. rows {int(base.sum())} (every second, 70 s or more left, mid 5-95). Median cost to take: {np.median(cost[base]):.2f}c')
for H in (2, 5, 30, 60):
    tgt = np.full(n, np.nan); tgt[:-H] = np.where(wi[H:] == wi[:-H], mid[H:] - mid[:-H], np.nan)
    ok = base & np.isfinite(tgt); pred = np.full(n, np.nan); sub = ok & (f['t'] // 10**9 % 2 == 0)
    for d_ in days[1:]:
        trn = sub & (day < d_); tst = ok & (day == d_); A = X[trn]; sd = A.std(0); sd[sd == 0] = 1
        b = np.linalg.solve((A / sd).T @ (A / sd) + 50.0 * np.eye(A.shape[1]), (A / sd).T @ tgt[trn]); pred[tst] = (X[tst] / sd) @ b
    te = ok & np.isfinite(pred); r = np.corrcoef(pred[te], tgt[te])[0, 1]
    print(f'\nhorizon {H:>2d} s: test rows {int(te.sum())}; out-of-sample correlation {r:+.3f}; sd of the real move {tgt[te].std():.2f}c, sd of the prediction {pred[te].std():.2f}c')
    print(f"  {'strongest predictions':>22s} {'rows':>7s} {'predicted c':>11s} {'realised c':>10s} {'t (block)':>9s} {'cost c':>7s} {'after cost':>10s}")
    a = np.abs(pred[te]); s = np.sign(pred[te]); real = s * tgt[te]; cst = cost[te]; bb = blk[te]
    for q in (50, 90, 99, 99.9):
        k = a >= np.percentile(a, q); d = {}
        for b_, v in zip(bb[k], real[k]): d[b_] = d.get(b_, 0.0) + v
        g = np.array(list(d.values()) + [0.0] * (len(set(bb)) - len(d))); t_ = g.mean() / (g.std(ddof=1) / math.sqrt(len(g))) if g.std() > 0 else 0
        print(f"  {'top ' + str(round(100 - q, 1)) + '%':>22s} {int(k.sum()):>7d} {a[k].mean():>11.2f} {real[k].mean():>10.2f} {t_:>9.1f} {np.median(cst[k]):>7.2f} {real[k].mean() - np.median(cst[k]):>+10.2f}")

# --- the 2-second model as a taker: does the predicted move last, and what does taking it pay?
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
from mmx.takers import score
H = 2; tgt = np.full(n, np.nan); tgt[:-H] = np.where(wi[H:] == wi[:-H], mid[H:] - mid[:-H], np.nan)
ok = base & np.isfinite(tgt); pred = np.full(n, np.nan); sub = ok & (f['t'] // 10**9 % 2 == 0); coef = None
for d_ in days[1:]:
    trn = sub & (day < d_); tst = base & (day == d_); A = X[trn]; sd = A.std(0); sd[sd == 0] = 1
    b = np.linalg.solve((A / sd).T @ (A / sd) + 50.0 * np.eye(A.shape[1]), (A / sd).T @ tgt[trn]); pred[tst] = (X[tst] / sd) @ b; coef = b
print('\n2-second model, last fold coefficients (cents per 1 sd of each term): ' + '  '.join(f'{k}:{v:+.2f}' for k, v in sorted(zip(NAMES, coef), key=lambda kv: -abs(kv[1]))[:8]))
te = base & np.isfinite(pred); a = np.abs(pred); s = np.sign(pred)
print('\nDoes the predicted move last? Strongest 1% of 2-second predictions, realised move in the predicted direction (cents, t by block):')
k = te & (a >= np.percentile(a[te], 99))
def blk_t(v, kk):
    d = {}
    for b_, vv in zip(blk[kk], v): d[b_] = d.get(b_, 0.0) + vv
    g = np.array(list(d.values()) + [0.0] * (len(set(blk[te])) - len(d))); return g.mean() / (g.std(ddof=1) / math.sqrt(len(g)))
for HH in (2, 5, 30, 60):
    fw = np.full(n, np.nan); fw[:-HH] = np.where(wi[HH:] == wi[:-HH], mid[HH:] - mid[:-HH], np.nan); kk = k & np.isfinite(fw)
    print(f'  after {HH:>2d} s: {np.mean(s[kk] * fw[kk]):+.2f}c  (t {blk_t(s[kk] * fw[kk], kk):+.1f}, rows {int(kk.sum())})')
print(f"  at settlement: {np.mean(s[k] * (f['y'][k] - mid[k])):+.2f}c  (t {blk_t(s[k] * (f['y'][k] - mid[k]), k):+.1f}, rows {int(k.sum())})")
print('\nAs orders (strict fills, 50 ms, 100 contracts, at most 3 a window, held to settlement). Trigger: |prediction| >= threshold.')
print(f"  {'threshold c':>11s} {'orders':>6s} {'fills':>5s} {'contracts':>9s} {'gross c/ct':>10s} {'$ full fee':>10s} {'t':>6s} {'$ rebated':>9s} {'t':>6s}  days(full fee)")
for th in (0.75, 1.0, 1.25, 1.5, 2.0):
    side = np.where(te & (pred >= th), 1, np.where(te & (pred <= -th), -1, 0)); r = score(f, m, side)
    if r['orders'] == 0: continue
    print(f"  {th:>11g} {r['orders']:>6d} {r['fills']:>5d} {r['contracts']:>9.0f} {r['gross_cpc']:>10.2f} {r['usd_base']:>10.0f} {r['t_base']:>6.2f} {r['usd_reb']:>9.0f} {r['t_reb']:>6.2f}  {r['days_base']}")
