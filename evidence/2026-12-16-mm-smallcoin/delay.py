"""Who is paid among Kalshi takers, by how long after a Binance move they trade. MEASUREMENT of
public trades (no orders simulated). Exchange clocks on both sides.

  delay.py COIN [SET] [bp=5] [win=500] [quiet=2000] [pmin=0.05] [pmax=0.95] [trig=BTC] [led=1.5]

trig= names another coin whose Binance move is the trigger (cross-coin test).

Trigger: Binance futures price moved at least `bp` basis points against its level `win` ms
earlier, first such moment after `quiet` ms with none. Taker result per contract, in cents:
side x (outcome - price) x 100 - 7 x p x (1 - p). "Later price" marks to the volume-weighted
trade price 5 to 30 s later instead of the outcome.
"""
import sys, os, json, glob, datetime as dt
import numpy as np
from fetch import OUT, SETS

def args():
    coin = sys.argv[1]; name = 'DESIGN'; kw = dict(bp=5.0, win=500, quiet=2000, pmin=0.05, pmax=0.95, trig='', led=0.0)
    for a in sys.argv[2:]:
        if '=' in a: k, v = a.split('='); kw[k] = v if k == 'trig' else float(v)
        else: name = a
    return coin, name, kw

def load_binance(coin, name):
    if coin.startswith('CB'):                 # Coinbase spot trades, microsecond exchange time kept as fractional ms
        z = np.load(f"{OUT}/cb/{coin[2:]}-USD-{name}.npz"); return z['t'] / 1000.0, z['p']
    a, b = SETS[name]; T, P = [], []; d = a
    while d < b:
        z = np.load(f"{OUT}/bn/{coin}USDT-{d.strftime('%Y-%m-%d')}.npz"); T.append(z['t']); P.append(z['p']); d += dt.timedelta(days=1)
    t = np.concatenate(T); p = np.concatenate(P); o = np.argsort(t, kind='stable'); return t[o], p[o]

def triggers(t, p, bp, win, quiet):
    i = np.searchsorted(t, t - win, 'right') - 1; ok = i >= 0
    r = np.zeros(len(t)); r[ok] = np.log(p[ok] / p[i[ok]]) * 1e4
    c = np.flatnonzero(np.abs(r) >= bp)
    keep = np.r_[True, np.diff(t[c]) > quiet]
    c = c[keep]; return np.round(t[c] * 1000).astype('i8'), np.sign(r[c])          # microseconds, direction

def load_kalshi(coin, name, pmin, pmax):
    ms = json.load(open(f'{OUT}/{coin}/markets-{name}.json')); rows = []
    for w, m in enumerate(ms):
        f = f"{OUT}/{coin}/{m['ticker']}.npz"
        if not os.path.exists(f) or m['result'] not in ('yes', 'no'): continue
        z = np.load(f); t, p, c, y = z['t'], z['p'].astype(float), z['c'].astype(float), z['y']
        if not len(t): continue
        cl = int(dt.datetime.fromisoformat(m['close_time'].replace('Z', '+00:00')).timestamp()) * 1_000_000
        op = cl - 900_000_000
        cs = np.r_[0, np.cumsum(c)]; cps = np.r_[0, np.cumsum(c * p)]
        a = np.searchsorted(t, t + 5_000_000); b = np.searchsorted(t, t + 30_000_000)
        with np.errstate(invalid='ignore', divide='ignore'): later = (cps[b] - cps[a]) / (cs[b] - cs[a])
        k = (t >= op + 15_000_000) & (t <= cl - 90_000_000) & (p >= pmin) & (p <= pmax)
        R = 1.0 if m['result'] == 'yes' else 0.0; s = np.where(y, 1.0, -1.0)
        fee = 7 * p * (1 - p)
        rows.append(np.c_[t, s, c, s * (R - p) * 100 - fee, s * (later - p) * 100 - fee, np.full(len(t), w), fee, p][k])
    return np.concatenate(rows)

