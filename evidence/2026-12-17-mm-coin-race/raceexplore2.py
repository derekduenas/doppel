"""DISCOVERY only. Maker side: rest one cent inside the quote for one minute. Fill model: a buy at bid + 1 c is filled only if a trade
printed at or below the OLD bid during the next minute (a seller who reached the old bid would have met our better bid first); a sale at
ask - 1 c only if a trade printed at or above the old ask. No maker fee. Unfilled quotes are cancelled. Selected numbers, not results."""
import numpy as np
from racelib import *
E, M = load('DISCOVERY'); q = M['q'] & (M['spread'] >= 0.02 - 1e-9); D = dict(np.load(f'{OUT}/racepanel-DISCOVERY.npz'))
k = D['ok'] & (D['tau'] >= 180) & (D['tau'] <= 840) & np.isfinite(D['y']).all(1) & np.isfinite(D['P']).all(1); lo = D['pxlo_next'][k].reshape(-1); hi = D['pxhi_next'][k].reshape(-1)
vn = np.r_[D['vol'][1:], D['vol'][:1]]            # not used for fills
pb = 1 / (1 + np.exp(-(0.067 + 0.617 * lg(M['mid']) + 0.472 * lg(M['P']))))          # in-sample blend from raceexplore1 (selected)
def maker(buy, sell, imp=0.01):
    b = M['bid'] + imp; a = M['ask'] - imp; fb = buy & np.isfinite(lo) & (lo <= M['bid'] + 1e-9) if imp > 0 else buy & np.isfinite(lo) & (lo < M['bid'] - 1e-9)
    fs = sell & np.isfinite(hi) & (hi >= M['ask'] - 1e-9) if imp > 0 else sell & np.isfinite(hi) & (hi > M['ask'] + 1e-9)
    return np.r_[(M['y'][fb] - b[fb]) * 100, (a[fs] - M['y'][fs]) * 100], np.r_[M['slot'][fb], M['slot'][fs]], int(buy.sum() + sell.sum())
print(f"quotes with spread >= 2 c: {q.sum():,}"); print(HDR + '   quoted')
for lab, imp in (('improve by 1 c, both sides, always', 0.01), ('join the quote, both sides (strictly through)', 0.0)):
    p, g, nq = maker(q, q, imp); print(line(lab, p, g) + f"{nq:>10,}")
    p, g, nq = maker(q, np.zeros(len(q), bool), imp); print(line('   buy side only', p, g)); p, g, nq = maker(np.zeros(len(q), bool), q, imp); print(line('   sell side only', p, g))
print('\nimprove by 1 c, only when the value (law, or blend of mid and law) clears our price by m'); print(HDR + '   quoted')
for nm, v in (('law', M['P']), ('blend', pb), ('mid', M['mid'])):
    for m in (0.0, 0.01, 0.02, 0.03):
        by = q & (v - (M['bid'] + 0.01) >= m); sl = q & ((M['ask'] - 0.01) - v >= m); p, g, nq = maker(by, sl); print(line(f'{nm} m {m:.2f} both', p, g) + f"{nq:>10,}")
        if m in (0.0, 0.02): p, g, _ = maker(by, np.zeros(len(q), bool)); print(line('      buys', p, g)); p, g, _ = maker(np.zeros(len(q), bool), sl); print(line('      sales', p, g))
print('\nimprove by 1 c, always, by our price and by time left'); print(HDR)
for a_, b_ in ((0, 0.05), (0.05, 0.12), (0.12, 0.25), (0.25, 0.5), (0.5, 0.8), (0.8, 1)):
    p, g, _ = maker(q & (M['bid'] + 0.01 >= a_) & (M['bid'] + 0.01 < b_), np.zeros(len(q), bool)); print(line(f'buy at {a_:.2f}-{b_:.2f}', p, g))
    p, g, _ = maker(np.zeros(len(q), bool), q & (M['ask'] - 0.01 >= a_) & (M['ask'] - 0.01 < b_)); print(line(f'sell at {a_:.2f}-{b_:.2f}', p, g))
for a_, b_ in ((180, 360), (360, 540), (540, 840)):
    kk = q & (M['tau'] >= a_) & (M['tau'] <= b_); p, g, _ = maker(kk, kk); print(line(f'time left {a_}-{b_}', p, g))
for i, c in enumerate(COINS): kk = q & (M['coin'] == i); p, g, _ = maker(kk, kk); print(line(c, p, g))
