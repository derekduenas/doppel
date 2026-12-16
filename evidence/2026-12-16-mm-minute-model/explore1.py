"""DISCOVERY exploration 1: is the Kalshi price calibrated, and does a spot-and-volatility model beat it?
MEASUREMENT / SIMULATION on candle-close quotes. Free looking; nothing here is a finding."""
import sys, numpy as np
from scipy.special import ndtr
from lib import *
D = load('DISCOVERY'); days = np.unique(D['day']); N = len(D['Y'])
print(f"DISCOVERY: {N:,} rows, {len(np.unique(D['slot'])):,} slots, {len(days)} days, coins {[COINS[int(c)] for c in np.unique(D['coin'])]}; settled yes {D['Y'].mean() * 100:.1f}%; median spread {np.median(D['spread']) * 100:.1f} c")
# volatility forecast, out of sample by day blocks (5 folds)
fold = (np.searchsorted(days, D['day']) * 5 // len(days)); sig = np.zeros(N)
for f in range(5):
    m = vol_fit(D, fold != f); sig[fold == f] = vol_pred(D, m)[fold == f]
k = np.isfinite(D['fut_rv']) & (D['tau'] >= 180); e = np.log(D['fut_rv'][k] + 1e-7)
print(f"volatility forecast (out of fold): R2 of log vol {1 - np.var(e - np.log(sig[k])) / np.var(e):.2f}; naive rv900 {1 - np.mean((e - np.log(D['rv900'][k] + 1e-7)) ** 2) / np.var(e):.2f}")
z = zscore(D, sig); fair = ndtr(z); mid = D['mid']; Y = D['Y']; slot = D['slot']
np.savez_compressed(f'{OUT}/oof-DISCOVERY.npz', sig=sig, z=z, fair=fair)
print('\n1. Calibration of the Kalshi mid, all coins (gap = settled yes minus price, cents; t by slot)')
print(f"  {'price':>11}" + ''.join(f"{'tau ' + str(a) + '-' + str(b):>22}" for a, b in ((60, 240), (300, 540), (600, 840))))
for a, b in ((0.02, 0.1), (0.1, 0.2), (0.2, 0.35), (0.35, 0.5), (0.5, 0.65), (0.65, 0.8), (0.8, 0.9), (0.9, 0.98)):
    row = f"  {a:>5.2f}-{b:<5.2f}"
    for ta, tb in ((60, 240), (300, 540), (600, 840)):
        k = (mid >= a) & (mid < b) & (D['tau'] >= ta) & (D['tau'] <= tb); m, t, n = clus((Y[k] - mid[k]) * 100, slot[k]); row += f"{m:>+10.2f} ({t:>+5.1f}) {k.sum():>5}"
    print(row)
m, t, n = clus((Y - mid) * 100, slot); print(f"  all rows: {m:+.2f} c (t {t:+.1f}, {n} slots)")
for c in np.unique(D['coin']):
    k = D['coin'] == c; m, t, n = clus((Y[k] - mid[k]) * 100, slot[k]); print(f"  {COINS[int(c)]:<5} gap {m:+.2f} (t {t:+.1f})   spread {np.median(D['spread'][k]) * 100:.1f} c   rows {k.sum():,}")
print('\n2. Brier: market mid against the spot-and-volatility model (no market input), by time left')
for ta, tb in ((60, 240), (300, 540), (600, 840), (60, 840)):
    k = (D['tau'] >= ta) & (D['tau'] <= tb); bm = (mid[k] - Y[k]) ** 2; bf = (fair[k] - Y[k]) ** 2; m, t, n = clus(bf - bm, slot[k])
    print(f"  tau {ta:>3}-{tb:<3}  market {bm.mean():.4f}  model {bf.mean():.4f}  model minus market {m:+.5f} (t {t:+.1f})")
print('\n3. Is the model itself calibrated? (settled yes minus model value, cents)')
for a, b in ((0.02, 0.1), (0.1, 0.25), (0.25, 0.4), (0.4, 0.6), (0.6, 0.75), (0.75, 0.9), (0.9, 0.98)):
    k = (fair >= a) & (fair < b); m, t, n = clus((Y[k] - fair[k]) * 100, slot[k]); print(f"  model {a:.2f}-{b:.2f}: {m:+.2f} (t {t:+.1f})  rows {k.sum():,}")
print('\n4. When model and market disagree, who is right? Regress outcome on both (per row, t by slot via block bootstrap is skipped; weights only)')
g = fair - mid
for lo, hi in ((-1, -0.08), (-0.08, -0.04), (-0.04, -0.02), (-0.02, 0.02), (0.02, 0.04), (0.04, 0.08), (0.08, 1)):
    k = (g >= lo) & (g < hi) & (mid > 0.03) & (mid < 0.97); m, t, n = clus((Y[k] - mid[k]) * 100, slot[k]); print(f"  model minus market {lo:+.2f} to {hi:+.2f}: outcome minus market {m:+.2f} c (t {t:+.1f})  rows {k.sum():,}  slots {n}")
