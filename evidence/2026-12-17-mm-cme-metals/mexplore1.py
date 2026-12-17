"""DISCOVERY only, gold. What the market looks like, how the perp-based law compares with it, and what simple taker rules would have made."""
import mcfg, numpy as np
from mlib import *
from mrules import lg, signals
D = load('DISCOVERY'); sig, z, pc = law_apply(D); ok = np.isfinite(pc) & (D['coin'] == 0); D = {k: v[ok] for k, v in D.items()}; pc = pc[ok]; z = z[ok]
Y, g, mid, tau = D['Y'], D['slot'], D['mid'], D['tau']
print(f"gold DISCOVERY: {len(Y):,} rows, {len(np.unique(g)):,} windows, {len(np.unique(D['day']))} days")
print(f"median spread {np.median(D['spread'])*100:.2f}c; median contracts per minute {np.nanmedian(D['kvol']):,.0f}; share of quotes off a whole cent {np.mean(np.abs(D['ask']*100-np.round(D['ask']*100))>1e-6)*100:.0f}%")
for a, b in ((60, 240), (240, 540), (540, 900)):
    k = (tau >= a) & (tau < b); print(f"  time left {a}-{b}s: spread {np.median(D['spread'][k])*100:.2f}c, contracts/min {np.nanmedian(D['kvol'][k]):,.0f}")
bm = (mid - Y) ** 2; bl = (pc - Y) ** 2
from sklearn.linear_model import LogisticRegression
h = D['slot'] < np.median(D['slot']); X = np.c_[lg(mid), lg(pc)]
m = LogisticRegression(C=100, max_iter=2000).fit(X[h], Y[h]); pb = np.where(h, np.nan, m.predict_proba(X)[:, 1]); m2 = LogisticRegression(C=100, max_iter=2000).fit(X[~h], Y[~h]); pb = np.where(h, m2.predict_proba(X)[:, 1], pb)
print(f"\nBrier: mid {bm.mean():.4f}, law {bl.mean():.4f}, blend (cross-fitted on halves) {((pb-Y)**2).mean():.4f}")
d, t, n = clus(bm - (pb - Y) ** 2, g); print(f"  mid minus blend {d*1e4:+.1f}e-4 (t {t:+.1f}); blend weights mid {m.coef_[0][0]:.2f}/{m2.coef_[0][0]:.2f}, law {m.coef_[0][1]:.2f}/{m2.coef_[0][1]:.2f}")
d, t, n = clus(bm - bl, g); print(f"  mid minus law {d*1e4:+.1f}e-4 (t {t:+.1f})")
print("\nMarket calibration by mid (outcome minus mid, c):")
for a, b in ((0.02, 0.1), (0.1, 0.25), (0.25, 0.45), (0.45, 0.55), (0.55, 0.75), (0.75, 0.9), (0.9, 0.98)):
    k = (mid >= a) & (mid < b); d, t, n = clus((Y[k] - mid[k]) * 100, g[k]); print(f"  {a:.2f}-{b:.2f}: n {k.sum():6,}  {d:+.2f} (t {t:+.1f})")
print("\nTaker at the closing quote of the minute, after fee, 180-840 s left:"); print(HDR)
st = sig[ok] * np.sqrt(tau)
def run(lab, by, sn, **kw):
    pnl, r, gg, ix = taker(D, by, sn, **kw); print(report(lab, pnl, r, gg, np.r_[st[ix[:by.sum()]] if False else st[ix]]))
t_ok = (tau >= 180) & (tau <= 840); qy, qn = D['ask'], 1 - D['bid']
for lo, hi in ((0.55, 0.75), (0.75, 0.9), (0.9, 0.98)):
    run(f'all favourites {lo}-{hi}', t_ok & (qy >= lo) & (qy <= hi), t_ok & (qn >= lo) & (qn <= hi))
    for gap in (0.0, 0.02):
        by, sn = signals(D, pc, dict(name='fav', lo=lo, hi=hi, gap=gap, tmin=180, tmax=840)); run(f'  law agrees by {gap:.2f}', by, sn)
        if gap == 0.0: run('    one minute later', by, sn, delay=1); run('    next whole cent', by, sn, cent=True)
for mg in (0.0, 0.01, 0.02, 0.04):
    by = t_ok & (pc - D['ask'] - fee(D['ask']) / 100 >= mg); sn = t_ok & ((1 - pc) - (1 - D['bid']) - fee(D['bid']) / 100 >= mg) & ~by; run(f'law vs quote, margin {mg:.2f}', by, sn)
    by = t_ok & (pb - D['ask'] - fee(D['ask']) / 100 >= mg); sn = t_ok & ((1 - pb) - (1 - D['bid']) - fee(D['bid']) / 100 >= mg) & ~by; run(f'blend vs quote, margin {mg:.2f}', by, sn)
