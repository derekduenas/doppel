"""Generated from the minute-model study file of the same name (see gen notes in RESULT.md): point-price settlement (5 s mean of the perp at the window marks), market hours, gold as the companion series."""
import mcfg
"""Rule definitions and scoring for the minute-level model. A rule is a dict of fixed numbers; trades() and score()
are the only code path used for DISCOVERY and for every test set, so freezing a rule freezes its code.

  rules.py SET[,SET...] '{"name": "fav", "lo": 0.95, "hi": 0.98, "gap": -0.01, "tmin": 180, "tmax": 840}'
  rules.py SET[,SET...] '{"name": "blend", "c": [c0, c_mid, c_law], "margin": 0.01, "tmin": 180, "tmax": 840}'

"fav" (favourite with the law): at a decision minute with tmin <= time left <= tmax, take the side whose taker price q
(ask for yes, 1 - bid for no) is in [lo, hi], if the spot-only law's probability for that side minus q is at least gap.
"blend": p* = logistic(c0 + c_mid logit(mid) + c_law logit(law)); buy yes if p* - ask - fee >= margin, sell yes if
(1 - p*) - (1 - bid) - fee >= margin (fee in probability units).
Options: "delay" 0 (closing quote of the decision minute), 1 (closing quote one minute later), "worst" (worst quote of the
next minute); "kind" taker (default) or maker.
The law for an archive month A<month> is law-L<month>.json, fitted by law.py on the 38 days of spot before that month.
"""
import sys, json, numpy as np
from mlib import *
from fetchmin import SETS

lg = lambda p: np.log(np.clip(p, 0.004, 0.996) / (1 - np.clip(p, 0.004, 0.996)))

def signals(D, pc, R):
    t = (D['tau'] >= R['tmin']) & (D['tau'] <= R['tmax'])
    if R['name'] == 'blend':
        c = R['c']; p = 1 / (1 + np.exp(-(c[0] + c[1] * lg(D['mid']) + c[2] * lg(pc))))
        by = t & (p - D['ask'] - fee(D['ask']) / 100 >= R['margin']); sn = t & ((1 - p) - (1 - D['bid']) - fee(D['bid']) / 100 >= R['margin'])
        return by, sn & ~by
    qy = D['ask']; qn = 1 - D['bid']
    by = t & (qy >= R['lo']) & (qy <= R['hi']) & (pc - qy >= R['gap']); sn = t & (qn >= R['lo']) & (qn <= R['hi']) & ((1 - pc) - qn >= R['gap'])
    return by, sn & ~by

