"""R1 result by size of the law-minus-price gap and by prior-minute move (description, already-opened set)."""
import sys, numpy as np
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/adv2')
from common import *
D = dict(np.load('/tmp/claude-0/s/731705863877/scratchpad/adv2/mypanel.npz'))
by, sn = r1(D); v, ix, side = pnl_at(D, by, sn); g = D['slot'][ix]
q = np.where(side > 0, D['ask'][ix], 1 - D['bid'][ix]); pf = np.where(side > 0, D['p'][ix], 1 - D['p'][ix]); gap = (pf - q) * 100
for a, b in ((0, 0.5), (0.5, 1), (1, 2), (2, 3), (3, 5), (5, 100)):
    k = (gap >= a) & (gap < b); m, t, n = clus(v[k], g[k]); print(f'gap {a}-{b} c: n {k.sum():>6,} mean {m:+.2f} c t {t:+.1f}  (mean gap {gap[k].mean():.2f})')
sp = (D['ask'] - D['bid'])[ix] * 100
for a, b in ((0, 0.51), (0.51, 1.01), (1.01, 2.01), (2.01, 100)):
    k = (sp >= a) & (sp < b); m, t, n = clus(v[k], g[k]); print(f'spread {a}-{b} c: n {k.sum():>6,} mean {m:+.2f} c t {t:+.1f}')
# same gap buckets, entry at the NEXT minute's closing quote (signal fixed at T): a one-instant flicker would collapse here
qn = np.where(side > 0, D['ask_n'][ix], 1 - D['bid_n'][ix]); win = np.where(side > 0, D['Y'][ix], 1 - D['Y'][ix]); okn = np.isfinite(qn) & (qn < 0.9999)
vn = (win - qn) * 100 - FEE(qn)
for a, b in ((0, 1), (1, 3), (3, 5), (5, 100)):
    k = (gap >= a) & (gap < b) & okn; m, t, n = clus(vn[k], g[k]); m0, t0, _ = clus(v[k], g[k]); print(f'gap {a}-{b} c: at T {m0:+.2f} (t {t0:+.1f}) -> next-minute close {m:+.2f} (t {t:+.1f}); mean quote change against us {np.mean(qn[k] - q[k]) * 100:+.2f} c')
