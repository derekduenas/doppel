"""All-variable outcome model for Kalshi 15-minute windows, tested as taker and as maker.
DESIGN set only. Public trades (Kalshi, Binance futures ETH and BTC, Coinbase spot); no order book
exists in public history, so quotes are proxies from the tape (stated below). SIMULATION where a
rule is applied; nothing here was traded.

  allvars.py panel COIN          build the 5-second decision panel -> {OUT}/{COIN}/panel-DESIGN.npz
  allvars.py model COIN          fit on the first 60% of windows, test on the last 40%

Decision times: every 5 s from 20 s after open to 60 s before close. Reference data is used as it
would be known 100 ms late. Quote proxies: ask = price of the last trade where the taker bought
yes, bid = price of the last trade where the taker sold yes (each within 15 s). Taker fills are
priced at what the NEXT real taker on that side paid (within 10 s), not at the proxy. Maker fill:
a resting bid at the bid proxy fills only if a later taker sells through it (strictly below) within
30 s; fee 0 for makers (series fee_type 'quadratic'). Taker fee 7 p (1 - p) cents.
"""
import sys, os, json, datetime as dt
import numpy as np
from math import erf
from fetch import OUT, SETS
from delay import load_binance

LAG = 100.0   # ms
FEATS = ['lgm', 'fair_gap', 'z', 'tau', 'spread', 'kf1', 'kf5', 'kf30', 'kf120', 'kvol30', 'r1', 'r5', 'r30', 'r120', 'bf1', 'bf5', 'bf30',
         'btc1', 'btc5', 'btc30', 'cbgap', 'vol', 'absz_tau', 'kf30_x_m', 'r30_x_tau', 'big30']

def grid(t, p, a, b, extra=None):
    """price (and cumulative extra) as known at each second boundary minus LAG."""
    g = np.arange(int(a.timestamp()) - 400, int(b.timestamp()) + 1) * 1000.0
    i = np.clip(np.searchsorted(t, g - LAG, 'right') - 1, 0, None); out = [g, p[i]]
    if extra is not None: cs = np.r_[0, np.cumsum(extra)]; out.append(cs[np.searchsorted(t, g - LAG, 'right')])
    return out

