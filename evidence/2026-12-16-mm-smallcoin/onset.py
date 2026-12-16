"""Is the Kalshi volume that lands before a 3 bp Binance trigger explained by firms firing earlier in
the same move? MEASUREMENT of public trades, DESIGN set, exchange clocks on both sides.

  onset.py COIN [bp=3] [win=500] [quiet=2000]

For every `bp` trigger (same rule as delay.py) the move is traced back inside its `win` ms window:
onset_X = first Binance trade after the last one at which the move was still under X bp. Kalshi
taker volume is then binned by ms after onset_X, for several X. The alignment under which the
with-the-move volume rises most sharply is the threshold the pack fires on, and the bin where it
rises is their delay.
"""
import sys, numpy as np
from fetch import SETS
from delay import load_binance, load_kalshi, line

coin = sys.argv[1]; kw = dict(bp=3.0, win=500, quiet=2000)
for a in sys.argv[2:]: k, v = a.split('='); kw[k] = float(v)
name = 'DESIGN'; t, p = load_binance(coin, name)
i = np.searchsorted(t, t - kw['win'], 'right') - 1; ok = i >= 0
r = np.zeros(len(t)); r[ok] = np.log(p[ok] / p[i[ok]]) * 1e4
c = np.flatnonzero(np.abs(r) >= kw['bp']); c = c[np.r_[True, np.diff(t[c]) > kw['quiet']]]; sg = np.sign(r[c])
XS = [0.5, 1.0, 1.5, 2.0, kw['bp']]; on = {x: np.empty(len(c)) for x in XS}
for n, (ci, s) in enumerate(zip(c, sg)):
    k = np.arange(i[ci], ci + 1); m = s * np.log(p[k] / p[i[ci]]) * 1e4
    for x in XS:
        below = np.flatnonzero(m < x); on[x][n] = t[k[min(below[-1] + 1, len(k) - 1)]] if len(below) else t[k[0]]
print(f"{coin} {name}: {len(c):,} triggers of {kw['bp']:g} bp in {kw['win']:g} ms. MEASUREMENT.")
print("How long before the trigger trade the move first reached X bp (ms, Binance trade time):")
print(f"  {'X bp':>6}{'same ms':>9}{'p25':>7}{'p50':>7}{'p75':>7}{'p90':>7}")
for x in XS[:-1]:
    g = t[c] - on[x]; print(f"  {x:>6g}{(g < 1).mean() * 100:>8.0f}%{np.percentile(g, 25):>7.0f}{np.percentile(g, 50):>7.0f}{np.percentile(g, 75):>7.0f}{np.percentile(g, 90):>7.0f}")
K = load_kalshi(coin, name, 0.05, 0.95); kt = K[:, 0]; nw = len(np.unique(K[:, 5])); days = nw * 900 / 86400
print(f"\nKalshi {coin}: {nw} windows ({days:.2f} days). Contracts a day WITH the move minus AGAINST, by ms after onset_X:")
edges = list(range(-20, 141, 10)); tab = {}
for x in XS:
    tt = np.round(on[x] * 1000).astype('i8'); j = np.searchsorted(tt, kt, 'right') - 1
    d = np.where(j >= 0, kt - tt[np.clip(j, 0, None)], 1e18) / 1000.0; jn = np.clip(j + 1, 0, len(tt) - 1)
    dn = np.where(j + 1 < len(tt), kt - tt[jn], -1e18) / 1000.0; up = d < 5000
    dl = np.where(up, d, np.where(dn > -1000, dn, np.nan)); dr = np.where(up, sg[np.clip(j, 0, None)], sg[jn])
    tab[x] = (dl, dr)
print(f"  {'ms':>12}" + ''.join(f"{'X=' + format(x, 'g'):>10}" for x in XS))
for lo, hi in zip(edges[:-1], edges[1:]):
    row = f"  {lo:>5} to {hi:<4}"
    for x in XS:
        dl, dr = tab[x]; k = (dl >= lo) & (dl < hi); w = K[k, 2] * K[k, 1] * dr[k]; row += f"{w.sum() / days:>10,.0f}"
    print(row)
hdr = f"  {'':<22}{'trades':>8}{'contr/day':>12}{'price':>7}{'fee':>6}{'later px c (t)':>16}{'settle c (t)':>16}{'$/day':>10}"
for x in (1.0, kw['bp']):
    dl, dr = tab[x]; print(f"\n takers WITH the move, by ms after onset at X={x:g} bp"); print(hdr)
    for lo, hi in zip(edges[:-1], edges[1:]):
        k = (dl >= lo) & (dl < hi) & (K[:, 1] * dr == 1); print(line(f'{lo:>6} to {hi:<6}', K[k], days))