def line(lab, X, days):
    if not len(X): return f'  {lab:<22}  none'
    c = X[:, 2]; n = c.sum()
    def stat(col):
        v = X[:, col]; g = np.isfinite(v); m = (c[g] * v[g]).sum() / c[g].sum()
        w = X[g, 5].astype(int); num = np.bincount(w, c[g] * (v[g] - m)); num = num[num != 0]
        se = np.sqrt((num ** 2).sum()) / c[g].sum() if len(num) > 3 else np.nan
        return m, m / se if se else np.nan
    ms, ts = stat(3); ml, tl = stat(4)
    return (f'  {lab:<22}{len(X):>8}{n / days:>12,.0f}{np.average(X[:, 7], weights=c) * 100:>7.1f}{np.average(X[:, 6], weights=c):>6.2f}'
            f'{ml:>+8.2f} ({tl:>+5.1f}){ms:>+8.2f} ({ts:>+5.1f}){(c * X[:, 3]).sum() / 100 / days:>+10,.0f}')

if __name__ == '__main__':
    coin, name, kw = args(); a, b = SETS[name]
    src = kw['trig'] or coin; bt, bp_ = load_binance(src, name); tt, td = triggers(bt, bp_, kw['bp'], int(kw['win']), int(kw['quiet']))
    if kw['led'] and src.startswith('CB'):   # keep Coinbase-led moves: Binance futures moved under `led` bp the same way over the same win, as of the trigger time
        xt, xp = load_binance(src[2:], name); q = tt / 1000.0
        i1 = np.searchsorted(xt, q, 'right') - 1; i0 = np.searchsorted(xt, q - kw['win'], 'right') - 1
        rb = np.log(xp[np.clip(i1, 0, None)] / xp[np.clip(i0, 0, None)]) * 1e4 * td
        keep = rb < kw['led']; print(f"Coinbase-led filter: Binance moved under {kw['led']:g} bp the same way: kept {keep.sum():,} of {len(tt):,} triggers")
        tt, td = tt[keep], td[keep]
    K = load_kalshi(coin, name, kw['pmin'], kw['pmax']); t = K[:, 0]
    nw = len(np.unique(K[:, 5])); days = nw * 900 / 86400
    print(f"{coin} {name}, MEASUREMENT of public trades. {nw} windows ({days:.2f} days), {len(K):,} trades, {K[:, 2].sum() / days:,.0f} contracts/day, "
          f"price {kw['pmin']:.2f}-{kw['pmax']:.2f}, 15 s after open to 90 s before close.")
    print(f"Trigger: {src} (CB = Coinbase spot, else Binance futures) {kw['bp']:g} bp in {kw['win']:g} ms, first after {kw['quiet']:g} ms quiet: {len(tt):,} ({len(tt) / ((b - a).days):,.0f} a day)")
    hdr = f"  {'':<22}{'trades':>8}{'contr/day':>12}{'price':>7}{'fee':>6}{'later px c (t)':>16}{'settle c (t)':>16}{'$/day':>10}"
    print(hdr); print(line('all takers', K, days))
    j = np.searchsorted(tt, t, 'right') - 1
    dprev = np.where(j >= 0, t - tt[np.clip(j, 0, None)], 1e18) / 1000.0
    jn = np.clip(j + 1, 0, len(tt) - 1); dnext = np.where(j + 1 < len(tt), t - tt[jn], -1e18) / 1000.0
    usep = dprev < 5000; usen = (~usep) & (dnext > -1000)
    delay = np.where(usep, dprev, np.where(usen, dnext, np.nan)); dirn = np.where(usep, td[np.clip(j, 0, None)], np.where(usen, td[jn], 0.0))
    print(line('no trigger near', K[np.isnan(delay)], days))
    edges = [-1000, -500, -200, -100, -50, 0, 25, 50, 75, 100, 150, 200, 300, 500, 1000, 2000, 5000]
    if os.environ.get('FINE'): edges = list(range(-40, 141, 10))    # 10 ms bins around the trigger
    for lab, sgn in (('WITH the move', 1), ('AGAINST the move', -1)):
        print(f'\n takers trading {lab}, by ms after the trigger'); print(hdr)
        for lo, hi in zip(edges[:-1], edges[1:]):
            k = (delay >= lo) & (delay < hi) & (K[:, 1] * dirn == sgn); print(line(f'{lo:>6} to {hi:<6}', K[k], days))
        for lo, hi in ((0, 100), (100, 500), (100, 5000)):
            k = (delay >= lo) & (delay < hi) & (K[:, 1] * dirn == sgn); print(line(f'SUM {lo} to {hi}', K[k], days))
