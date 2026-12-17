"""Generated from the minute-model study file of the same name (see gen notes in RESULT.md): point-price settlement (5 s mean of the perp at the window marks), market hours, gold as the companion series."""
import mcfg
"""Decision panel for the minute-level outcome model: one row per (coin, window, minute).

  panel.py SET            -> {OUT}/panel-{SET}.npz     (SET fixed in the prereg; guard in fetchmin)

Decision at the end of candle j (j = 0..13), time left tau = 840 .. 60 s. Spot is Binance 1-second
closes, used with a 1-second lag. The strike is the index average over the 60 s before the open, so
the gap between it and Binance's own average over the same 60 s gives the basis for that window.
"""
import sys, os, glob, datetime as dt
import numpy as np
from scipy.special import ndtr, ndtri
from fetchmin import OUT, SETS, guard

SYM = {'GOLD': 'XAUUSDT', 'SILVER': 'XAGUSDT'}

def spot(sym, a, b):
    t0 = int((a - dt.timedelta(days=2)).timestamp()); n = int(b.timestamp()) - t0 + 86400
    c = np.full(n, np.nan); v = np.zeros(n, 'f4'); tb = np.zeros(n, 'f4')
    lo = (a - dt.timedelta(days=3)).strftime('%Y-%m-%d'); hi = (b + dt.timedelta(days=1)).strftime('%Y-%m-%d')
    for f in sorted(glob.glob(f'{OUT}/s-{sym}-*.npz')):
        if not lo <= f[-14:-4] <= hi: continue
        z = np.load(f); i = z['t'] - t0; k = (i >= 0) & (i < n); c[i[k]] = z['c'][k]; v[i[k]] = z['v'][k]; tb[i[k]] = z['tb'][k]
    ok = np.isfinite(c); idx = np.where(ok, np.arange(n), 0); np.maximum.accumulate(idx, out=idx); c = c[idx]     # forward fill
    lp = np.log(c); r5 = np.zeros(n); r5[5:] = lp[5:] - lp[:-5]; q = np.r_[0, np.cumsum(np.where(np.arange(n) % 5 == 0, r5 ** 2, 0))]   # 5-second returns
    cn = np.r_[0, np.cumsum(ok)]                                             # count of seconds that have a real observation
    return dict(t0=t0, lp=lp, q=q, cn=cn, cv=np.r_[0, np.cumsum(v.astype('f8'))], cb=np.r_[0, np.cumsum(tb.astype('f8'))], cl=np.r_[0, np.cumsum(lp)])

def fresh(X, T):
    """spot-gap rule: a real observation in the 60 s before the decision, and real observations in at least half of the 4 hours before it."""
    i = T - X['t0'] - 1; return ((X['cn'][i] - X['cn'][i - 60]) >= 1) & ((X['cn'][i] - X['cn'][i - 14400]) >= 7200)

