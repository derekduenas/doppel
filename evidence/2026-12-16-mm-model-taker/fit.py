"""Price-offset logistic model: logit P(Up) = logit(mid) + a*[5m] + b.x, cluster-robust by
15-minute block. Then an out-of-period taker test: coefficients from one design period, orders
on the other (strict fills from the taker-search table: 50 ms, first snapshot after arrival,
no worse than the price seen, up to 100 contracts, hold to settlement, full 2027 fee)."""
import sys, pickle, math
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
from mmx.takers import score
S = '/tmp/claude-0/s/731705863877/scratchpad/'
OPT = set(sys.argv[2:]); SUF = next((o[4:] for o in OPT if o.startswith('tab=')), '')
FEATS = sys.argv[1].split(',') if len(sys.argv) > 1 else ['gap', 'cross', 'mom60', 'mom300', 'flow60', 'flow10', 'dm30', 'imb', 'ls', 'ls5', 'lslate']
D = {}
for per in ('design2', 'devspent'):
    f, m = pickle.load(open(S + f'takerfeat-{per}{SUF}.pkl', 'rb')); z = dict(np.load(S + f'model/feat-{per}.npz')); D[per] = (f, m, z)
def design(z, rows):
    return np.column_stack([np.zeros(rows.sum()) if 'noconst' in OPT else np.ones(rows.sum())] + [z[k][rows] for k in FEATS])
def fit(X, y, off, cl):
    b = np.zeros(X.shape[1])
    for _ in range(50):
        p = 1 / (1 + np.exp(-(off + X @ b))); W = p * (1 - p)
        step = np.linalg.solve(X.T @ (X * W[:, None]) + 1e-6 * np.eye(len(b)), X.T @ (y - p)); b += step
        if np.abs(step).max() < 1e-9: break
    p = 1 / (1 + np.exp(-(off + X @ b))); H = X.T @ (X * (p * (1 - p))[:, None]); u = X * (y - p)[:, None]
    _, inv = np.unique(cl, return_inverse=True); G = np.zeros((inv.max() + 1, X.shape[1])); np.add.at(G, inv, u)
    Hi = np.linalg.pinv(H); V = Hi @ (G.T @ G) @ Hi * (len(G) / (len(G) - 1))
    ll = lambda q: -np.mean(y * np.log(q) + (1 - y) * np.log(1 - q)); p0 = 1 / (1 + np.exp(-off))
    return b, np.sqrt(np.diag(V)), ll(p0), ll(p), len(G)
def prep(per):
    f, m, z = D[per]; rows = z['keep']; mid = f['mid'][rows] / 100.0
    return design(z, rows), f['y'][rows] / 100.0, np.log(mid / (1 - mid)), z['blk'][rows]
print('features:', FEATS)
B = {}
for per in ('design2', 'devspent', 'pooled'):
    parts = [prep(p) for p in (('design2', 'devspent') if per == 'pooled' else (per,))]
    X, y, off, cl = (np.concatenate([p[i] for p in parts]) for i in range(4))
    b, se, l0, l1, g = fit(X, y, off, cl); B[per] = b
    print(f'\n{per}: {len(y)} rows, {g} blocks. log loss: market {l0:.4f}, model (in sample) {l1:.4f}')
    print('  ' + '  '.join(f'{k}:{bb:+.3f}(t{bb / max(s, 1e-12):+.1f})' for k, bb, s in zip(['const'] + FEATS, b, se)))
print('\nOut of period: coefficients from the OTHER design period. Orders: buy when model - ask - fee >= margin (cents), sell when bid - model - fee >= margin.')
print(f"{'fit on':9s} {'trade on':9s} {'margin':>6s} {'orders':>6s} {'fills':>5s} {'contracts':>9s} {'gross c/ct':>10s} {'$ full fee':>10s} {'t full':>6s} {'$ rebated':>9s} {'t reb':>6s}  days(full)   | log loss mkt / model")
for src, dst in (('devspent', 'design2'), ('design2', 'devspent')):
    f, m, z = D[dst]; rows = z['keep']; mid = f['mid'] / 100.0
    with np.errstate(divide='ignore', invalid='ignore'):
        lin = np.log(mid / (1 - mid)) + B[src][0] + sum(B[src][1 + i] * z[k] for i, k in enumerate(FEATS))
    p = 100.0 / (1 + np.exp(-lin)); y = f['y'][rows] / 100; q = np.clip(p[rows] / 100, 1e-6, 1 - 1e-6); q0 = mid[rows]
    ll = lambda a: -np.mean(y * np.log(a) + (1 - y) * np.log(1 - a))
    fee = lambda px: 6.95 * (px / 100) * (1 - px / 100)
    for mg in (0.5, 1, 2, 3, 5):
        side = np.where(rows & (p - f['ba'] - fee(f['ba']) >= mg), 1, np.where(rows & (f['bb'] - p - fee(f['bb']) >= mg), -1, 0))
        if 'buys' in OPT: side = np.where(side > 0, 1, 0)
        if 'sells' in OPT: side = np.where(side < 0, -1, 0)
        for dsel in [o for o in OPT if o in ('5m', '15m')]: side = np.where(f['dur'] == (300 if dsel == '5m' else 900), side, 0)
        r = score(f, m, side)
        if r['orders'] == 0: continue
        print(f"{src:9s} {dst:9s} {mg:>6g} {r['orders']:>6d} {r['fills']:>5d} {r['contracts']:>9.0f} {r['gross_cpc']:>10.2f} {r['usd_base']:>10.0f} {r['t_base']:>6.2f} {r['usd_reb']:>9.0f} {r['t_reb']:>6.2f}  {r['days_base']}   | {ll(q0):.4f} / {ll(q):.4f}")
