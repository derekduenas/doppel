"""DISCOVERY exploration 5: back the favourite, split by what the spot-only law says and by conditions.
SIMULATION on candle-close quotes; raw results only (the spot control is not trusted for model-chosen trades).
Free looking; nothing here is a finding."""
import sys, numpy as np
from lib import *
D = load('DISCOVERY'); sig, z, pc = law_apply(D); ok = np.isfinite(pc); D = {k: v[ok] for k, v in D.items()}; sig, z, pc = sig[ok], z[ok], pc[ok]
mid, tau = D['mid'], D['tau']; st = sig * np.sqrt(np.maximum(tau - 40, 20)); A, B = float(sys.argv[1]) if len(sys.argv) > 1 else 0.90, float(sys.argv[2]) if len(sys.argv) > 2 else 0.98
favy = (mid >= A) & (mid < B); favn = (mid <= 1 - A) & (mid > 1 - B); fav = favy | favn
lawfav = np.where(favy, pc, 1 - pc); price = np.where(favy, D['ask'], 1 - D['bid']); gap = (lawfav - price) * 100          # law value of the favourite minus what a taker pays for it
absz = np.abs(z); volr = np.log((D['rv300'] + 1e-7) / (D['rv3600'] + 1e-7)); rev = np.where(favy, 1, -1) * D['m60'] / (sig * np.sqrt(60))   # last-minute move toward (+) or away from (-) the favourite
hdr = f"  {'':<46}{'trades':>8}{'slots':>7}{'taker raw c (t)':>18}{'maker raw c (t)':>18}{'filled':>8}"
def row(lab, k):
    p1, _, g1, _ = taker(D, k & favy, k & favn); p2, _, g2, _ = maker(D, k & favy, k & favn); m1, t1, n1 = clus(p1, g1); m2, t2, _ = clus(p2, g2)
    print(f"  {lab:<46}{len(p1):>8,}{n1:>7,}{m1:>+10.2f} ({t1:>+5.1f}){m2:>+10.2f} ({t2:>+5.1f}){len(p2):>8,}")
print(f"DISCOVERY, coins {[COINS[int(c)] for c in np.unique(D['coin'])]}. Favourite priced {A}-{B}."); print(hdr); row('all', fav)
for lab, x, cuts in (('law value minus price paid, c', gap, (-99, -3, -1, 0, 1, 2, 99)), ('|z| from the law', absz, (0, 1.5, 2, 2.5, 3, 4, 99)), ('time left s', tau, (0, 180, 360, 540, 900)),
                     ('vol last 5 min vs last hour (log)', volr, (-9, -0.4, 0, 0.4, 9)), ('last-minute move toward favourite, sd', rev, (-99, -1, 0, 1, 99)), ('spread c', D['spread'] * 100, (-1, 0.15, 0.35, 1.05, 9)),
                     ('hour UTC', D['hour'], (0, 6, 12, 18, 24)), ('Kalshi volume in the minute', np.nan_to_num(D['kvol']), (-1, 200, 1000, 5000, 1e9))):
    print(f'  -- by {lab}')
    for lo, hi in zip(cuts[:-1], cuts[1:]): row(f'   {lo:g} to {hi:g}', fav & (x >= lo) & (x < hi))
print('  -- by coin')
for c in np.unique(D['coin']): row('   ' + COINS[int(c)], fav & (D['coin'] == c))
print('  -- by week'); wk = (D['slot'] - D['slot'].min()) // (7 * 86400)
for w in np.unique(wk): row(f'   week {int(w)}', fav & (wk == w))
