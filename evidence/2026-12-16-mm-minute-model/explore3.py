"""DISCOVERY exploration 3: are longshots overpriced? Back the favourite at the real quotes.
SIMULATION on candle-close quotes. Favourite = the side priced above `lo`. Taker buys it at the
ask (or sells yes at the bid), fee 7 p (1-p). Maker rests at the bid for the favourite for one
minute, filled only on a trade through. Free looking; nothing here is a finding."""
import sys, numpy as np
from lib import *
D = load('DISCOVERY'); O = np.load(f'{OUT}/oof-DISCOVERY.npz'); st = O['sig'] * np.sqrt(np.maximum(D['tau'] - 40, 20)); mid = D['mid']
print(f"DISCOVERY, coins {[COINS[int(c)] for c in np.unique(D['coin'])]}, {len(np.unique(D['slot'])):,} slots.")
print('\n1. Gross calibration at the extremes: favourite settles in the money minus its mid price (c)')
for a, b in ((0.80, 0.85), (0.85, 0.90), (0.90, 0.93), (0.93, 0.96), (0.96, 0.98), (0.98, 0.995)):
    fy = (mid >= a) & (mid < b); fn = (mid <= 1 - a) & (mid > 1 - b); v = np.r_[(D['Y'][fy] - mid[fy]), (mid[fn] - D['Y'][fn])] * 100; g = np.r_[D['slot'][fy], D['slot'][fn]]
    m, t, n = clus(v, g); sp = np.r_[D['spread'][fy], D['spread'][fn]]; print(f"  favourite {a:.3f}-{b:.3f}: {m:+.2f} (t {t:+.1f})  rows {len(v):,}  slots {n:,}  median spread {np.median(sp) * 100:.1f} c  win rate {np.mean(v > 0) * 100:.1f}%")
for lab, fn_ in (('TAKER', taker), ('MAKER', maker)):
    print(f'\n2. {lab}: back the favourite. cents per contract'); print(HDR)
    for a, b in ((0.85, 0.90), (0.90, 0.95), (0.95, 0.98), (0.90, 0.98)):
        for ta, tb in ((60, 240), (300, 540), (600, 840), (60, 840)):
            tt = (D['tau'] >= ta) & (D['tau'] <= tb); buy = tt & (mid >= a) & (mid < b); sell = tt & (mid <= 1 - a) & (mid > 1 - b)
            pnl, r, g, ix = fn_(D, buy, sell); print(report(f'fav {a:.2f}-{b:.2f}, tau {ta}-{tb}', pnl, r, g, st[ix]))
    if len(np.unique(D['coin'])) > 1:
        for c in np.unique(D['coin']):
            k = D['coin'] == c; buy = k & (mid >= 0.90) & (mid < 0.98); sell = k & (mid <= 0.10) & (mid > 0.02); pnl, r, g, ix = fn_(D, buy, sell); print(report(f'{COINS[int(c)]} fav 0.90-0.98, all tau', pnl, r, g, st[ix]))