def panel(coin):
    a, b = SETS['DESIGN']; s0 = int(a.timestamp()) - 400
    def bn(c):
        t, p = load_binance(c, 'DESIGN'); Q, S = [], []; d = a
        while d < b:
            z = np.load(f"{OUT}/bn/{c}USDT-{d.strftime('%Y-%m-%d')}.npz"); Q.append(z['q']); S.append(z['sell']); d += dt.timedelta(days=1)
        q = np.concatenate(Q).astype(float); s = np.concatenate(S)
        return grid(t, p, a, b, np.where(s, -q, q)) + [grid(t, p, a, b, q)[2]]
    _, P, F, V = bn(coin); _, PB, _, _ = bn('BTC')
    ct, cp = load_binance('CB' + coin, 'DESIGN'); _, PC = grid(ct, cp, a, b)
    lp = np.log(P); r1 = np.diff(lp, prepend=lp[0]); c2 = np.r_[0, np.cumsum(r1 ** 2)]
    def ret(x, k, h): return np.log(x[k] / x[k - h])
    rows = []; ms = sorted(json.load(open(f'{OUT}/{coin}/markets-DESIGN.json')), key=lambda m: m['close_time'])
    for w, m in enumerate(ms):
        f = f"{OUT}/{coin}/{m['ticker']}.npz"
        if not os.path.exists(f) or m['result'] not in ('yes', 'no') or not m.get('floor_strike'): continue
        z = np.load(f); t, p, c, y = z['t'], z['p'].astype(float), z['c'].astype(float), z['y']
        if len(t) < 200: continue
        cl = int(dt.datetime.fromisoformat(m['close_time'].replace('Z', '+00:00')).timestamp()); op = cl - 900
        sec = np.arange(op + 20, cl - 60, 5); T = sec * 1_000_000; k = sec - s0
        ty, py = t[y], p[y]; tn, pn = t[~y], p[~y]
        def last(tt, pp):
            i = np.searchsorted(tt, T, 'right') - 1; ok = (i >= 0) & (T - tt[np.clip(i, 0, None)] <= 15_000_000)
            return np.where(ok, pp[np.clip(i, 0, None)], np.nan)
        def nxt(tt, pp):
            i = np.searchsorted(tt, T, 'right'); ok = (i < len(tt)); j = np.clip(i, 0, len(tt) - 1); ok &= (tt[j] - T <= 10_000_000)
            return np.where(ok, pp[j], np.nan)
        ask, bid = last(ty, py), last(tn, pn); an, bn_ = nxt(ty, py), nxt(tn, pn)
        # maker fill at the bid proxy: a later taker sells strictly below it within 30 s (and mirror for the ask)
        def through(tt, pp, px, sign):
            i0 = np.searchsorted(tt, T, 'right'); i1 = np.searchsorted(tt, T + 30_000_000, 'right'); out = np.zeros(len(T), bool)
            for n in range(len(T)):
                if i1[n] > i0[n] and np.isfinite(px[n]): out[n] = (sign * (pp[i0[n]:i1[n]] - px[n]) < -1e-9).any()
            return out
        fill_bid = through(tn, pn, bid, 1); fill_ask = through(ty, py, ask, -1)
        sv = np.where(y, c, -c); cs = np.r_[0, np.cumsum(sv)]; cv = np.r_[0, np.cumsum(c)]; cb = np.r_[0, np.cumsum(np.where(c >= 500, sv, 0))]
        def kf(h): return cs[np.searchsorted(t, T, 'right')] - cs[np.searchsorted(t, T - h * 1_000_000, 'right')]
        def kv(h): return cv[np.searchsorted(t, T, 'right')] - cv[np.searchsorted(t, T - h * 1_000_000, 'right')]
        v30 = kv(30) + 1.0; v120 = kv(120) + 1.0
        tau = (cl - sec).astype(float); vol = np.sqrt((c2[k] - c2[k - 300]) / 300.0) + 1e-9
        zed = np.log(PC[k] / float(m['floor_strike'])) / (vol * np.sqrt(np.maximum(tau - 40.0, 5.0)))
        fair = 0.5 * (1 + np.vectorize(erf)(zed / np.sqrt(2)))
        mid = (ask + bid) / 2; i60 = np.arange(len(T)) + 12; mid60 = np.where(i60 < len(T), mid[np.clip(i60, 0, len(T) - 1)], np.nan)
        bv = (V[k] - V[k - 300]) / 300.0 + 1e-9
        X = dict(w=np.full(len(T), w), Y=np.full(len(T), float(m['result'] == 'yes')), tau=tau, ask=ask, bid=bid, an=an, bn=bn_, mid=mid, mid60=mid60,
                 fill_bid=fill_bid, fill_ask=fill_ask, fair=fair, z=zed, vol=vol * 1e4, spread=ask - bid,
                 kf1=kf(1) / v30, kf5=kf(5) / v30, kf30=kf(30) / v30, kf120=kf(120) / v120, kvol30=np.log(v30), big30=(cb[np.searchsorted(t, T, 'right')] - cb[np.searchsorted(t, T - 30_000_000, 'right')]) / v30,
                 r1=ret(P, k, 1) / vol, r5=ret(P, k, 5) / vol, r30=ret(P, k, 30) / vol, r120=ret(P, k, 120) / vol,
                 bf1=(F[k] - F[k - 1]) / bv, bf5=(F[k] - F[k - 5]) / (5 * bv), bf30=(F[k] - F[k - 30]) / (30 * bv),
                 btc1=ret(PB, k, 1) / vol, btc5=ret(PB, k, 5) / vol, btc30=ret(PB, k, 30) / vol,
                 cbgap=(ret(P, k, 2) - ret(PC, k, 2)) / vol)
        rows.append(X)
    D = {k: np.concatenate([r[k] for r in rows]) for k in rows[0]}
    np.savez_compressed(f'{OUT}/{coin}/panel-DESIGN.npz', **D); print(coin, 'panel rows', len(D['w']), 'windows', len(rows))

def tstat(v, w):
    """mean and t by window cluster (sum of per-window totals)."""
    if len(v) < 5: return np.nan, np.nan
    u = np.unique(w); tot = np.array([v[w == x].sum() for x in u]); n = len(v); m = v.mean()
    se = np.sqrt(((tot - m * np.array([(w == x).sum() for x in u])) ** 2).sum()) / n
    return m, (m / se if se > 0 else np.nan)