def boot(v, g, n=4000, seed=1):
    """slot-cluster bootstrap of the mean. Returns percentiles of the resampled mean, the share of resampled means <= 0, and the
    studentized (bootstrap-t) one-sided p-value: the share of resamples whose own t, measured from the sample mean, is at least the
    sample's t. The last one is the test: it stays honest when losses are rare and large, where the plain t runs high."""
    u, inv = np.unique(g, return_inverse=True); s = np.bincount(inv, v); c = np.bincount(inv).astype(float); rng = np.random.default_rng(seed); k = len(u); m = np.empty(n); ts = np.empty(n)
    m0 = s.sum() / c.sum(); t0 = m0 / (np.sqrt(((s - m0 * c) ** 2).sum()) / c.sum()); step = max(1, min(500, int(4e6 // k)))
    for i in range(0, n, step):
        idx = rng.integers(0, k, (min(step, n - i), k)); S = s[idx]; C = c[idx]; cs = C.sum(1); mm = S.sum(1) / cs
        se = np.sqrt(((S - mm[:, None] * C) ** 2).sum(1)) / cs; m[i:i + step] = mm; ts[i:i + step] = (mm - m0) / np.where(se > 0, se, np.inf)
    return np.percentile(m, [0.05, 0.5, 2.5, 97.5, 99.5, 99.95]), float((m <= 0).mean()), float((ts >= t0).mean())

def trades(name, R):
    """every trade the rule makes in one set: result (c), slot (cluster), coin, time left, month label."""
    D = load(name); sig, z, pc = law_apply(D, law_file(name)); ok = np.isfinite(pc); D = {k: v[ok] for k, v in D.items()}; pc = pc[ok]
    by, sn = signals(D, pc, R); fe = (lambda p: np.ceil(fee(p) - 1e-9)) if R.get('fee1') else fee      # fee1: fee rounded up to a whole cent per contract (one-contract orders)
    pnl, r, g, ix = taker(D, by, sn, R.get('delay', 0), fe, bool(R.get('cent'))) if R.get('kind', 'taker') == 'taker' else maker(D, by, sn)
    nb = int(by.sum()) if R.get('kind', 'taker') == 'taker' else 0; q = np.r_[D['ask'][ix[:nb]], 1 - D['bid'][ix[nb:]]] if R.get('kind', 'taker') == 'taker' and not R.get('delay') else np.full(len(pnl), np.nan)
    return dict(pnl=pnl, slot=g, coin=D['coin'][ix], tau=D['tau'][ix], set=np.full(len(pnl), name), q=q)

def score(names, R, verbose=True, nboot=4000):
    T = [trades(n, R) for n in names]; T = {k: np.concatenate([t[k] for t in T]) for k in T[0]}; pnl, g = T['pnl'], T['slot']
    m, t, n = clus(pnl, g); ci, p0, pt = boot(pnl, g, nboot) if len(pnl) >= 30 else ([np.nan] * 6, np.nan, np.nan)
    out = dict(rule=R, sets=list(names), trades=int(len(pnl)), slots=int(n), mean_c=float(m), t_slot=float(t), boot_ci95=[float(ci[2]), float(ci[3])], boot_ci99=[float(ci[1]), float(ci[4])],
               boot_ci999=[float(ci[0]), float(ci[5])], boot_share_below_zero=p0, boot_t_p=pt, boot_resamples=nboot, losses=int((pnl < -50).sum()), win_rate=float((pnl > 0).mean()) if len(pnl) else float('nan'))
    if verbose:
        print(f"{','.join(names)}  {R}"); print(f"  trades {len(pnl):,} in {n:,} slots; mean {m:+.3f} c per contract, t {t:+.2f} (slot-clustered); bootstrap 95% [{ci[2]:+.2f}, {ci[3]:+.2f}], 99% [{ci[1]:+.2f}, {ci[4]:+.2f}], 99.9% [{ci[0]:+.2f}, {ci[5]:+.2f}], share of {nboot:,} resamples <= 0: {p0:.5f}; bootstrap-t one-sided p {pt:.5f}")
        print(f"  win rate {out['win_rate'] * 100:.1f}%, trades losing more than 50 c: {out['losses']:,}")
        if np.isfinite(T['q']).any(): sub = np.abs(T['q'] * 100 - np.round(T['q'] * 100)) > 1e-6; out['subpenny_share'] = float(sub.mean()); print(f"  entries at a sub-penny price: {sub.mean() * 100:.1f}%; mean price paid {np.nanmean(T['q']) * 100:.2f} c")
        cl = lambda k: clus(pnl[k], g[k]); coin, tau = T['coin'], T['tau']
        print('  by coin: ' + '; '.join(f"{COINS[int(c)]} {cl(coin == c)[0]:+.2f} (t {cl(coin == c)[1]:+.1f}, n {int((coin == c).sum())})" for c in np.unique(coin)))
        if len(names) > 1: print('  by set: ' + '; '.join(f"{s} {cl(T['set'] == s)[0]:+.2f} (t {cl(T['set'] == s)[1]:+.1f}, n {int((T['set'] == s).sum())})" for s in names))
        else: wk = (g - int(SETS[names[0]][0].timestamp())) // (7 * 86400); print('  by week: ' + '; '.join(f"w{int(w)} {cl(wk == w)[0]:+.2f} (t {cl(wk == w)[1]:+.1f})" for w in np.unique(wk)))
        print('  by time left: ' + '; '.join(f"{a}-{b}s {cl((tau >= a) & (tau < b))[0]:+.2f} (t {cl((tau >= a) & (tau < b))[1]:+.1f})" for a, b in ((180, 360), (360, 540), (540, 900))))
        key = g * 10 + coin; o = np.lexsort((-tau, key)); f1 = np.r_[True, key[o][1:] != key[o][:-1]]; m1, t1, n1 = clus(pnl[o][f1], g[o][f1])     # one trade per (slot, coin): the first signal only
        pt1 = boot(pnl[o][f1], g[o][f1], nboot)[2] if f1.sum() >= 30 else np.nan; out.update(first_trades=int(f1.sum()), first_mean_c=float(m1), first_t=float(t1), first_boot_t_p=pt1)
        print(f"  first signal per window and coin only: trades {int(f1.sum()):,}, mean {m1:+.3f} c, t {t1:+.2f}, bootstrap-t one-sided p {pt1:.5f}")
    return out

if __name__ == '__main__': score(sys.argv[1].split(','), json.loads(sys.argv[2]))
