"""Law, second version: adds to the per-coin tail calibration a pooled correction for the path
(recent moves reverse a little; volatility just rose or fell). Fitted on PRE spot only (no Kalshi
data): logistic on the logit of the first law plus density-scaled terms, all coins pooled.

  law2.py fit   -> {OUT}/law2.json and a report (first half fit, second half check, then refit on all PRE)
"""
import sys, json, glob, datetime as dt
import numpy as np
from scipy.special import ndtr, ndtri
from fetchmin import OUT, SETS
from panel import spot, SYM
from law import synth, vol_design, zfeat
from lib import COINS

TERMS = ('m60', 'm300', 'm900', 'm3600', 'v5_60', 'v15_240', 'late')
def terms(D, sig, pc):
    st = sig * np.sqrt(np.maximum(D['tau'] - 40, 20)); zc = ndtri(np.clip(pc, 1e-4, 1 - 1e-4)); dens = np.exp(-zc ** 2 / 2) / np.sqrt(2 * np.pi); vega = -zc * dens
    return np.c_[dens * D['m60'] / st, dens * D['m300'] / st, dens * D['m900'] / st, dens * D['m3600'] / st,
                 vega * np.log((D['rv300'] + 1e-7) / (D['rv3600'] + 1e-7)), vega * np.log((D['rv900'] + 1e-7) / (D['rv14400'] + 1e-7)), vega * (D['tau'] <= 240)]

def apply1(D, L):
    X = vol_design(D); sig = np.exp(X @ np.array(L['vol'])); z = D['d'] / (sig * np.sqrt(np.maximum(D['tau'] - 40, 20))); Z = zfeat(z); g = np.where(D['tau'] <= 240, 0, np.where(D['tau'] <= 540, 1, 2)); p = np.zeros(len(z))
    for q in range(3): c = L['cal'][str(q)]; m = g == q; p[m] = 1 / (1 + np.exp(-(Z[m] @ np.array(c['w']) + c['b'])))
    return sig, z, p

def fit():
    L1 = json.load(open(f'{OUT}/law.json'))['law']; a, b = SETS['PRE']; a2 = a + dt.timedelta(days=1); B = spot('BTCUSDT', a, b); rows = []
    for ci, (coin, sym) in enumerate(SYM.items()):
        if coin not in L1: continue
        S = spot(sym, a, b); D = synth(S, B, a2, b, seed=7 + ci); sig, z, p = apply1(D, L1[coin]); rows.append((np.full(len(p), ci), D['slot'], D['Y'], p, terms(D, sig, p)))
    coin = np.concatenate([r[0] for r in rows]); slot = np.concatenate([r[1] for r in rows]); Y = np.concatenate([r[2] for r in rows]); p = np.concatenate([r[3] for r in rows]); T = np.concatenate([r[4] for r in rows])
    T = np.nan_to_num(T); half = slot < np.median(slot); e = Y - p
    def ols(k): return np.linalg.lstsq(T[k], e[k], rcond=None)[0]
    w = ols(half); o = ~half; p2 = np.clip(p + T @ w, 0.001, 0.999)
    print(f"PRE, all coins pooled, {len(Y):,} synthetic rows (note: law 1 was itself fitted on all of PRE). Correction fitted on first half, checked on second:")
    print(f"  Brier second half: law {((p[o] - Y[o]) ** 2).mean():.5f}  law2 {((p2[o] - Y[o]) ** 2).mean():.5f}")
    print('  weights (first half): ' + ', '.join(f'{n} {x:+.3f}' for n, x in zip(TERMS, w)))
    for lo, hi in ((0.9, 0.95), (0.95, 0.98), (0.98, 0.995)):
        for nm, q in (('law', p), ('law2', p2)):
            f = np.where(q >= 0.5, q, 1 - q); win = np.where(q >= 0.5, Y, 1 - Y); k = o & (f >= lo) & (f < hi); print(f"  favourite value {lo}-{hi} by {nm}: outcome minus value {((win[k] - f[k]).mean()) * 100:+.2f} c  rows {k.sum():,}")
    w = ols(np.ones(len(Y), bool)); json.dump(dict(terms=TERMS, w=w.tolist()), open(f'{OUT}/law2.json', 'w')); print('  refit on all PRE and saved: ' + ', '.join(f'{n} {x:+.3f}' for n, x in zip(TERMS, w)))

if __name__ == '__main__': fit()
