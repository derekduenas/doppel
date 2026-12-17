"""Post hoc description of an opened set (not a test): how often the rules trade, how much Kalshi volume sits in a signal
minute, and paper dollars a day at a size tied to that volume. Usage: sizing.py ARCHIVE-B"""
import sys, numpy as np
from lib import *
from rules import signals
from test import STEPS, R1, R2
names = STEPS[sys.argv[1]]
for lab, R in (('R1', R1), ('R2', R2)):
    P, G, V, S, Q, DAY, C = [], [], [], [], [], [], []
    for nm in names:
        D = load(nm); sig, z, pc = law_apply(D, law_file(nm)); ok = np.isfinite(pc); D = {k: v[ok] for k, v in D.items()}; pc = pc[ok]
        by, sn = signals(D, pc, R); pnl, r, g, ix = taker(D, by, sn)
        P.append(pnl); G.append(g); V.append(np.nan_to_num(D['kvol'][ix])); S.append(D['spread'][ix]); DAY.append(D['day'][ix]); C.append(D['coin'][ix])
    P, G, V, S, DAY, C = map(np.concatenate, (P, G, V, S, DAY, C)); nd = len(np.unique(DAY))
    print(f"--- {lab} on {sys.argv[1]} (post hoc description) ---")
    print(f"  trades a day {len(P) / nd:,.0f} over {nd} days; Kalshi contracts traded in the signal minute: median {np.median(V):,.0f}, quartiles {np.percentile(V, 25):,.0f} / {np.percentile(V, 75):,.0f}; share with zero volume {np.mean(V == 0) * 100:.1f}%")
    for a, b in ((0, 1), (1, 100), (100, 1000), (1000, 10000), (10000, 1e12)):
        k = (V >= a) & (V < b); m, t, n = clus(P[k], G[k]); print(f"    minute volume {a:>6,.0f} to {b:>8,.0f}: trades {k.sum():>7,}  mean {m:+.2f} c  t {t:+.1f}")
    for a, b in ((0, 0.0101), (0.0101, 0.0201), (0.0201, 0.0401), (0.0401, 1)):
        k = (S >= a) & (S < b); m, t, n = clus(P[k], G[k]); print(f"    spread {a * 100:>4.1f} to {b * 100:>5.1f} c: trades {k.sum():>7,}  mean {m:+.2f} c  t {t:+.1f}")
    for frac, cap in ((0.02, 500), (0.01, 200), (0.05, 2000)):
        sz = np.minimum(cap, np.floor(frac * V)); usd = P * sz / 100; u, inv = np.unique(DAY, return_inverse=True); d = np.bincount(inv, usd); cum = np.cumsum(d); dd = (np.maximum.accumulate(cum) - cum).max()
        print(f"  size = {frac * 100:.0f}% of the minute's volume, cap {cap}: ${d.mean():,.0f} a day (sd ${d.std():,.0f}), positive days {np.mean(d > 0) * 100:.0f}%, worst day ${d.min():,.0f}, deepest drawdown ${dd:,.0f}, daily Sharpe {d.mean() / d.std():.2f}, contracts a day {sz.sum() / nd:,.0f}, per-contract mean at this weighting {usd.sum() / sz.sum() * 100:+.2f} c")
    d1 = np.bincount(np.unique(DAY, return_inverse=True)[1], P); print(f"  one contract per signal: ${d1.mean() / 100:,.2f} a day, positive days {np.mean(d1 > 0) * 100:.0f}%")
