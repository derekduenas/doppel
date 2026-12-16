"""DISCOVERY only. Blend of the market mid and the spot-only law, fitted out of fold by week; taker trades where the blend
beats the price paid plus fee by a margin. Asks: does a fitted blend find more (or better) trades than the plain favourite rule?"""
import numpy as np
from sklearn.linear_model import LogisticRegression
from lib import *
from rules import boot
D = load('DISCOVERY'); sig, z, pc = law_apply(D); ok = np.isfinite(pc) & (D['tau'] >= 180); D = {k: v[ok] for k, v in D.items()}; pc = pc[ok]; z = z[ok]
lg = lambda p: np.log(np.clip(p, 0.004, 0.996) / (1 - np.clip(p, 0.004, 0.996)))
x1 = lg(D['mid']); x2 = lg(pc); tl = np.log(D['tau'] / 900); sp = D['spread'] * 100
def feats(kind):
    if kind == 'mid': return np.c_[x1]
    if kind == 'mid+law': return np.c_[x1, x2]
    if kind == 'mid+law+shape': return np.c_[x1, x2, x1 * np.abs(x1), x2 * np.abs(x2), (x2 - x1) * tl, x1 * tl, np.sign(x1) * sp]
wk = (D['slot'] - D['slot'].min()) // (7 * 86400); wk = np.minimum(wk, 3)
for kind in ('mid', 'mid+law', 'mid+law+shape'):
    X = feats(kind); p = np.full(len(x1), np.nan); co = []
    for w in range(4):
        m = LogisticRegression(C=10.0, max_iter=2000).fit(X[wk != w], D['Y'][wk != w]); p[wk == w] = m.predict_proba(X[wk == w])[:, 1]; co.append(np.r_[m.intercept_, m.coef_[0]])
    br = lambda q: clus((q - D['Y']) ** 2 - (D['mid'] - D['Y']) ** 2, D['slot'])
    print(f"\n{kind}: Brier difference vs mid {br(p)[0]:+.5f} (t {br(p)[1]:+.1f}); coefficients by fold: " + ' | '.join(' '.join(f'{c:+.2f}' for c in cc) for cc in co))
    ey = p - D['ask'] - fee(D['ask']) / 100; en = (1 - p) - (1 - D['bid']) - fee(D['bid']) / 100
    for mg in (0.0, 0.005, 0.01, 0.015, 0.02):
        by = ey >= mg; sn = (en >= mg) & ~by; pnl, r, g, ix = taker(D, by, sn); m_, t_, n_ = clus(pnl, g)
        q = np.r_[D['ask'][by], 1 - D['bid'][sn]]; ci, p0 = boot(pnl, g, 2000)
        print(f"  margin {mg:.3f}: trades {len(pnl):>6,} slots {n_:>5,} mean {m_:+.3f} t {t_:+.2f} boot P<=0 {p0:.4f}; price paid <0.5: {int((q < .5).sum()):>5,} ({pnl[q < .5].mean() if (q < .5).any() else 0:+.2f})  0.5-0.9: {int(((q >= .5) & (q < .9)).sum()):>5,} ({pnl[(q >= .5) & (q < .9)].mean() if ((q >= .5) & (q < .9)).any() else 0:+.2f})  0.9+: {int((q >= .9).sum()):>5,} ({pnl[q >= .9].mean() if (q >= .9).any() else 0:+.2f})")
