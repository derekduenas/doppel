"""Rule definitions and scoring for the minute-level model. A rule is a dict of fixed numbers; score() is the
only code path used for both DISCOVERY and VALIDATION, so freezing a rule freezes its code.

  rules.py SET '{"name": ..., "lo": 0.90, "hi": 0.98, "gap": 0.0, "tmin": 180, "tmax": 840, "kind": "taker"}'

Rule "favourite with the law": at a decision minute with tmin <= time left <= tmax, take the side whose
taker price q (ask for yes, 1 - bid for no) is in [lo, hi], if the spot-only law's probability for that
side minus q is at least gap (in probability). Taker pays q plus the fee; maker rests at the other quote.
"""
import sys, json, numpy as np
from lib import *

def signals(D, pc, R):
    qy = D['ask']; qn = 1 - D['bid']; t = (D['tau'] >= R['tmin']) & (D['tau'] <= R['tmax'])
    by = t & (qy >= R['lo']) & (qy <= R['hi']) & (pc - qy >= R['gap']); sn = t & (qn >= R['lo']) & (qn <= R['hi']) & ((1 - pc) - qn >= R['gap'])
    if 'zmin' in R: zz = np.abs(R['_z']); by &= zz >= R['zmin']; sn &= zz >= R['zmin']
    return by, sn & ~by

def boot(v, g, n=4000, seed=1):
    u, inv = np.unique(g, return_inverse=True); s = np.bincount(inv, v); c = np.bincount(inv); rng = np.random.default_rng(seed); k = len(u)
    idx = rng.integers(0, k, (n, k)); m = s[idx].sum(1) / c[idx].sum(1); return np.percentile(m, [0.5, 2.5, 97.5, 99.5]), float((m <= 0).mean())

def score(name, R, verbose=True):
    D = load(name); sig, z, pc = law_apply(D); ok = np.isfinite(pc); D = {k: v[ok] for k, v in D.items()}; sig, z, pc = sig[ok], z[ok], pc[ok]; R = dict(R, _z=z)
    by, sn = signals(D, pc, R); fn = taker if R.get('kind', 'taker') == 'taker' else maker; pnl, r, g, ix = fn(D, by, sn)
    m, t, n = clus(pnl, g); ci, p0 = boot(pnl, g); stake = np.r_[D['ask'][by], 1 - D['bid'][sn]] if fn is taker else None
    out = dict(rule={k: v for k, v in R.items() if k != '_z'}, set=name, trades=int(len(pnl)), slots=int(n), mean_c=float(m), t_slot=float(t), boot_ci95=[float(ci[1]), float(ci[2])], boot_ci99=[float(ci[0]), float(ci[3])],
               boot_share_below_zero=p0, losses=int((pnl < -50).sum()), win_rate=float((pnl > 0).mean()))
    if verbose:
        print(f"{name}  {out['rule']}"); print(f"  trades {len(pnl):,} in {n:,} slots; mean {m:+.3f} c per contract, t {t:+.2f} (slot-clustered); bootstrap 95% [{ci[1]:+.2f}, {ci[2]:+.2f}], 99% [{ci[0]:+.2f}, {ci[3]:+.2f}], share of resamples <= 0: {p0:.4f}")
        print(f"  win rate {out['win_rate'] * 100:.1f}%, losing trades {out['losses']:,}" + (f", mean price paid {stake.mean() * 100:.1f} c" if stake is not None else ''))
        coin = D['coin'][ix]; wk = (g - SETS_START[name]) // (7 * 86400); tau = D['tau'][ix]
        print('  by coin: ' + '; '.join(f"{COINS[int(c)]} {clus(pnl[coin == c], g[coin == c])[0]:+.2f} (t {clus(pnl[coin == c], g[coin == c])[1]:+.1f}, n {int((coin == c).sum())})" for c in np.unique(coin)))
        print('  by week: ' + '; '.join(f"w{int(w)} {clus(pnl[wk == w], g[wk == w])[0]:+.2f} (t {clus(pnl[wk == w], g[wk == w])[1]:+.1f})" for w in np.unique(wk)))
        print('  by time left: ' + '; '.join(f"{a}-{b}s {clus(pnl[(tau >= a) & (tau < b)], g[(tau >= a) & (tau < b)])[0]:+.2f} (t {clus(pnl[(tau >= a) & (tau < b)], g[(tau >= a) & (tau < b)])[1]:+.1f})" for a, b in ((60, 180), (180, 360), (360, 540), (540, 900))))
        first = np.r_[True, g[1:] != g[:-1]] if False else None
        # one trade per (slot, coin): the first signal only
        key = g * 10 + coin; o = np.lexsort((-tau, key)); f1 = np.r_[True, key[o][1:] != key[o][:-1]]; p1 = pnl[o][f1]; g1 = g[o][f1]; m1, t1, n1 = clus(p1, g1)
        print(f"  first signal per window and coin only: trades {len(p1):,}, mean {m1:+.3f} c, t {t1:+.2f}")
    return out
from fetchmin import SETS
SETS_START = {k: int(v[0].timestamp()) for k, v in SETS.items()}
if __name__ == '__main__': score(sys.argv[1], json.loads(sys.argv[2]))
