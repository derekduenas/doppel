"""Do Kalshi TAIL quotes lag the spot law more than central quotes? Regress the change of the Kalshi mid over minute j->j+1 on
the change of the law's probability over the previous minute (j-1->j, already known at T) and over the same minute (j->j+1).
If the previous-minute coefficient is large in the tails, the 'edge' is stale tail quotes (latency), and persistence of the gap
is measured directly by the share of the law-vs-price gap closed in the next minutes."""
import sys, numpy as np
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/adv2')
from common import *
D = dict(np.load('/tmp/claude-0/s/731705863877/scratchpad/adv2/mypanel.npz'))
key = (D['coin'] * 10 + D['month']) * 10 ** 5 + D['w']; o = np.lexsort((D['j'], key)); D = {k: v[o] for k, v in D.items()}; key = key[o]
mid = (D['bid'] + D['ask']) / 2; p = D['p']
same = lambda l: np.r_[key[l:] == key[:-l], np.zeros(l, bool)] & np.r_[D['j'][l:] - D['j'][:-l] == l, np.zeros(l, bool)]
nx = lambda x, l: np.r_[x[l:], np.full(l, np.nan)]
pv = lambda x, l: np.r_[np.full(l, np.nan), x[:-l]]
ok1 = same(1); okp = np.r_[False, ok1[:-1]]
dm = np.where(ok1, nx(mid, 1) - mid, np.nan); dp_same = np.where(ok1, nx(p, 1) - p, np.nan); dp_prev = np.where(okp, p - pv(p, 1), np.nan)
gap = p - mid
def reg(k, lab):
    k = k & np.isfinite(dm) & np.isfinite(dp_same) & np.isfinite(dp_prev) & np.isfinite(gap)
    X = np.c_[np.ones(k.sum()), dp_prev[k], dp_same[k], gap[k]]; y = dm[k]; b = np.linalg.lstsq(X, y, rcond=None)[0]; e = y - X @ b
    u, inv = np.unique(D['slot'][k], return_inverse=True); S = np.stack([np.bincount(inv, X[:, c] * e) for c in range(4)], 1); XtX = np.linalg.inv(X.T @ X); V = XtX @ S.T @ S @ XtX; t = b / np.sqrt(np.diag(V))
    print(f'{lab:<34} n {k.sum():>8,}: dmid on dlaw(prev min) {b[1]:+.3f} (t {t[1]:+.1f}); dlaw(same min) {b[2]:+.3f} (t {t[2]:+.1f}); gap law-mid {b[3]:+.3f} (t {t[3]:+.1f})')
fav = np.maximum(mid, 1 - mid); tt = (D['tau'] >= 180) & (D['tau'] <= 840)
reg(tt & (fav < 0.7), 'central (mid 0.3-0.7)')
reg(tt & (fav >= 0.7) & (fav < 0.9), 'mid 0.7-0.9 / 0.1-0.3')
reg(tt & (fav >= 0.9) & (fav <= 0.98), 'tails (fav 0.90-0.98)')
# gap closure: among R1 signals, how much of (law - q) is closed after 1, 2, 3 minutes, on the mid scale
by, sn = r1(D); s = by | sn; sg = np.where(by, 1, -1)
for l in (1, 2, 3):
    okl = same(l); fut = np.where(okl, nx(mid, l), np.nan); k = s & np.isfinite(fut)
    print(f'R1 signals: mean signed mid move after {l} min {np.mean(sg[k] * (fut[k] - mid[k])) * 100:+.2f} c; mean signed gap law-mid at T {np.mean(sg[k] * gap[k]) * 100:+.2f} c; mean signed law move over same {l} min {np.nanmean(sg[k] * (np.where(okl, nx(p, l), np.nan)[k] - p[k])) * 100:+.2f} c (n {k.sum():,})')
k = s & okp; print(f'R1 signals: signed mid move over the PREVIOUS minute {np.nanmean(sg[k] * (mid[k] - pv(mid, 1)[k])) * 100:+.2f} c; signed law move over previous minute {np.nanmean(sg[k] * dp_prev[k]) * 100:+.2f} c')