def model(coin):
    from sklearn.linear_model import LogisticRegression
    from sklearn.ensemble import HistGradientBoostingClassifier
    D = dict(np.load(f'{OUT}/{coin}/panel-DESIGN.npz')); mid = np.clip(D['mid'], 0.01, 0.99)
    D['lgm'] = np.log(mid / (1 - mid)); D['fair_gap'] = D['fair'] - mid; D['absz_tau'] = np.abs(D['z']) * (D['tau'] < 240)
    D['kf30_x_m'] = D['kf30'] * (0.5 - np.abs(mid - 0.5)); D['r30_x_tau'] = D['r30'] * (D['tau'] < 240)
    ok = np.isfinite(D['mid']) & np.isfinite(D['an']) & np.isfinite(D['bn']) & (D['mid'] > 0.05) & (D['mid'] < 0.95) & (D['spread'] > -0.02) & (D['spread'] < 0.06)
    for f in FEATS: ok &= np.isfinite(D[f])
    D = {k: v[ok] for k, v in D.items()}; W = np.unique(D['w']); cut = W[int(len(W) * 0.6)]; tr = D['w'] < cut; te = ~tr
    X = np.c_[[np.clip(D[f], -8, 8) for f in FEATS]].T; mu, sd = X[tr].mean(0), X[tr].std(0) + 1e-9; Xs = (X - mu) / sd; Y = D['Y']
    print(f"{coin} DESIGN, SIMULATION on tape proxies. {len(W)} windows, {len(Y):,} decision rows; fit on first {int(tr.sum()):,} rows "
          f"({(W < cut).sum()} windows), tested on last {int(te.sum()):,} rows ({(W >= cut).sum()} windows).")
    base = LogisticRegression(C=1e6, max_iter=2000).fit(Xs[tr][:, :1], Y[tr])
    lr = LogisticRegression(C=0.05, max_iter=4000).fit(Xs[tr], Y[tr])
    gb = HistGradientBoostingClassifier(max_depth=3, max_iter=150, learning_rate=0.05, min_samples_leaf=400, l2_regularization=1.0).fit(Xs[tr], Y[tr])
    P = {'market mid': D['mid'], 'mid recalibrated': base.predict_proba(Xs[:, :1])[:, 1], 'all variables, linear': lr.predict_proba(Xs)[:, 1], 'all variables, trees': gb.predict_proba(Xs)[:, 1]}
    print('\n1. Does the model beat the market price at predicting the outcome? (test windows; Brier, lower is better)')
    b0 = (D['mid'][te] - Y[te]) ** 2
    for k, p in P.items():
        bk = (p[te] - Y[te]) ** 2; m, t = tstat(bk - b0, D['w'][te]); print(f"  {k:<24} Brier {bk.mean():.4f}   vs market {m:+.4f} (t {t:+.1f})")
    print('\n   largest linear weights (standardised):  ' + ', '.join(f'{FEATS[i]} {lr.coef_[0][i]:+.2f}' for i in np.argsort(-np.abs(lr.coef_[0]))[:8]))
    fee = lambda p: 7 * p * (1 - p)
    for name in ('all variables, linear', 'all variables, trees'):
        p = P[name]
        print(f'\n2. TAKER with "{name}": buy when model value beats the next real taker price by fee + margin. Cents per contract, 1 lot per signal.')
        print(f"  {'margin c':>9}{'set':>7}{'signals':>9}{'windows':>9}{'to settlement (t)':>20}{'to mid 60 s later (t)':>24}")
        for th in (0, 1, 2, 4):
            for lab, s in (('fit', tr), ('TEST', te)):
                eb = (p - D['an']) * 100 - fee(D['an']); es = (D['bn'] - p) * 100 - fee(D['bn'])
                buy = s & (eb > th); sell = s & (es > th) & ~buy
                pnl = np.r_[(Y[buy] - D['an'][buy]) * 100 - fee(D['an'][buy]), (D['bn'][sell] - Y[sell]) * 100 - fee(D['bn'][sell])]
                p60 = np.r_[(D['mid60'][buy] - D['an'][buy]) * 100 - fee(D['an'][buy]), (D['bn'][sell] - D['mid60'][sell]) * 100 - fee(D['bn'][sell])]
                ww = np.r_[D['w'][buy], D['w'][sell]]; g = np.isfinite(p60); m1, t1 = tstat(pnl, ww); m2, t2 = tstat(p60[g], ww[g])
                print(f"  {th:>9}{lab:>7}{len(pnl):>9,}{len(np.unique(ww)):>9}{m1:>+12.2f} ({t1:>+5.1f}){m2:>+16.2f} ({t2:>+5.1f})")
        print(f'\n3. MAKER with "{name}": rest at the bid (or ask) proxy on the side the model favours by the margin; filled only if traded through within 30 s; fee 0.')
        print(f"  {'margin c':>9}{'set':>7}{'quotes':>9}{'filled':>9}{'windows':>9}{'to settlement (t)':>20}{'to mid 60 s later (t)':>24}")
        for th in (-99, 0, 1, 2, 4):
            for lab, s in (('fit', tr), ('TEST', te)):
                qb = s & ((p - D['bid']) * 100 > th) & np.isfinite(D['bid']); qs = s & ((D['ask'] - p) * 100 > th) & np.isfinite(D['ask'])
                if th > -99: qs &= ~qb
                fb = qb & D['fill_bid'].astype(bool); fs = qs & D['fill_ask'].astype(bool)
                pnl = np.r_[(Y[fb] - D['bid'][fb]) * 100, (D['ask'][fs] - Y[fs]) * 100]; p60 = np.r_[(D['mid60'][fb] - D['bid'][fb]) * 100, (D['ask'][fs] - D['mid60'][fs]) * 100]
                ww = np.r_[D['w'][fb], D['w'][fs]]; g = np.isfinite(p60); m1, t1 = tstat(pnl, ww); m2, t2 = tstat(p60[g], ww[g])
                print(f"  {'any' if th == -99 else th:>9}{lab:>7}{int(qb.sum() + qs.sum()):>9,}{len(pnl):>9,}{len(np.unique(ww)):>9}{m1:>+12.2f} ({t1:>+5.1f}){m2:>+16.2f} ({t2:>+5.1f})")

if __name__ == '__main__':
    {'panel': panel, 'model': model}[sys.argv[1]](sys.argv[2])
