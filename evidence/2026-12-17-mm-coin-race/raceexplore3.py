"""DISCOVERY only. By coin and time left: quotes, law, outcome; taker results. Selected numbers, not results."""
import numpy as np
from racelib import *
E, M = load('DISCOVERY', 60, 840); q = M['q']; Z = np.zeros(len(q), bool)
print(f"{'coin':<5}{'time left':>10}{'bid':>7}{'ask':>7}{'law':>7}{'wins':>7}{'buy yes c (t)':>18}{'buy no c (t)':>18}")
for i, c in enumerate(COINS):
    for a_, b_ in ((840, 840), (600, 780), (360, 540), (180, 300), (60, 120)):
        k = q & (M['coin'] == i) & (M['tau'] >= a_) & (M['tau'] <= b_); p, g, _ = taker(M, k, Z); m, t, _ = clus(p, g); p2, g2, _ = taker(M, Z, k); m2, t2, _ = clus(p2, g2)
        print(f"{c:<5}{a_:>6}-{b_:<4}{M['bid'][k].mean() * 100:>6.1f}{M['ask'][k].mean() * 100:>7.1f}{M['P'][k].mean() * 100:>7.1f}{M['y'][k].mean() * 100:>7.1f}{m:>+10.2f} ({t:>+5.1f}){m2:>+10.2f} ({t2:>+5.1f})")
print('\nleader so far (rank 0) and the rest, time left 180-840: buy yes at ask'); print(HDR)
k0 = q & (M['tau'] >= 180)
for r in range(5): p, g, _ = taker(M, k0 & (M['rank'] == r), Z); print(line(f'rank {r} buy yes', p, g)); p, g, _ = taker(M, Z, k0 & (M['rank'] == r)); print(line(f'rank {r} buy no', p, g))
print('\nspread by time left (c):', {f'{a_}': round(float(np.nanmedian(M['spread'][q & (M['tau'] == a_)]) * 100), 1) for a_ in (840, 600, 360, 180, 60)})
