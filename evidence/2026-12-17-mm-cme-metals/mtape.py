"""Who gets paid on the gold tape? DISCOVERY only, every third window (public trades, one request per page).
  mtape.py fetch -> {OUT}/tape-GOLD-DISCOVERY.npz ; mtape.py stats"""
import mcfg, sys, os, time, json, urllib.request, urllib.error, datetime as dt, concurrent.futures as cf, numpy as np
from fetchmin import OUT
from mlib import fee, clus
B = 'https://api.elections.kalshi.com/trade-api/v2'; STEP = 3
def get(u):
    for k in range(200):
        try:
            with urllib.request.urlopen(urllib.request.Request(B + u, headers={'User-Agent': 'research-client'}), timeout=30) as r: return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (400, 404): return {}
            time.sleep(min(6, 0.4 + 0.3 * k))
        except Exception: time.sleep(min(6, 0.4 + 0.3 * k))
    raise SystemExit('gave up: ' + u)
def fetch():
    K = np.load(f'{OUT}/k-GOLD-DISCOVERY.npz'); jobs = [(i, str(K['ticker'][i])) for i in range(0, len(K['ticker']), STEP)]
    def one(job):
        i, t = job; rows, cur = [], ''
        while True:
            j = get(f'/markets/trades?ticker={t}&limit=1000' + (f'&cursor={cur}' if cur else '')); tr = j.get('trades', [])
            rows += [(i, dt.datetime.fromisoformat(x['created_time'].replace('Z', '+00:00')).timestamp(), float(x['yes_price_dollars']), float(x['count_fp']), 1.0 if x['taker_side'] == 'yes' else -1.0) for x in tr]
            cur = j.get('cursor') or ''; time.sleep(0.05)
            if not cur or not tr: return rows
    out, done = [], 0
    with cf.ThreadPoolExecutor(8) as ex:
        for rows in ex.map(one, jobs):
            out += rows; done += 1
            if done % 50 == 0: print(done, '/', len(jobs), 'trades', len(out), flush=True)
    A = np.array(out, float).reshape(-1, 5); np.savez_compressed(f'{OUT}/tape-GOLD-DISCOVERY.npz', w=A[:, 0].astype('i4'), t=A[:, 1], price=A[:, 2], n=A[:, 3], side=A[:, 4].astype('i1')); print('done', len(A), flush=True)
def stats():
    K = np.load(f'{OUT}/k-GOLD-DISCOVERY.npz'); T = np.load(f'{OUT}/tape-GOLD-DISCOVERY.npz'); w = T['w']; y = K['yes'][w].astype(float); n = T['n']; nd = 16.0 / STEP   # 16 trading days, one window in three
    pt = np.where(T['side'] > 0, T['price'], 1 - T['price']); win = np.where(T['side'] > 0, y, 1 - y); gross = (win - pt) * n; f_ = fee(pt) / 100 * n; tau = K['close'][w] - T['t']
    def line(lab, k):
        s = np.bincount(w[k], gross[k], minlength=len(K['yes'])); c = np.bincount(w[k], n[k], minlength=len(K['yes'])); u = c > 0; m = s.sum() / c.sum(); se = np.sqrt(((s[u] - m * c[u]) ** 2).sum()) / c.sum()
        return f"  {lab:<26} trades {k.sum():>9,}  contracts/day {n[k].sum() / nd:>12,.0f}  taker gross {m * 100:+.2f}c/contract (t {m / se:+.1f})  makers ${-gross[k].sum() / nd:>+10,.0f}/day  fees ${f_[k].sum() / nd:>9,.0f}/day"
    print(f"gold DISCOVERY tape, every {STEP}rd window: {len(n):,} trades in {len(np.unique(w)):,} windows; median trade {np.median(n):.0f} contracts; per-day figures scaled to all windows"); print(line('all', n > 0))
    print('by time left (s):'); [print(line(f'{a:.0f}-{b:.0f}', (tau > a) & (tau <= b))) for a, b in ((840, 900), (540, 840), (180, 540), (60, 180), (10, 60), (0, 10))]
    print('by price the taker paid:'); [print(line(f'{a:.2f}-{b:.2f}', (pt > a) & (pt <= b))) for a, b in ((0, 0.1), (0.1, 0.3), (0.3, 0.7), (0.7, 0.9), (0.9, 1.0))]
    print('by trade size:'); [print(line(f'{a:.0f}-{b:.0f}', (n > a) & (n <= b))) for a, b in ((0, 10), (10, 100), (100, 1000), (1000, 1e9))]
if __name__ == '__main__': {'fetch': fetch, 'stats': stats}[sys.argv[1]]()
