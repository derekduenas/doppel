"""Where and when is the Kalshi price wrong? Calibration map from the decision panel (DESIGN).
MEASUREMENT on tape proxies; taker priced at the next real taker price, fee 7 p (1 - p).

  calib.py COIN
"""
import sys, numpy as np
from fetch import OUT
from allvars import tstat
coin = sys.argv[1]; D = dict(np.load(f'{OUT}/{coin}/panel-DESIGN.npz'))
ok = np.isfinite(D['mid']) & np.isfinite(D['an']) & np.isfinite(D['bn']) & (D['spread'] > -0.02) & (D['spread'] < 0.06)
D = {k: v[ok] for k, v in D.items()}; Y, w, mid, tau = D['Y'], D['w'], D['mid'], D['tau']; fee = lambda p: 7 * p * (1 - p)
W = np.unique(w); yw = np.array([Y[w == x][0] for x in W]); print(f"{coin} DESIGN: {len(W)} windows, {yw.mean() * 100:.0f}% settled yes. MEASUREMENT.")
print('\n1. Calibration: share settling yes against the price (t by window)')
print(f"  {'price':>12}{'rows':>8}{'windows':>9}{'mean price':>12}{'settled yes':>13}{'gap c (t)':>16}")
for a, b in ((0.05, 0.2), (0.2, 0.35), (0.35, 0.5), (0.5, 0.65), (0.65, 0.8), (0.8, 0.95)):
    k = (mid >= a) & (mid < b); m, t = tstat((Y[k] - mid[k]) * 100, w[k]); print(f"  {a:>5.2f}-{b:<5.2f}{k.sum():>9,}{len(np.unique(w[k])):>9}{mid[k].mean() * 100:>12.1f}{Y[k].mean() * 100:>13.1f}{m:>+10.2f} ({t:>+4.1f})")
print('\n2. Buy the favourite as a taker (yes above the price shown, no below 1 - price), cents per contract after fee, by time left')
print(f"  {'favourite at':>13}{'time left s':>13}{'rows':>8}{'windows':>9}{'to settlement (t)':>20}")
for lo in (0.55, 0.65, 0.75, 0.85):
    for ta, tb in ((60, 240), (240, 480), (480, 880), (60, 880)):
        tt = (tau >= ta) & (tau < tb); by = tt & (mid >= lo) & (mid < lo + 0.1); bn = tt & (mid <= 1 - lo) & (mid > 0.9 - lo)
        pnl = np.r_[(Y[by] - D['an'][by]) * 100 - fee(D['an'][by]), (D['bn'][bn] - Y[bn]) * 100 - fee(D['bn'][bn])]; ww = np.r_[w[by], w[bn]]; m, t = tstat(pnl, ww)
        print(f"  {lo:>6.2f}-{lo + 0.1:<5.2f}{ta:>7}-{tb:<5}{len(pnl):>8,}{len(np.unique(ww)):>9}{m:>+12.2f} ({t:>+5.1f})")
print('\n3. Model value from spot, strike, volatility and time left (no market price used) against the market, by time left: Brier')
for ta, tb in ((60, 240), (240, 480), (480, 880)):
    k = (tau >= ta) & (tau < tb); m, t = tstat(((D['fair'][k] - Y[k]) ** 2 - (mid[k] - Y[k]) ** 2), w[k])
    print(f"  {ta:>4}-{tb:<4} market {((mid[k] - Y[k]) ** 2).mean():.4f}  model {((D['fair'][k] - Y[k]) ** 2).mean():.4f}  model minus market {m:+.4f} (t {t:+.1f})")
