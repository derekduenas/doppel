"""Generated from the minute-model study file of the same name (see gen notes in RESULT.md): point-price settlement (5 s mean of the perp at the window marks), market hours, gold as the companion series."""
import mcfg
"""The law of the underlying, from spot alone: P(window settles above its strike | distance,
volatility forecast, time left, recent moves), fitted on synthetic 15-minute windows cut from
Binance 1-second prices BEFORE the Kalshi series existed (PRE: 2026-09-01 to 2026-10-09).
No Kalshi data is used, so the fit is out of sample for every Kalshi period.

  law.py fit            -> {OUT}/law.json  (volatility model, tail calibration, drift terms) and a report
"""
import sys, os, json, glob, datetime as dt
import numpy as np
from scipy.special import ndtr, ndtri
from fetchmin import OUT, SETS
from mpanel import spot, SYM, fresh
from mlib import VOLX, clus

def synth(S, B, a, b, step=60, seed=0):
    """rows for windows opening every `step` seconds; one random minute j per window (keeps rows near-independent across j)."""
    t0 = int(a.timestamp()); t1 = int(b.timestamp()) - 900; op = np.arange(t0, t1, step); rng = np.random.default_rng(seed); j = rng.integers(0, 14, len(op))
    T = op + 60 * (j + 1); tau = 900 - 60 * (j + 1.0); cl = op + 900
    avg = lambda X, T0, T1: (X['cl'][T1 - X['t0']] - X['cl'][T0 - X['t0']]) / (T1 - T0)
    at = lambda X, T: X['lp'][T - X['t0'] - 2]; rv = lambda X, T, h: np.sqrt(np.maximum(X['q'][T - X['t0'] - 1] - X['q'][T - X['t0'] - 1 - h], 1e-14) / h)
    mom = lambda X, h: X['lp'][T - X['t0'] - 2] - X['lp'][T - X['t0'] - 2 - h]
    def imb(X, h): i1 = T - X['t0'] - 1; vv = X['cv'][i1] - X['cv'][i1 - h]; return (X['cb'][i1] - X['cb'][i1 - h]) / np.maximum(vv, 1e-12) - 0.5
    volu = lambda X, h: X['cv'][T - X['t0'] - 1] - X['cv'][T - X['t0'] - 1 - h]
    k = avg(S, op - 5, op); e = avg(S, cl - 5, cl); lpT = at(S, T)
    return dict(ok=fresh(S, T) & fresh(B, T) & fresh(S, op) & fresh(S, cl) & mcfg.mkt(op) & mcfg.mkt(cl - 1), slot=cl, tau=tau, Y=(e >= k).astype(float), d=lpT - k, rT=e - lpT, rv60=rv(S, T, 60), rv300=rv(S, T, 300), rv900=rv(S, T, 900), rv3600=rv(S, T, 3600), rv14400=rv(S, T, 14400),
                brv300=rv(B, T, 300), m60=mom(S, 60), m300=mom(S, 300), m900=mom(S, 900), m3600=mom(S, 3600), i60=imb(S, 60), i300=imb(S, 300), i900=imb(S, 900),
                b60=mom(B, 60), b300=mom(B, 300), bi60=imb(B, 60), sv60=volu(S, 60), sv14400=volu(S, 14400), hour=(T % 86400) / 3600.0,
                fut_rv=np.sqrt(np.maximum(S['q'][cl - S['t0']] - S['q'][T - S['t0']], 1e-14) / tau))

def vol_design(D):
    h = D['hour'] * 2 * np.pi / 24
    return np.c_[np.ones(len(D['tau'])), *[np.log(D[k] + 1e-7) for k in VOLX], np.log(D['brv300'] + 1e-7), np.sin(h), np.cos(h), np.sin(2 * h), np.cos(2 * h), np.log(D['tau'] / 900.0),
                 np.log((D['sv60'] + 1e-9) / (D['sv14400'] / 240 + 1e-9)).clip(-5, 5)]

ZK = np.array([-4, -3, -2.5, -2, -1.6, -1.3, -1, -0.75, -0.5, -0.25, 0, 0.25, 0.5, 0.75, 1, 1.3, 1.6, 2, 2.5, 3, 4.0])
def zfeat(z):
    """piecewise-linear basis in z (odd-symmetric fit is not imposed)."""
    z = np.clip(z, -6, 6); return np.c_[[np.clip((z - a) / (b - a), 0, 1) for a, b in zip(ZK[:-1], ZK[1:])]].T

