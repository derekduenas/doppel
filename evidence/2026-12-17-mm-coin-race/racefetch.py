"""Download for the Coin Race study. Sets are fixed in evidence/prereg/2026-12-17-mm-coin-race-split.md. No account, no orders.

  racefetch.py kalshi SET     market records + 1-minute candles of all five markets per event -> {OUT}/race-{SET}.npz
Every set except PRE and DISCOVERY needs RACE_FROZEN=yes (set only after an amendment with frozen rules is pushed).
"""
import sys, os, json, time, datetime as dt, concurrent.futures as cf
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '2026-12-16-mm-minute-model'))
from fetchmin import get, f, ts, D

OUT = os.environ.get('RACE', '/tmp/claude-0/s/731705863877/scratchpad/race'); SERIES = 'KXCRYPTOLEAD15M'; COINS = ('BTC', 'ETH', 'SOL', 'XRP', 'HYPE')
SETS = {'PRE': (D(2026, 9, 2), D(2026, 10, 10)), 'DISCOVERY': (D(2026, 10, 10), D(2026, 11, 3)), 'TEST1': (D(2026, 11, 3), D(2026, 11, 25, 22)), 'TEST2': (D(2026, 12, 8, 12), D(2026, 12, 12)),
        'SPARE': (D(2026, 11, 28, 3), D(2026, 12, 3))}
def guard(name):
    if name not in ('PRE', 'DISCOVERY') and os.environ.get('RACE_FROZEN') != 'yes': raise SystemExit(f'{name} is sealed until rules are frozen in an amendment')

def kalshi(name):
    guard(name); a, b = SETS[name]; os.makedirs(OUT, exist_ok=True); ms, cur = [], ''
    while True:
        j = get(f'/markets?series_ticker={SERIES}&min_close_ts={int(a.timestamp()) + 1}&max_close_ts={int(b.timestamp())}&limit=1000' + (f'&cursor={cur}' if cur else ''))
        ms += j.get('markets', []); cur = j.get('cursor') or ''; time.sleep(1.0)
        if not cur or not j.get('markets'): break
    ms = [m for m in ms if m.get('result') in ('yes', 'no')]; ev = sorted({(m['close_time'], m['event_ticker']) for m in ms}); ei = {e: i for i, (c, e) in enumerate(ev)}; E = len(ev)
    cl = np.array([ts(c) for c, e in ev]); F = ('bid', 'ask', 'bid_hi', 'bid_lo', 'ask_hi', 'ask_lo', 'px', 'px_hi', 'px_lo', 'px_mean', 'vol', 'oi'); A = {k: np.full((E, 5, 15), np.nan) for k in F}
    y = np.full((E, 5), np.nan); sv = np.full((E, 5), np.nan); pos = {}
    for m in ms:
        c = (m.get('custom_strike') or {}).get('Cryptocurrency') or m['ticker'].rsplit('-', 1)[1]
        if c not in COINS: continue
        i = ei[m['event_ticker']]; q = COINS.index(c); pos[m['ticker']] = (i, q); y[i, q] = float(m['result'] == 'yes'); sv[i, q] = f(m.get('settlement_value_dollars', m.get('settlement_value')))
    tk = sorted(pos, key=lambda t: (cl[pos[t][0]], t)); chunks, s, n = [], 0, len(tk)
    while s < n:                     # the endpoint caps tickers x minutes in range at 10,000
        e = s + 1
        while e < n and e - s < 25 and (e + 1 - s) * ((cl[pos[tk[e]][0]] - cl[pos[tk[s]][0]]) // 60 + 16) <= 9000: e += 1
        chunks.append((s, e)); s = e
    def one(se):
        s, e = se; t0 = cl[pos[tk[s]][0]] - 900; t1 = cl[pos[tk[e - 1]][0]]
        j = get('/markets/candlesticks?market_tickers=' + ','.join(tk[s:e]) + f'&start_ts={t0}&end_ts={t1}&period_interval=1'); time.sleep(0.5); return j
    done = 0
    with cf.ThreadPoolExecutor(int(os.environ.get('THREADS', 5))) as ex:
        for j in ex.map(one, chunks):
            for mk in j.get('markets', []):
                i, q = pos[mk['market_ticker']]
                for c in mk.get('candlesticks', []):
                    k = (c['end_period_ts'] - (cl[i] - 900)) // 60 - 1
                    if not 0 <= k < 15: continue
                    yb, ya, px = c.get('yes_bid') or {}, c.get('yes_ask') or {}, c.get('price') or {}; g = lambda d, kk: d.get(kk + '_dollars', d.get(kk))
                    for nm, v in (('bid', g(yb, 'close')), ('ask', g(ya, 'close')), ('bid_hi', g(yb, 'high')), ('bid_lo', g(yb, 'low')), ('ask_hi', g(ya, 'high')), ('ask_lo', g(ya, 'low')),
                                  ('px', g(px, 'close')), ('px_hi', g(px, 'high')), ('px_lo', g(px, 'low')), ('px_mean', g(px, 'mean')),
                                  ('vol', c.get('volume_fp', c.get('volume'))), ('oi', c.get('open_interest_fp', c.get('open_interest')))): A[nm][i, q, k] = f(v)
            done += 1
            if done % 50 == 0: print(name, done, '/', len(chunks), flush=True)
    np.savez_compressed(f'{OUT}/race-{name}.npz', close=cl, y=y, sv=sv, event=np.array([e for c, e in ev]), **A); print('done', name, E, 'events', len(tk), 'markets', flush=True)

if __name__ == '__main__': {'kalshi': kalshi}[sys.argv[1]](sys.argv[2])
