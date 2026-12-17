"""Kalshi perps public tape and 1-minute candles for DISCOVERY (2026-12-14 to 2026-12-17 UTC).
  ptape.py fetch TICKER   -> {OUT}/pt-TICKER.npz (t, price, n, side) and pc-TICKER.npz (minute end, bid, ask)
  ptape.py stats TICKER"""
import sys, os, json, time, urllib.request, urllib.error, datetime as dt, numpy as np
B = 'https://external-api.kalshi.com/trade-api/v2/margin'; OUT = '/tmp/claude-0/s/731705863877/scratchpad/perps'
T0 = int(dt.datetime(2026, 12, 14, tzinfo=dt.UTC).timestamp()); T1 = int(dt.datetime(2026, 12, 17, tzinfo=dt.UTC).timestamp())
def get(u):
    for k in range(60):
        try:
            with urllib.request.urlopen(urllib.request.Request(B + u, headers={'User-Agent': 'research-client'}), timeout=30) as r: return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (400, 404): return {'err': e.code}
            time.sleep(min(5, 0.3 + 0.3 * k))
        except Exception: time.sleep(1)
    raise SystemExit('gave up ' + u)
ts = lambda s: dt.datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp()
def fetch(tk):
    rows, cur, n = [], '', 0
    while True:
        j = get(f'/trades?ticker={tk}&limit=1000&max_ts={T1}&min_ts={T0}' + (f'&cursor={cur}' if cur else '')); tr = j.get('trades', [])
        for x in tr:
            t = ts(x['created_time'])
            if T0 <= t < T1 and not x.get('is_block_trade'): rows.append((t, float(x['price']), float(x['count']), 1.0 if x['taker_side'] == 'bid' else -1.0))
        cur = j.get('cursor') or ''; n += 1
        if n % 100 == 0: print(tk, 'pages', n, 'rows', len(rows), 'last', tr[-1]['created_time'] if tr else None, flush=True)
        if not cur or not tr or ts(tr[-1]['created_time']) < T0: break
    A = np.array(rows).reshape(-1, 4); A = A[np.argsort(A[:, 0], kind='stable')]; np.savez_compressed(f'{OUT}/pt-{tk}.npz', t=A[:, 0], price=A[:, 1], n=A[:, 2], side=A[:, 3])
    C = []
    for a in range(T0 - 60, T1 + 3600 * 2, 3600 * 24):
        j = get(f'/markets/{tk}/candlesticks?period_interval=1&start_ts={a}&end_ts={min(a + 3600 * 24, T1 + 3600 * 2)}')
        C += [(c['end_period_ts'], float(c['bid']['close']), float(c['ask']['close'])) for c in j.get('candlesticks', []) if c.get('bid', {}).get('close') and c.get('ask', {}).get('close')]
    C = np.array(sorted(set(C))).reshape(-1, 3); np.savez_compressed(f'{OUT}/pc-{tk}.npz', t=C[:, 0], bid=C[:, 1], ask=C[:, 2]); print('done', tk, len(A), 'trades', len(C), 'candles', flush=True)
def stats(tk):
    T = np.load(f'{OUT}/pt-{tk}.npz'); C = np.load(f'{OUT}/pc-{tk}.npz'); t, p, n, s = T['t'], T['price'], T['n'], T['side']; ct = C['t']; mid = (C['bid'] + C['ask']) / 2; days = (T1 - T0) / 86400
    def at(x):  # mid at the close of the first candle ending at or after x
        i = np.searchsorted(ct, x, side='left'); ok = (i < len(ct)) & (ct[np.clip(i, 0, len(ct) - 1)] - x < 180); return np.where(ok, mid[np.clip(i, 0, len(ct) - 1)], np.nan)
    i0 = np.searchsorted(ct, t, side='right') - 1; m0 = np.where(i0 >= 0, mid[np.clip(i0, 0, None)], np.nan); sp = np.where(i0 >= 0, (C['ask'] - C['bid'])[np.clip(i0, 0, None)], np.nan)
    print(f"{tk} DISCOVERY: {len(t):,} trades, notional ${np.sum(p * n) / days:,.0f} a day, median trade ${np.median(p * n):,.0f}; median quoted spread {np.nanmedian(sp / m0) * 1e4:.2f} bp")
    print(f"  side check: share of 'bid'-side taker trades priced above the last minute-close mid {np.nanmean((p > m0)[s > 0]) * 100:.0f}%, of 'ask'-side {np.nanmean((p > m0)[s < 0]) * 100:.0f}%  (taker 'bid' is read as a buy)")
    blk = (t // 900).astype(np.int64)
    def line(lab, k, h):
        g = s * (at(t + h) - p) * n; ok = k & np.isfinite(g); u, inv = np.unique(blk[ok], return_inverse=True); S = np.bincount(inv, g[ok]); N = np.bincount(inv, (p * n)[ok]); m = S.sum() / N.sum(); se = np.sqrt(((S - m * N) ** 2).sum()) / N.sum()
        return f"  {lab:<22} +{h // 60:>3} min: takers {m * 1e4:+.3f} bp of notional (t {m / se:+.1f}); makers ${-S.sum() / days:>+11,.0f}/day on ${N.sum() / days:>14,.0f}/day"
    for h in (60, 300, 900, 3600): print(line('all trades', n > 0, h))
    v = p * n
    for a, b in ((0, 100), (100, 1000), (1000, 10000), (10000, 1e12)): print(line(f'trade ${a:,.0f}-{b:,.0f}', (v > a) & (v <= b), 300))
if __name__ == '__main__': {'fetch': fetch, 'stats': stats}[sys.argv[1]](sys.argv[2])