def fit(tag='PRE'):
    """tag PRE -> law.json (used for DISCOVERY, VALIDATION, SPARE); tag L<month> -> law-L<month>.json (used for archive month A<month>)."""
    from sklearn.linear_model import LogisticRegression
    a, b = SETS[tag]; a2 = a + dt.timedelta(days=1); law = {}; rep = []
    B = spot('XAUUSDT', a, b)
    for coin, sym in SYM.items():
        if not os.path.exists(f"{OUT}/s-{sym}-{a.strftime('%Y-%m-%d')}.npz") or not os.path.exists(f"{OUT}/s-{sym}-{(b - dt.timedelta(days=1)).strftime('%Y-%m-%d')}.npz"): print('no spot for', coin, tag); continue
        S = spot(sym, a, b); D = synth(S, B, a2, b); D = {k_: v_[D['ok']] for k_, v_ in D.items()}; n = len(D['Y'])
        if n < 20000: print('too few rows with spot for', coin, tag, n); continue
        half = D['slot'] < (a2.timestamp() + b.timestamp()) / 2
        X = vol_design(D); k = np.isfinite(D['fut_rv']) & (D['tau'] >= 180); y = np.log(D['fut_rv'] + 1e-7)
        beta = np.linalg.lstsq(X[k & half], y[k & half], rcond=None)[0]; r2 = 1 - np.var((y - X @ beta)[k & ~half]) / np.var(y[k & ~half])
        beta = np.linalg.lstsq(X[k], y[k], rcond=None)[0]; sig = np.exp(X @ beta); st = sig * np.sqrt(D['tau']); z = D['d'] / st
        # tail calibration: logistic on a piecewise-linear basis in z, separately for early / middle / late
        cal = {}; pc = np.zeros(n); g = np.where(D['tau'] <= 240, 0, np.where(D['tau'] <= 540, 1, 2))
        for q in range(3):
            m = LogisticRegression(C=10.0, max_iter=3000).fit(zfeat(z[(g == q) & half]), D['Y'][(g == q) & half]); pc[(g == q) & ~half] = m.predict_proba(zfeat(z[(g == q) & ~half]))[:, 1]
            m2 = LogisticRegression(C=10.0, max_iter=3000).fit(zfeat(z[g == q]), D['Y'][g == q]); cal[q] = dict(w=m2.coef_[0].tolist(), b=float(m2.intercept_[0]))
        o = ~half; bg = (ndtr(z[o]) - D['Y'][o]) ** 2; bc = (pc[o] - D['Y'][o]) ** 2
        tails = [(lo, hi, float(D['Y'][o][(pc[o] >= lo) & (pc[o] < hi)].mean() - pc[o][(pc[o] >= lo) & (pc[o] < hi)].mean()) * 100, float(D['Y'][o][(ndtr(z[o]) >= lo) & (ndtr(z[o]) < hi)].mean() - ndtr(z[o])[(ndtr(z[o]) >= lo) & (ndtr(z[o]) < hi)].mean()) * 100) for lo, hi in ((0.9, 0.95), (0.95, 0.98), (0.98, 0.995), (0.02, 0.05), (0.05, 0.1))]
        print(f"{coin}: {n:,} synthetic rows; vol R2 (second half, fitted on first) {r2:.2f}; Brier second half: Gaussian {bg.mean():.4f}, calibrated {bc.mean():.4f}")
        print('   tail check, second half (outcome minus value, c): ' + '; '.join(f'{lo}-{hi}: calibrated {c:+.2f}, Gaussian {g_:+.2f}' for lo, hi, c, g_ in tails))
        # drift terms: does anything move the outcome beyond the calibrated value? residual on density-scaled moves (second half, calibrated on first half)
        zc = ndtri(np.clip(pc, 1e-4, 1 - 1e-4)); dens = np.exp(-zc ** 2 / 2) / np.sqrt(2 * np.pi); e = (D['Y'] - pc) * 100
        F = {'m60': dens * D['m60'] / st, 'm300': dens * D['m300'] / st, 'm900': dens * D['m900'] / st, 'm3600': dens * D['m3600'] / st, 'i60': dens * D['i60'], 'i300': dens * D['i300'], 'i900': dens * D['i900'],
             'b60': dens * D['b60'] / st, 'b300': dens * D['b300'] / st, 'bi60': dens * D['bi60']}
        out = []
        for nme, x in F.items():
            x = x[o] - x[o].mean(); bb = (x * e[o]).sum() / (x * x).sum(); u, inv = np.unique(D['slot'][o] // 900, return_inverse=True); s = np.bincount(inv, x * (e[o] - bb * x)); out.append(f'{nme} {bb:+.2f} (t {bb / (np.sqrt((s ** 2).sum()) / (x * x).sum()):+.1f}, {bb * x.std():+.2f}c/sd)')
        print('   drift terms (second half): ' + '; '.join(out))
        law[coin] = dict(vol=beta.tolist(), cal=cal)
    fn = 'law.json' if tag == 'PRE' else f'law-{tag}.json'; json.dump(dict(zk=ZK.tolist(), law=law, fitted_on=[str(a), str(b)]), open(f'{OUT}/{fn}', 'w')); print('saved', fn)

if __name__ == '__main__': fit(sys.argv[2] if len(sys.argv) > 2 else 'PRE')
