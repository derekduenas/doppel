"""Kalshi hourly BTC ladder, model v2: the ladder's own price plus free Binance 1-minute bars.

logit P(yes) = logit(mid) + b.x, clustered by event. z = Phi^-1(mid); s = ladder std ($);
T = minutes left; P = Binance perp close; all inputs known at the snapshot minute.
  ls      z                                   favourites mispriced overall
  vr15, vr60, vr240   z * ln(s / (P * RV_h * sqrt(T)))   ladder width vs realised vol over h min
  zseas   z * (hour-of-day log-vol factor, estimated on September only)
  f5, f30, f60        Binance move over 5/30/60 min, in ladder stds   (momentum + / fade -)
  flow30  Binance taker-buy share over 30 min, centred               (order flow)
  bdev    (ladder centre - Binance) minus its own 60-min mean, in ladder stds
  resid   strike vs the ladder's own fitted curve
  mom     (ladder centre now - 30 min ago) / s; 0 when the earlier centre is missing  (the v1 fade term)
Sets: default = DESIGN A and B (out-of-half tests). `set=R`, `set=R2` = older replication sets,
read only with `frozen=name:coef,...`; the only fits on them are the reported check fits of the frozen terms.
Data: the clean download (fetch.py exante), strike window fixed an hour before the close.
TEST (closing 2026-12-08T13Z or later) is refused.
"""
import json, sys, math
from collections import defaultdict
from datetime import datetime, UTC
import numpy as np
from scipy.stats import norm
S = '/tmp/claude-0/s/731705863877/scratchpad/'; L = S + 'ladder/'
ts = lambda *a: int(datetime(*a, tzinfo=UTC).timestamp())
OPT = dict(o.split('=', 1) for o in sys.argv[1:] if '=' in o)
SET = OPT.get('set', 'design'); TEST0 = ts(2026, 12, 8, 13); TAUS = (45, 30, 15, 5)
MARGINS = [float(x) for x in OPT.get('margins', '1,2,3,5').split(',')]
bn = np.load(S + 'bn/perp1m.npy'); bt = bn[:, 0].astype(np.int64); bp = bn[:, 1]; bv = bn[:, 2]; bb = bn[:, 3]
lr = np.diff(np.log(bp), prepend=np.log(bp[0])); gap = np.diff(bt, prepend=bt[0] - 60) != 60; lr[gap] = np.nan
c2 = np.concatenate([[0.0], np.nancumsum(lr * lr)]); cn = np.concatenate([[0.0], np.cumsum(np.isfinite(lr))])
cv = np.concatenate([[0.0], np.cumsum(bv)]); cb = np.concatenate([[0.0], np.cumsum(bb)])
sep = bt < ts(2026, 10, 1); hr = (bt // 3600) % 24
seas = np.array([np.nanmean(np.log(np.abs(lr[sep & (hr == h)]) + 1e-6)) for h in range(24)]); seas -= seas.mean()
def bars(t):
    i = int(np.searchsorted(bt, t, side='right')) - 1
    return i if i >= 0 and bt[i] == t else None
def rv(i, h):
    n = cn[i + 1] - cn[i + 1 - h]
    return math.sqrt((c2[i + 1] - c2[i + 1 - h]) / n) if n >= 0.8 * h else None
# Clean data only (fetch.py exante): strikes on the $100 grid within 2% of the Binance perp close an hour
# before the event closes, so which strikes are present does not depend on the outcome.
mk = {}; src = []
for line in open(L + {'design': 'x-design.jsonl', 'R': 'x-R.jsonl', 'R2': 'x-R2.jsonl'}[SET]):
    e = json.loads(line)
    if e['x'] is None: continue
    assert e['close'] < TEST0, 'TEST is not read here'
    for mm in e['m']: mk[mm['ticker']] = (e['event'], e['close'], float(mm['ticker'].rsplit('-T', 1)[1]), e['x']); src.append(mm)
SPLIT = ts(2026, 11, 27, 12) if SET == 'design' else None
if SET != 'design': assert 'frozen' in OPT, 'replication sets are read only with a frozen rule'
quotes = defaultdict(dict)
for j in src:
    if j['ticker'] not in mk: continue
    ev, c, K, x = mk[j['ticker']]
    for t, b, a, v in j['c']:
        if b is None or a is None: continue
        b, a = float(b) * 100, float(a) * 100
        if 0 < b < a < 100: quotes[(ev, c, x)].setdefault(int(t), []).append((K, b, a))
def ladder(rows):
    r = [(K, b, a) for K, b, a in rows if 5 <= (a + b) / 2 <= 95 and a - b <= 4]
    if len(r) < 3: return None
    K = np.array([q[0] for q in r]); z = norm.ppf(np.array([(q[1] + q[2]) / 200 for q in r])); sl, ic = np.polyfit(K, z, 1)
    return None if sl >= 0 else (-ic / sl, -1 / sl, r, z - (ic + sl * K))
M = {}
for (ev, c, x), q in quotes.items():
    for t, rows in q.items():
        if c - 3600 < t <= c:
            f = ladder(rows)
            if f: M[t] = f[0]
NAMES = ['ls', 'vr15', 'vr60', 'vr240', 'zseas', 'f5', 'f30', 'f60', 'flow30', 'bdev', 'resid', 'mom']
R = []
for (ev, c, x), q in quotes.items():
    for tau in TAUS:
        t = c - tau * 60; f = ladder(q.get(t, [])); i = bars(t)
        if not f or i is None or i < 300: continue
        m, s, r, res = f; P = bp[i]; T = tau - 0.67
        v = [rv(i, h) for h in (15, 60, 240)]
        if any(u is None or u <= 0 for u in v) or bt[i - 240] != t - 240 * 60: continue
        bd = [M[t - 60 * k] - bp[bars(t - 60 * k)] for k in range(5, 61) if (t - 60 * k) in M and bars(t - 60 * k) is not None]
        bdev = ((m - P) - float(np.mean(bd))) / s if len(bd) >= 20 else 0.0
        fl = (cb[i + 1] - cb[i - 29]) / max(cv[i + 1] - cv[i - 29], 1e-9) - 0.5
        fm = [(P - bp[i - h]) / s for h in (5, 30, 60)]
        mom = (m - M[t - 1800]) / s if (t - 1800) in M else 0.0
        for (K, b, a), rr in zip(r, res):
            z = float(norm.ppf((a + b) / 200))
            R.append([c, tau, K, b, a, 1.0 if x > K else 0.0, z] + [z * math.log(s / (P * u * math.sqrt(T))) for u in v] + [z * seas[((c - 1) // 3600) % 24]] + fm + [fl, bdev, float(rr), mom])
R = np.array(R); c, tau, K, bid, ask, y, z = R[:, :7].T
FE = dict(zip(NAMES, [z] + list(R[:, 7:].T)))
for k in ('f5', 'f30', 'f60', 'bdev', 'mom'): FE[k] = np.clip(FE[k], -3, 3)
mid = (bid + ask) / 200; off = np.log(mid / (1 - mid)); ALL = np.ones(len(R), bool)
isA = c < SPLIT if SPLIT else ALL
USE = OPT.get('terms', ','.join(k.split(':')[0] for k in OPT['frozen'].split(',')) if 'frozen' in OPT else ','.join(NAMES)).split(',')
print(f'set {SET}: events {len(set(c))}, rows {len(R)}; terms {USE}')
def fit(rows, names=USE):
    X = np.column_stack([FE[n][rows] for n in names]); yy, oo, cl = y[rows], off[rows], c[rows]; b = np.zeros(X.shape[1])
    for _ in range(80):
        p = 1 / (1 + np.exp(-(oo + X @ b))); st = np.linalg.solve(X.T @ (X * (p * (1 - p))[:, None]) + 1e-6 * np.eye(len(b)), X.T @ (yy - p)); b += st
        if np.abs(st).max() < 1e-9: break
    p = 1 / (1 + np.exp(-(oo + X @ b))); H = X.T @ (X * (p * (1 - p))[:, None]); u = X * (yy - p)[:, None]
    _, inv = np.unique(cl, return_inverse=True); G = np.zeros((inv.max() + 1, len(b))); np.add.at(G, inv, u); Hi = np.linalg.pinv(H)
    return b, np.sqrt(np.diag(Hi @ G.T @ G @ Hi * len(G) / (len(G) - 1)))
sets = (('A', isA), ('B', ~isA), ('A+B', ALL)) if SET == 'design' else ((SET, ALL),)
for name, rows in sets:
    b, se = fit(rows); print(f'fit on {name:4s} ' + ' '.join(f'{n}:{v:+.3f}(t{v / e:+.1f})' for n, v, e in zip(USE, b, se)))
fee = lambda p: 7.0 * (p / 100) * (1 - p / 100)
tt = lambda v: v.mean() / (v.std(ddof=1) / math.sqrt(len(v))) if len(v) > 1 and v.std() > 0 else 0.0
def trade(b, names, dst, label):
    p = 100 / (1 + np.exp(-(off + sum(bb_ * FE[n] for bb_, n in zip(b, names))))); q = np.clip(p / 100, 1e-6, 1 - 1e-6)
    ll = lambda a_: -np.mean(y[dst] * np.log(a_[dst]) + (1 - y[dst]) * np.log(1 - a_[dst]))
    eb = p - ask - fee(ask); es = bid - p - fee(bid); best = np.maximum(eb, es); pb = 100 * y - ask - fee(ask); ps = bid - 100 * y - fee(bid)
    for mg in MARGINS:
        pick = {}
        for i in np.nonzero(dst & (best >= mg))[0]:
            key = (c[i], tau[i])
            if key not in pick or best[i] > best[pick[key]]: pick[key] = i
        if not pick: print(f'{label} {mg:>4g}  no orders'); continue
        idx = np.array(list(pick.values())); pl = np.where(eb[idx] >= es[idx], pb[idx], ps[idx]); ev = defaultdict(float); dy = defaultdict(float)
        for cc, v in zip(c[idx], pl): ev[cc] += v; dy[int(cc // 86400)] += v
        allev = sorted(set(c[dst])); g = np.array([ev.get(e, 0.0) for e in allev]); gd = np.array([dy.get(d_, 0.0) for d_ in sorted({int(e // 86400) for e in allev})])
        print(f'{label} {mg:>4g} {len(idx):>6d} {len(ev):>6d} {pl.mean():>9.2f} {pl.sum():>8.0f} {tt(g):>7.2f} {tt(gd):>6.2f}   win days {int((gd > 0).sum())}/{len(gd)}   log loss {ll(mid):.4f} -> {ll(q):.4f}')
if 'frozen' in OPT:                                          # strength of the frozen index on this set: logit p = logit(mid) + lam * index
    fz = [kv.split(':') for kv in OPT['frozen'].split(',')]; FE['idx'] = sum(float(v) * FE[k] for k, v in fz)
    b_, se_ = fit(ALL, ['idx']); print(f'frozen index on {SET}: lam {b_[0]:+.3f} (t {b_[0] / se_[0]:+.2f}); 1.0 = as strong as in design')
    h1 = c < np.median(np.unique(c))
    for nm, rr_ in (('first half', h1), ('second half', ~h1)):
        b_, se_ = fit(rr_, ['idx']); print(f'  {nm}: lam {b_[0]:+.3f} (t {b_[0] / se_[0]:+.2f})')
print(f"\n{'':10s} {'mrg':>4s} {'orders':>6s} {'events':>6s} {'c/contr':>9s} {'$':>8s} {'t(ev)':>7s} {'t(day)':>6s}")
if 'frozen' in OPT:
    fz = [kv.split(':') for kv in OPT['frozen'].split(',')]; trade([float(v) for _, v in fz], [k for k, _ in fz], ALL, f'frozen->{SET:3s}')
elif SET == 'design':
    for a_, b_, lab in ((isA, ~isA, 'A -> B    '), (~isA, isA, 'B -> A    ')): trade(fit(a_)[0], USE, b_, lab)
