"""Objection 1a/1b: which Binance seconds does the candle's closing mid reflect? ARCHIVE-B months, own code from raw files."""
import sys, numpy as np
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/adv2')
from common import *

def ols_cl(y, X, g):
    b = np.linalg.lstsq(X, y, rcond=None)[0]; e = y - X @ b; XtX = np.linalg.inv(X.T @ X)
    u, inv = np.unique(g, return_inverse=True); S = np.zeros((len(u), X.shape[1]))
    for c in range(X.shape[1]): S[:, c] = np.bincount(inv, X[:, c] * e)
    V = XtX @ (S.T @ S) @ XtX; return b, b / np.sqrt(np.diag(V))

res = {}
for month in MONTHS + ('DISC',):
    Y, Xa, Xb, G = [], [], [], []
    for coin in COINS:
        if month == 'DISC': continue
        K = kal(coin, month); S = spot(SYM[coin]); op = K['close'] - 900; mid = (K['bid'] + K['ask']) / 2
        sd = np.nanstd(S.lp[1:] - S.lp[:-1]) * np.sqrt(60)
        for j in range(1, 14):
            T = op + 60 * (j + 1); dm = mid[:, j] - mid[:, j - 1]; m0 = mid[:, j - 1]
            ok = np.isfinite(dm) & (m0 > 0.2) & (m0 < 0.8)
            # minute-level returns, in units of a typical 1-minute sd for this coin
            ra = np.stack([(S.px(T - 60) - S.px(T - 120)), (S.px(T) - S.px(T - 60)), (S.px(T + 60) - S.px(T))], 1) / sd
            # second-level: 1-s returns from T-6..T+6 and bulk segments
            secs = [S.px(T - 60 + 0) * 0 + (S.px(T - 6) - S.px(T - 60))] + [S.px(T + k) - S.px(T + k - 1) for k in range(-5, 7)] + [S.px(T + 60) - S.px(T + 6)]
            rb = np.stack(secs, 1) / sd
            Y.append(dm[ok]); Xa.append(ra[ok]); Xb.append(rb[ok]); G.append(K['close'][ok])
    if not Y: continue
    y = np.concatenate(Y); g = np.concatenate(G); Xa = np.concatenate(Xa); Xb = np.concatenate(Xb)
    b, t = ols_cl(y, np.c_[np.ones(len(y)), Xa], g)
    print(f'{month}: n {len(y):,}  dmid(c per 1-min sd) on prev-min {b[1]*100:+.2f} (t {t[1]:+.1f}), same-min {b[2]*100:+.2f} (t {t[2]:+.1f}), next-min {b[3]*100:+.2f} (t {t[3]:+.1f})')
    b, t = ols_cl(y, np.c_[np.ones(len(y)), Xb], g)
    lab = ['[T-60,T-6]'] + [f'[T{k-1:+d},T{k:+d}]' for k in range(-5, 7)] + ['[T+6,T+60]']
    print('   second-level: ' + '; '.join(f'{l} {bb*100:+.1f} (t {tt:+.1f})' for l, bb, tt in zip(lab, b[1:], t[1:])))
