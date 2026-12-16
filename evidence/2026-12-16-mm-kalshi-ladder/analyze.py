"""Kalshi hourly BTC ladder (KXBTCD): is the ladder's own price off, and can a taker be paid for it?

DESIGN data only: events closing 2026-11-16T00Z..2026-11-27T00Z (A) and 2026-11-28T04Z..
2026-12-03T00Z (B). Events closing 2026-12-08T13Z or later are TEST and are refused here.

At 45, 30, 15 and 5 minutes before each hourly close, from 1-minute candles (closing yes
bid/ask) of strikes within 0.7% of the money:
  zM     Phi^-1(mid)                                   the market, per strike
  m, s   probit fit across the ladder: zM = (m - K) / s  -> the ladder's centre and std ($)
  resid  zM - (m - K)/s                                 this strike vs the ladder's own curve
  vr     zM * ln(s / s_real)   s_real = std of 1-min changes of m over the last 60 min * sqrt(T)
  mom    (m now - m 30 min ago) / s
  ls     zM                                             favourites under- or over-priced
Model: logit P(yes) = logit(mid) + b.x, errors clustered by event. Taker test: coefficients from
one design half, orders on the other; buy YES at the ask or NO at 100 - bid when the modelled
edge after Kalshi's fee (0.07 p (1-p)) is at least `margin`; best single order per event and
snapshot, 100 contracts ASSUMED available at the quoted price (candles carry no depth).
"""
import json, sys, math
from collections import defaultdict
from datetime import datetime, UTC
import numpy as np
from scipy.stats import norm
L = '/tmp/claude-0/s/731705863877/scratchpad/ladder/'
ts = lambda *a: int(datetime(*a, tzinfo=UTC).timestamp())
TEST0 = ts(2026, 12, 8, 13); SPLIT = ts(2026, 11, 27, 12)
TAUS = (45, 30, 15, 5)
SET_R = 'R' in sys.argv[2:]                                   # replication set, frozen rule (prereg ...-ladder-fade.md)
mk = {}
for line in ([] if SET_R else open(L + 'markets.jsonl')):
    m = json.loads(line); c = int(datetime.fromisoformat(m['close_time'].replace('Z', '+00:00')).timestamp())
    if c >= TEST0: continue                                   # TEST: never read here
    try: mk[m['ticker']] = (m['event_ticker'], c, float(m['floor_strike']), float(m['expiration_value']))
    except (TypeError, ValueError): pass
quotes = defaultdict(dict)                                    # (event, close) -> minute ts -> list of (K, bid, ask)
RJ = []
if SET_R:
    for line in open(L + 'candlesR.jsonl'):
        e = json.loads(line)
        if e['x'] is None: continue
        for mm in e['m']:
            mk[mm['ticker']] = (e['event'], e['close'], float(mm['ticker'].rsplit('-T', 1)[1]), e['x']); RJ.append(mm)
    SPLIT = ts(2026, 11, 8)
for line in (RJ if SET_R else open(L + 'candles.jsonl')):
    j = line if SET_R else json.loads(line)
    if j['ticker'] not in mk: continue
    ev, c, K, x = mk[j['ticker']]
    for t, b, a, v in j['c']:
        if b is None or a is None: continue
        b, a = float(b) * 100, float(a) * 100
        if 0 < b < a < 100: quotes[(ev, c, x)].setdefault(int(t), []).append((K, b, a))
def ladder(rows):
    r = [(K, b, a) for K, b, a in rows if 5 <= (a + b) / 2 <= 95 and a - b <= 4]
    if len(r) < 3: return None
    K = np.array([q[0] for q in r]); z = norm.ppf(np.array([(q[1] + q[2]) / 200 for q in r]))
    sl, ic = np.polyfit(K, z, 1)
    if sl >= 0: return None
    return -ic / sl, -1 / sl, r, z - (ic + sl * K)
# minute series of the ladder centre, from each event's final 65 minutes
M = {}
for (ev, c, x), q in quotes.items():
    for t, rows in q.items():
        if c - 3600 < t <= c:
            f = ladder(rows)
            if f: M[t] = f[0]
R = []
for (ev, c, x), q in quotes.items():
    for tau in TAUS:
        t = c - tau * 60; f = ladder(q.get(t, []))
        if not f: continue
        m, s, r, res = f
        hist = [M.get(t - 60 * i) for i in range(61)]
        d = [hist[i] - hist[i + 1] for i in range(60) if hist[i] is not None and hist[i + 1] is not None]
        if len(d) < 30: continue
        s_real = float(np.std(d)) * math.sqrt(tau - 0.67); m30 = M.get(t - 1800)
        for (K, b, a), rr in zip(r, res):
            zM = float(norm.ppf((a + b) / 200))
            R.append((c, tau, K, b, a, 1.0 if x > K else 0.0, zM, zM * math.log(s / s_real), float(rr), 0.0 if m30 is None else (m - m30) / s, s, s_real, c < SPLIT))
