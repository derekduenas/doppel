"""DISCOVERY only. Where does the market stand against the joint law? Selected numbers; nothing here is a result."""
import numpy as np
from racelib import *
E, M = load('DISCOVERY'); q = M['q']; n = len(E['tau']); print(f"event-minutes {n:,}; market rows with a two-sided quote {q.sum():,} of {len(q):,}")
print('per coin: median spread c, median volume per minute, median mid:'); [print(f"   {c}: {np.nanmedian(M['spread'][q & (M['coin'] == i)]) * 100:.1f}  {np.nanmedian(np.nan_to_num(M['vol'][q & (M['coin'] == i)])):,.0f}  {np.nanmedian(M['mid'][q & (M['coin'] == i)]):.3f}") for i, c in enumerate(COINS)]
sa = np.nansum(np.where(np.isfinite(E['ask']), E['ask'], np.nan), 1); full = np.isfinite(E['ask']).all(1) & np.isfinite(E['bid']).all(1); sa = E['ask'][full].sum(1); sb = E['bid'][full].sum(1)
print(f"sum of five asks: median {np.median(sa) * 100:.1f} c, 5th pct {np.percentile(sa, 5) * 100:.1f}, share below 100 c {np.mean(sa < 0.9999) * 100:.2f}%, below 98 c {np.mean(sa < 0.98) * 100:.2f}%;  sum of five bids: median {np.median(sb) * 100:.1f}, share above 100 c {np.mean(sb > 1.0001) * 100:.2f}%")
bm = (M['mid'] - M['y']) ** 2; bl = (M['P'] - M['y']) ** 2; k = q
X = np.c_[np.ones(k.sum()), lg(M['mid'][k]), lg(M['P'][k])]
from sklearn.linear_model import LogisticRegression
lr = LogisticRegression(C=1e6, max_iter=5000, fit_intercept=False).fit(X, M['y'][k]); c = lr.coef_[0]; pb = 1 / (1 + np.exp(-X @ c)); bb = (pb - M['y'][k]) ** 2
m1, t1, _ = clus((bm[k] - bl[k]), M['slot'][k]); m2, t2, _ = clus(bm[k] - bb, M['slot'][k])
print(f"Brier per market: mid {bm[k].mean():.4f}, law {bl[k].mean():.4f}, in-sample blend {bb.mean():.4f}; mid minus law {m1 * 1e4:+.1f}e-4 (t {t1:+.1f}); mid minus blend {m2 * 1e4:+.1f}e-4 (t {t2:+.1f}); blend weights const {c[0]:+.3f}, mid {c[1]:.3f}, law {c[2]:.3f}")
print('\ncalibration of the market: buy yes at the ask / buy no at 1 - bid, by price, after fee'); print(HDR)
for lo, hi in ((0, 0.03), (0.03, 0.06), (0.06, 0.12), (0.12, 0.25), (0.25, 0.5), (0.5, 0.75), (0.75, 0.9), (0.9, 0.98), (0.98, 1.0)):
    p, g, _ = taker(M, q & (M['ask'] >= lo) & (M['ask'] < hi), np.zeros(len(q), bool)); print(line(f'buy yes, ask {lo:.2f}-{hi:.2f}', p, g))
    p, g, _ = taker(M, np.zeros(len(q), bool), q & (1 - M['bid'] >= lo) & (1 - M['bid'] < hi)); print(line(f'buy no, price {lo:.2f}-{hi:.2f}', p, g))
print('\nlaw against the market: buy yes if law - ask - fee >= m; buy no if bid - law - fee >= m'); print(HDR)
fa = fee(M['ask']) / 100; fb = fee(M['bid']) / 100
for m in (0.0, 0.01, 0.02, 0.03, 0.05, 0.08):
    by = q & (M['P'] - M['ask'] - fa >= m); sn = q & (M['bid'] - M['P'] - fb >= m) & ~by
    p, g, _ = taker(M, by, np.zeros(len(q), bool)); print(line(f'm {m:.2f} buy yes', p, g)); p, g, _ = taker(M, np.zeros(len(q), bool), sn); print(line(f'm {m:.2f} buy no', p, g))
