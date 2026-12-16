"""Deep resting orders on Kalshi 15-minute windows: filled only by sweeps, with a worst-case rule
for the fast pack. SIMULATION on the public tape (no order book in public history). DESIGN set.

  deepmaker.py COIN

Every 250 ms we rest a yes bid D cents under the bid proxy and a yes ask D cents over the ask
proxy (proxies: last taker-sell and taker-buy prices, seen 50 ms late, each within 15 s).
Fills, per 250 ms interval and side, one contract:
  tape   a real taker trades strictly through our price in the interval;
  pack   no such trade, but Binance moved over the trailing 100 ms by enough that hitting us
         would pay a fast taker more than the fee (density x move / (vol x sqrt(time left)) beyond
         our distance from mid plus fee). Assumed always to happen: worst case.
Result: side x (price 5-30 s later - our price), and side x (settlement - our price); fee 0.
"""
import sys, os, json, datetime as dt
import numpy as np
from scipy.special import ndtri
from scipy.stats import norm
from fetch import OUT, SETS
from delay import load_binance

coin = sys.argv[1]; a, b = SETS['DESIGN']; STEP = 250_000
bt, bp = load_binance(coin, 'DESIGN'); bt_us = (bt * 1000).astype('i8'); lbp = np.log(bp)
g0 = int(a.timestamp()) - 400; gs = np.arange(g0, int(b.timestamp()) + 1); pg = lbp[np.clip(np.searchsorted(bt, gs * 1000.0, 'right') - 1, 0, None)]
r1 = np.diff(pg, prepend=pg[0]); c2 = np.r_[0, np.cumsum(r1 ** 2)]
# largest up and down move of Binance over a trailing 100 ms, per 250 ms interval (computed on the trade stream)
i100 = np.clip(np.searchsorted(bt, bt - 100.0, 'right') - 1, 0, None); mv = lbp - lbp[i100]
R = {D: [] for D in (1, 2, 3, 4, 6)}
ms = sorted(json.load(open(f'{OUT}/{coin}/markets-DESIGN.json')), key=lambda m: m['close_time']); nwin = 0
for w, m in enumerate(ms):
    f = f"{OUT}/{coin}/{m['ticker']}.npz"
    if not os.path.exists(f) or m['result'] not in ('yes', 'no'): continue
    z = np.load(f); t, p, c, y = z['t'], z['p'].astype(float), z['c'].astype(float), z['y']
    if len(t) < 200: continue
    nwin += 1; cl = int(dt.datetime.fromisoformat(m['close_time'].replace('Z', '+00:00')).timestamp()); op = cl - 900; Y = float(m['result'] == 'yes')
    T = np.arange((op + 20) * 1_000_000, (cl - 90) * 1_000_000, STEP); n = len(T)
    def last(tt, pp):
        i = np.searchsorted(tt, T - 50_000, 'right') - 1; ok = (i >= 0) & (T - tt[np.clip(i, 0, None)] <= 15_000_000); return np.where(ok, pp[np.clip(i, 0, None)], np.nan)
    ask, bid = last(t[y], p[y]), last(t[~y], p[~y]); mid = (ask + bid) / 2; good = np.isfinite(mid) & (ask - bid > -0.011) & (ask - bid < 0.06) & (mid > 0.05) & (mid < 0.95)
    def ext(tt, pp, fn, fill):
        i0 = np.searchsorted(tt, T, 'right'); i1 = np.searchsorted(tt, T + STEP, 'right'); out = np.full(n, fill); k = i1 > i0
        if k.any() and len(pp): idx = np.flatnonzero(k); out[idx] = fn.reduceat(np.r_[pp, fill], np.c_[i0[idx], i1[idx]].ravel())[::2]
        return out
    hi = ext(t[y], p[y], np.maximum, -1.0); lo = ext(t[~y], p[~y], np.minimum, 2.0)      # highest taker-buy, lowest taker-sell price in the interval
    j0 = np.searchsorted(bt_us, T, 'right'); j1 = np.searchsorted(bt_us, T + STEP, 'right'); up = np.zeros(n); dn = np.zeros(n); k = j1 > j0; idx = np.flatnonzero(k)
    if len(idx): up[idx] = np.maximum.reduceat(np.r_[mv, 0], np.c_[j0[idx], j1[idx]].ravel())[::2]; dn[idx] = np.minimum.reduceat(np.r_[mv, 0], np.c_[j0[idx], j1[idx]].ravel())[::2]
    sec = T // 1_000_000 - g0; vol = np.sqrt((c2[sec] - c2[sec - 300]) / 300.0) + 1e-9; tau = cl - T / 1e6
    dens = norm.pdf(ndtri(np.clip(mid, 0.01, 0.99))); shift = dens / (vol * np.sqrt(np.maximum(tau - 40, 20))) * 100      # cents per unit log move
    cs = np.r_[0, np.cumsum(c)]; cps = np.r_[0, np.cumsum(c * p)]; A = np.searchsorted(t, T + STEP + 5_000_000); B = np.searchsorted(t, T + STEP + 30_000_000)
    with np.errstate(invalid='ignore', divide='ignore'): later = (cps[B] - cps[A]) / (cs[B] - cs[A])
    for D in R:
        La = ask + D / 100; Lb = bid - D / 100; fa = 7 * La * (1 - La); fb = 7 * Lb * (1 - Lb)
        tape_a = good & (hi > La + 1e-9); tape_b = good & (lo < Lb - 1e-9)
        pack_a = good & ~tape_a & (up * shift > (La - mid) * 100 + fa); pack_b = good & ~tape_b & (-dn * shift > (mid - Lb) * 100 + fb)
        for msk, px, sgn, kind in ((tape_a, La, -1, 0), (tape_b, Lb, 1, 0), (pack_a, La, -1, 1), (pack_b, Lb, 1, 1)):
            if msk.any(): R[D].append(np.c_[np.full(msk.sum(), w), np.full(msk.sum(), kind), sgn * (later[msk] - px[msk]) * 100, sgn * (Y - px[msk]) * 100, px[msk]])
days = nwin * 900 / 86400
print(f"{coin} DESIGN, SIMULATION on the tape, worst-case pack rule. {nwin} windows ({days:.2f} days). Cents per filled contract, fee 0, t by window.")
print(f"  {'D c':>4}{'fills':>10}{'kind':>8}{'fills/day':>11}{'to later price (t)':>21}{'to settlement (t)':>21}")
def st(v, w):
    g = np.isfinite(v); v, w = v[g], w[g].astype(int)
    if len(v) < 20: return np.nan, np.nan
    mm = v.mean(); s = np.bincount(w, v - mm); s = s[s != 0]; return mm, mm / (np.sqrt((s ** 2).sum()) / len(v))
for D, rows in R.items():
    X = np.concatenate(rows)
    for lab, k in (('tape', X[:, 1] == 0), ('pack', X[:, 1] == 1), ('all', X[:, 1] >= 0)):
        m1, t1 = st(X[k, 2], X[k, 0]); m2, t2 = st(X[k, 3], X[k, 0]); print(f"  {D:>4}{k.sum():>10,}{lab:>8}{k.sum() / days:>11,.0f}{m1:>+13.2f} ({t1:>+5.1f}){m2:>+13.2f} ({t2:>+5.1f})")