R = np.array(R); c, tau, K, bid, ask, y, zM, vr, resid, mom, s, s_real, isA = R.T; isA = isA > 0
print(f'events {len(set(c))} (A {len(set(c[isA]))}, B {len(set(c[~isA]))}), rows {len(R)}; ladder std / realised std: median {np.median(s / s_real):.2f}')
mid = (bid + ask) / 200; off = np.log(mid / (1 - mid))
print('\nCalibration by price (all snapshots): mid bucket, rows, mean mid, share yes, difference (cents), t by event')
for lo, hi in ((5, 20), (20, 40), (40, 60), (60, 80), (80, 95)):
    k = (mid * 100 >= lo) & (mid * 100 < hi); ev = defaultdict(list)
    for cc, dd in zip(c[k], (y - mid)[k]): ev[cc].append(dd)
    g = np.array([np.sum(ev.get(e, [0.0])) for e in sorted(set(c))]); print(f'  {lo:>2d}-{hi:<2d} {k.sum():>6d} {mid[k].mean() * 100:>6.1f} {y[k].mean() * 100:>6.1f} {100 * (y - mid)[k].mean():>+6.2f}  t {g.mean() / (g.std(ddof=1) / math.sqrt(len(g))):+.1f}')
FE = {'ls': zM, 'vr': vr, 'resid': resid, 'mom': mom, 'ls5': zM * (tau == 5)}
NAMES = sys.argv[1].split(',') if len(sys.argv) > 1 else list(FE)
def fit(rows):
    X = np.column_stack([FE[n][rows] for n in NAMES]); yy, oo, cl = y[rows], off[rows], c[rows]; b = np.zeros(X.shape[1])
    for _ in range(60):
        p = 1 / (1 + np.exp(-(oo + X @ b))); st = np.linalg.solve(X.T @ (X * (p * (1 - p))[:, None]) + 1e-6 * np.eye(len(b)), X.T @ (yy - p)); b += st
        if np.abs(st).max() < 1e-9: break
    p = 1 / (1 + np.exp(-(oo + X @ b))); H = X.T @ (X * (p * (1 - p))[:, None]); u = X * (yy - p)[:, None]
    _, inv = np.unique(cl, return_inverse=True); G = np.zeros((inv.max() + 1, len(b))); np.add.at(G, inv, u); Hi = np.linalg.pinv(H)
    return b, np.sqrt(np.diag(Hi @ G.T @ G @ Hi * len(G) / (len(G) - 1)))
for name, rows in (('A', isA), ('B', ~isA), ('A+B', np.ones(len(R), bool))):
    if rows.sum() < 200: continue
    b, se = fit(rows); print(f'\nfit on {name}: ' + '  '.join(f'{n}:{v:+.3f}(t{v / e:+.1f})' for n, v, e in zip(NAMES, b, se)))
fee = lambda p: 7.0 * (p / 100) * (1 - p / 100)
print('\nOut of half taker test (100 contracts per order, full Kalshi fee, held to settlement)')
print(f"{'fit':>4s} {'trade':>5s} {'margin':>6s} {'orders':>6s} {'events':>6s} {'c/contract':>10s} {'$':>8s} {'t(event)':>8s} {'t(day)':>7s}")
ALL = np.ones(len(R), bool)
for src, dst in (((ALL, ALL),) if SET_R else ((isA, ~isA), (~isA, isA))):
    if src.sum() < 200 or dst.sum() < 200: continue
    b, _ = fit(src)
    if SET_R: b = np.array([-0.086]); assert NAMES == ['mom']
    p = 100 / (1 + np.exp(-(off + sum(bb * FE[n] for bb, n in zip(b, NAMES)))))
    eb = p - ask - fee(ask); es = bid - p - fee(bid); best = np.maximum(eb, es)
    pnl_b = 100 * y - ask - fee(ask); pnl_s = bid - 100 * y - fee(bid)
    for mg in (1, 2, 3, 5):
        pick = {}
        for i in np.nonzero(dst & (best >= mg))[0]:
            key = (c[i], tau[i])
            if key not in pick or best[i] > best[pick[key]]: pick[key] = i
        if not pick: continue
        idx = np.array(list(pick.values())); pl = np.where(eb[idx] >= es[idx], pnl_b[idx], pnl_s[idx])
        ev = defaultdict(float); dy = defaultdict(float)
        for cc, v in zip(c[idx], pl): ev[cc] += v; dy[int(cc // 86400)] += v
        allev = sorted(set(c[dst])); g = np.array([ev.get(e, 0.0) for e in allev]); gd = np.array([dy.get(d_, 0.0) for d_ in sorted({int(e // 86400) for e in allev})])
        tt = lambda v: v.mean() / (v.std(ddof=1) / math.sqrt(len(v))) if v.std() > 0 else 0.0
        print(f"{'froz' if SET_R else 'A' if src is isA else 'B':>4s} {'R' if SET_R else 'B' if src is isA else 'A':>5s} {mg:>6g} {len(idx):>6d} {len(ev):>6d} {pl.mean():>10.2f} {pl.sum():>8.0f} {tt(g):>8.2f} {tt(gd):>7.2f}")
