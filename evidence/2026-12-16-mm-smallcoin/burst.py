"""Can the fast pack's own Kalshi prints be the trigger? MEASUREMENT of public trades, DESIGN set,
Kalshi clock only (no Binance data used).

  burst.py COIN [n=300] [span=5] [quiet=2000]

Burst trigger: the trade at which one-sided taker volume (signed sum) over the last `span` ms first
reaches `n` contracts, first such moment after `quiet` ms with none. Causal: known at that trade.
Then what real takers earned, by ms after the trigger, trading with and against the burst.
Result per contract = side x (price 5-30 s later - price) x 100 - 7 p (1 - p); t by window.
"""
import sys, numpy as np
from delay import load_kalshi, line

coin = sys.argv[1]; kw = dict(n=300.0, span=5.0, quiet=2000.0)
for a in sys.argv[2:]: k, v = a.split('='); kw[k] = float(v)
K = load_kalshi(coin, 'DESIGN', 0.05, 0.95); K = K[np.argsort(K[:, 0], kind='stable')]
t = K[:, 0]; sv = K[:, 1] * K[:, 2]; cs = np.r_[0, np.cumsum(sv)]
lo = np.searchsorted(t, t - kw['span'] * 1000, 'right'); roll = cs[1:] - cs[lo]
c = np.flatnonzero(np.abs(roll) >= kw['n']); c = c[np.r_[True, np.diff(t[c]) > kw['quiet'] * 1000]]
tt = t[c]; td = np.sign(roll[c]); nw = len(np.unique(K[:, 5])); days = nw * 900 / 86400
print(f"{coin} DESIGN, MEASUREMENT. {nw} windows ({days:.2f} days). Burst: {kw['n']:g} contracts one way within {kw['span']:g} ms, "
      f"first after {kw['quiet']:g} ms quiet: {len(c):,} ({len(c) / days:,.0f} a day)")
j = np.searchsorted(tt, t, 'right') - 1; d = np.where(j >= 0, t - tt[np.clip(j, 0, None)], 1e18) / 1000.0; dr = td[np.clip(j, 0, None)]
own = np.zeros(len(t), bool); own[c] = True      # the trigger trade itself is excluded from the 0 ms bin
hdr = f"  {'':<22}{'trades':>8}{'contr/day':>12}{'price':>7}{'fee':>6}{'later px c (t)':>16}{'settle c (t)':>16}{'$/day':>10}"
edges = [0, 2, 4, 6, 8, 10, 15, 20, 30, 50, 100, 200, 500]
for lab, sgn in (('WITH the burst', 1), ('AGAINST the burst', -1)):
    print(f'\n takers trading {lab}, by ms after the trigger trade'); print(hdr)
    for a, b in zip(edges[:-1], edges[1:]):
        k = (d >= a) & (d < b) & (K[:, 1] * dr == sgn) & ~own; print(line(f'{a:>6} to {b:<6}', K[k], days))
    k = (d >= 4) & (d < 10) & (K[:, 1] * dr == sgn); print(line('SUM 4 to 10', K[k], days))