def build(name):
    guard(name); a, b = SETS[name]; btc = spot('XAUUSDT', a, b); rows = []
    for ci, (coin, sym) in enumerate(SYM.items()):
        kf = f'{OUT}/k-{coin}-{name}.npz'
        if not os.path.exists(kf) or not os.path.exists(f"{OUT}/s-{sym}-{a.strftime('%Y-%m-%d')}.npz"): print('skip', coin); continue
        K = np.load(kf); S = spot(sym, a, b); n = len(K['close']); op = K['close'] - 900
        def at(X, T): return X['lp'][T - X['t0'] - 2]                       # log price known 1 s before T
        def rv(X, T, h): return np.sqrt(np.maximum(X['q'][T - X['t0'] - 1] - X['q'][T - X['t0'] - 1 - h], 1e-14) / h)   # per sqrt(second)
        def avg(X, T0, T1): return (X['cl'][T1 - X['t0']] - X['cl'][T0 - X['t0']]) / (T1 - T0)   # mean log price over closes in [T0, T1)
        basis = np.log(K['strike']) - avg(S, op - 5, op); bas_end = np.log(K['expv']) - avg(S, K['close'] - 5, K['close'])
        for j in range(14):
            T = op + 60 * (j + 1); tau = 900 - 60 * (j + 1)
            bid, ask = K['bid'][:, j], K['ask'][:, j]; mid = (bid + ask) / 2
            pm = lambda X, lag: (K[X][:, j - lag] if j - lag >= 0 else np.full(n, np.nan))
            midp1 = (pm('bid', 1) + pm('ask', 1)) / 2; midp3 = (pm('bid', 3) + pm('ask', 3)) / 2
            lpT = at(S, T); d = np.where(fresh(S, T) & fresh(btc, T) & fresh(S, op), lpT + basis - np.log(K['strike']), np.nan)   # rows that fail the spot-gap rule are dropped by lib.load
            def mom(X, h): return X['lp'][T - X['t0'] - 2] - X['lp'][T - X['t0'] - 2 - h]
            def imb(X, h):
                i1 = T - X['t0'] - 1; vv = X['cv'][i1] - X['cv'][i1 - h]; return (X['cb'][i1] - X['cb'][i1 - h]) / np.maximum(vv, 1e-12) - 0.5
            def volu(X, h): i1 = T - X['t0'] - 1; return X['cv'][i1] - X['cv'][i1 - h]
            nxt_lo = K['px_lo'][:, j + 1]; nxt_hi = K['px_hi'][:, j + 1]
            rows.append(dict(coin=np.full(n, ci), slot=K['close'], j=np.full(n, j), tau=np.full(n, float(tau)), Y=K['yes'].astype(float),
                bid=bid, ask=ask, mid=mid, dmid1=mid - midp1, dmid3=mid - midp3, kvol=K['vol'][:, j], kcum=np.nansum(K['vol'][:, :j + 1], 1), oi=K['oi'][:, j],
                pxm=K['px_mean'][:, j], px=K['px'][:, j], pxhi=K['px_hi'][:, j], pxlo=K['px_lo'][:, j],
                fill_buy=(nxt_lo < bid - 1e-9), fill_sell=(nxt_hi > ask + 1e-9), mid_next=(K['bid'][:, j + 1] + K['ask'][:, j + 1]) / 2,
                bid_next=K['bid'][:, j + 1], ask_next=K['ask'][:, j + 1], ask_hi_next=K['ask_hi'][:, j + 1], bid_lo_next=K['bid_lo'][:, j + 1],
                d=d, rv60=rv(S, T, 60), rv300=rv(S, T, 300), rv900=rv(S, T, 900), rv3600=rv(S, T, 3600), rv14400=rv(S, T, 14400),
                m60=mom(S, 60), m300=mom(S, 300), m900=mom(S, 900), m3600=mom(S, 3600), i60=imb(S, 60), i300=imb(S, 300), i900=imb(S, 900),
                sv60=volu(S, 60), sv900=volu(S, 900), sv14400=volu(S, 14400),
                b60=mom(btc, 60), b300=mom(btc, 300), b900=mom(btc, 900), brv300=rv(btc, T, 300), brv3600=rv(btc, T, 3600), bi60=imb(btc, 60), bi300=imb(btc, 300),
                rT=np.log(K['expv']) - (lpT + basis), r1n=at(S, T + 60) - lpT, fut_rv=np.sqrt(np.maximum(S['q'][K['close'] - S['t0']] - S['q'][T - S['t0']], 1e-14) / tau),
                basis=basis, bas_drift=bas_end - basis, hour=((T % 86400) / 3600.0)))
        print(coin, n, 'windows; basis sd bp', round(float(np.nanstd(basis)) * 1e4, 2), 'basis drift over window sd bp', round(float(np.nanstd(bas_end - basis)) * 1e4, 2),
              '; result matches expv>=strike', round(float(np.mean((K['expv'] >= K['strike']) == K['yes'])), 4), flush=True)
    D = {k: np.concatenate([r[k] for r in rows]) for k in rows[0]}; np.savez_compressed(f'{OUT}/panel-{name}.npz', **D); print('rows', len(D['Y']))

if __name__ == '__main__': build(sys.argv[1])
