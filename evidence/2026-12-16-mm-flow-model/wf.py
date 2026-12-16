"""Walk-forward test of the order-flow taker model on PM US BTC windows (DESIGN2, simulation).

Model: P(Up) = market mid corrected by a function of features known at the recorder.
  lin   logit p = logit(mid) + b.x                 ridge logistic, fixed penalty (not tuned)
  gbm   p = mid + g(x)                             boosted trees on (outcome - mid), shallow, fixed settings
Folds: each day 2026-11-29 .. 12-02 is predicted by a model fitted only on earlier days.
Orders (mmx.takers.score, strict fills): buy when 100p - ask - fee >= margin, sell when
bid - 100p - fee >= margin; arrive 50 ms later; first book snapshot after arrival; no worse than the
price seen; up to 100 contracts; at most 3 orders a window, 10 s apart; held to settlement.
usage: wf.py [sets=base,flow,all] [models=lin,gbm] [margins=1,2,3,5] [seed=0]
"""
import sys, pickle, math
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
from mmx.takers import score
S = '/tmp/claude-0/s/731705863877/scratchpad/'
OPT = dict(a.split('=', 1) for a in sys.argv[1:] if '=' in a)
f, m = pickle.load(open(S + 'takerfeat-design2.pkl', 'rb')); z = dict(np.load(S + 'model/feat-design2.npz')); x = dict(np.load(S + 'model/flow-design2.npz'))
BASE = ['gap', 'cross', 'mom60', 'mom300', 'flow60', 'flow10', 'dm30', 'imb', 'ls', 'ls5', 'lslate']
FLOW = ['bofi1', 'bofi5', 'bofi30', 'bofi120', 'sv5', 'br1', 'br5', 'br30', 'br120', 'hofi5', 'hofi30', 'hlead5', 'cbr5', 'bdev']
RAW = ['bvs1', 'bvs5', 'bvs30', 'kap', 'spread', 'tte', 'dur5']
FE = {**{k: z[k] for k in BASE}, **{k: x[k] for k in FLOW + RAW}, 'zM': z['zM']}
SETS = {'base': BASE, 'flow': FLOW, 'all': BASE + FLOW, 'three': ['mom300', 'ls', 'ls5']}
rows = z['keep'] & x['ok']; day = x['day'].astype(int); days = sorted(set(day[rows])); y = f['y'] / 100.0; mid = f['mid'] / 100.0
with np.errstate(divide='ignore', invalid='ignore'): off = np.log(mid / (1 - mid))
blk = z['blk']; fee = lambda px: 6.95 * (px / 100) * (1 - px / 100)
MARGINS = [float(v) for v in OPT.get('margins', '1,2,3,5').split(',')]
def lin_fit(X, yy, oo, lam=10.0):
    b = np.zeros(X.shape[1])
    for _ in range(60):
        p = 1 / (1 + np.exp(-(oo + X @ b))); st = np.linalg.solve(X.T @ (X * (p * (1 - p))[:, None]) + lam * np.eye(len(b)), X.T @ (yy - p) - lam * b); b += st
        if np.abs(st).max() < 1e-9: break
    return b
def sandwich(X, yy, oo, cl):
    b = lin_fit(X, yy, oo, 1e-6); p = 1 / (1 + np.exp(-(oo + X @ b))); H = X.T @ (X * (p * (1 - p))[:, None]); u = X * (yy - p)[:, None]
    _, inv = np.unique(cl, return_inverse=True); G = np.zeros((inv.max() + 1, len(b))); np.add.at(G, inv, u); Hi = np.linalg.pinv(H)
    return b, np.sqrt(np.diag(Hi @ G.T @ G @ Hi * len(G) / (len(G) - 1)))
def report(name, p):
    te = rows & np.isfinite(p); q = np.clip(p[te], 1e-4, 1 - 1e-4); q0 = mid[te]; yy = y[te]
    l0 = -(yy * np.log(q0) + (1 - yy) * np.log(1 - q0)); l1 = -(yy * np.log(q) + (1 - yy) * np.log(1 - q))
    d = {}
    for b_, v in zip(blk[te], l0 - l1): d[b_] = d.get(b_, 0.0) + v
    g = np.array(list(d.values())); tl = g.mean() / (g.std(ddof=1) / math.sqrt(len(g)))
    print(f'\n{name}: test rows {int(te.sum())}, blocks {len(g)}; log loss market {l0.mean():.4f}, model {l1.mean():.4f} (t of the gain {tl:+.2f})')
    P = np.where(np.isfinite(p), 100 * p, np.nan)
    print(f"  {'margin':>6s} {'orders':>6s} {'fills':>5s} {'contracts':>9s} {'gross c/ct':>10s} {'$ full fee':>10s} {'t':>6s} {'$ rebated':>9s} {'t':>6s}  days(full fee)")
    for mg in MARGINS:
        with np.errstate(invalid='ignore'):
            side = np.where(te & (P - f['ba'] - fee(f['ba']) >= mg), 1, np.where(te & (f['bb'] - P - fee(f['bb']) >= mg), -1, 0))
        r = score(f, m, side)
        if r['orders'] == 0: print(f'  {mg:>6g}  no orders'); continue
        print(f"  {mg:>6g} {r['orders']:>6d} {r['fills']:>5d} {r['contracts']:>9.0f} {r['gross_cpc']:>10.2f} {r['usd_base']:>10.0f} {r['t_base']:>6.2f} {r['usd_reb']:>9.0f} {r['t_reb']:>6.2f}  {r['days_base']}")
print(f'DESIGN2 rows {int(rows.sum())}, days {len(days)}; SIMULATION, walk-forward by day')
for sname in OPT.get('sets', 'three,base,flow,all').split(','):
    names = SETS[sname]; Xall = np.column_stack([FE[k] for k in names]); sd = Xall[rows].std(0); sd[sd == 0] = 1; Xs = Xall / sd
    b, se = sandwich(Xs[rows], y[rows], off[rows], blk[rows])
    print(f'\n=== set {sname}: whole-period fit, per 1 sd of each term (t clustered by 15-minute block)\n  ' + '  '.join(f'{k}:{v:+.3f}(t{v / e:+.1f})' for k, v, e in zip(names, b, se)))
    if 'lin' in OPT.get('models', 'lin,gbm'):
        p = np.full(len(y), np.nan)
        for d_ in days[1:]:
            trn = rows & (day < d_); tst = rows & (day == d_); bb = lin_fit(Xs[trn], y[trn], off[trn]); p[tst] = 1 / (1 + np.exp(-(off[tst] + Xs[tst] @ bb)))
        report(f'lin / {sname}', p)
    if 'gbm' in OPT.get('models', 'lin,gbm') and sname != 'three':
        from sklearn.ensemble import HistGradientBoostingRegressor
        gn = names + (RAW + ['zM'] if sname in ('flow', 'all') else ['tte', 'dur5', 'zM']); Xg = np.column_stack([FE[k] for k in gn]); p = np.full(len(y), np.nan)
        for d_ in days[1:]:
            trn = rows & (day < d_); tst = rows & (day == d_)
            g_ = HistGradientBoostingRegressor(max_depth=3, learning_rate=0.03, max_iter=200, min_samples_leaf=400, l2_regularization=10.0, random_state=int(OPT.get('seed', 0)))
            g_.fit(Xg[trn], (y - mid)[trn], sample_weight=1 / np.clip(mid[trn] * (1 - mid[trn]), 0.03, None)); p[tst] = np.clip(mid[tst] + g_.predict(Xg[tst]), 0.01, 0.99)
        report(f'gbm / {sname}', p)
