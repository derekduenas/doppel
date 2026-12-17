"""What is 'the worst quote of the next minute'? Distribution of (worst - q) on our side for R1 trades."""
import sys, numpy as np
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/adv2')
from common import *
D = dict(np.load('/tmp/claude-0/s/731705863877/scratchpad/adv2/mypanel.npz'))
by, sn = r1(D); v, ix, side = pnl_at(D, by, sn); g = D['slot'][ix]
q = np.where(side > 0, D['ask'][ix], 1 - D['bid'][ix]); w = np.where(side > 0, D['ask_hi_n'][ix], 1 - D['bid_lo_n'][ix]); win = np.where(side > 0, D['Y'][ix], 1 - D['Y'][ix])
d = (w - q) * 100; print('worst-minus-q (c) percentiles 10/25/50/75/90/99:', np.round(np.nanpercentile(d, [10, 25, 50, 75, 90, 99]), 2), '; share worst >= 99.9c (empty side):', round(float(np.nanmean(w >= 0.999)), 4))
k = np.isfinite(w) & (w < 0.999); vv = (win[k] - w[k]) * 100 - FEE(w[k]); m, t, n = clus(vv, g[k]); print(f'worst quote excluding empty-side moments: n {k.sum():,} mean {m:+.2f} c t {t:+.1f}')
