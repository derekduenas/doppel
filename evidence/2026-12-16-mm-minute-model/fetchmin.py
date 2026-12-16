"""Download for the minute-level outcome model. Sets are fixed in
evidence/prereg/2026-12-16-mm-minute-model-split.md. No account, no orders.

  fetchmin.py kalshi COIN SET      market records + 1-minute candlesticks -> {OUT}/k-{COIN}-{SET}.npz
  fetchmin.py spot SYMBOL SET      Binance spot 1-second klines           -> {OUT}/s-{SYMBOL}-{day}.npz

VALIDATION and SPARE need RULE_FROZEN=yes in the environment.
"""
import sys, os, json, time, io, zipfile, urllib.request, urllib.error, datetime as dt
import numpy as np

OUT = os.environ.get('MINUTE', '/tmp/claude-0/s/731705863877/scratchpad/minute')
B = 'https://api.elections.kalshi.com/trade-api/v2'; U = dt.timezone.utc
D = lambda *a: dt.datetime(*a, tzinfo=U)
# PRE: spot only, before the Kalshi series existed; used to fit the law of the underlying with no market data
SETS = {'PRE': (D(2026, 9, 1), D(2026, 10, 9)), 'DISCOVERY': (D(2026, 10, 10), D(2026, 11, 3)), 'VALIDATION': (D(2026, 11, 3), D(2026, 11, 27)), 'SPARE': (D(2026, 11, 28, 3), D(2026, 12, 3))}
COINS = ('ETH', 'SOL', 'XRP', 'DOGE', 'BNB', 'HYPE')

def guard(name):
    if name not in ('DISCOVERY', 'PRE') and os.environ.get('RULE_FROZEN') != 'yes': raise SystemExit(f'{name} is closed until rules are frozen in an amendment')

def get(u):
    for k in range(40):
        try:
            with urllib.request.urlopen(urllib.request.Request(B + u, headers={'User-Agent': 'research-client'}), timeout=60) as r: return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (400, 404): raise
            time.sleep(min(40, 3 + 3 * k))
        except Exception: time.sleep(min(40, 3 + 3 * k))
    raise SystemExit('gave up: ' + u)

def ts(s): return int(dt.datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp())
def f(x): return float(x) if x not in (None, '') else np.nan

def kalshi(coin, name):
    guard(name); a, b = SETS[name]; series = f'KX{coin}15M'; os.makedirs(OUT, exist_ok=True); ms, cur = [], ''
    while True:
        j = get(f'/markets?series_ticker={series}&min_close_ts={int(a.timestamp()) + 1}&max_close_ts={int(b.timestamp())}&limit=1000' + (f'&cursor={cur}' if cur else ''))
        ms += j.get('markets', []); cur = j.get('cursor') or ''; time.sleep(1.0)
        if not cur or not j.get('markets'): break
    ms = sorted([m for m in ms if m.get('result') in ('yes', 'no') and m.get('floor_strike')], key=lambda m: m['close_time'])
    for m in ms: assert a < dt.datetime.fromisoformat(m['close_time'].replace('Z', '+00:00')) <= b
    n = len(ms); cl = np.array([ts(m['close_time']) for m in ms]); idx = {m['ticker']: i for i, m in enumerate(ms)}
    F = ('bid', 'ask', 'bid_hi', 'bid_lo', 'ask_hi', 'ask_lo', 'px', 'px_hi', 'px_lo', 'px_mean', 'vol', 'oi'); A = {k: np.full((n, 15), np.nan) for k in F}
    chunks, s = [], 0        # the endpoint caps tickers x minutes in range at 10,000
    while s < n:
        e = s + 1
        while e < n and e - s < 24 and (e + 1 - s) * ((cl[e] - cl[s]) // 60 + 16) <= 9000: e += 1
        chunks.append((s, e)); s = e
    for s, e in chunks:
        chunk = ms[s:e]; t0 = cl[s] - 900; t1 = cl[e - 1]
        j = get('/markets/candlesticks?market_tickers=' + ','.join(m['ticker'] for m in chunk) + f'&start_ts={t0}&end_ts={t1}&period_interval=1')
        for mk in j.get('markets', []):
            i = idx[mk['market_ticker']]
            for c in mk.get('candlesticks', []):
                q = (c['end_period_ts'] - (cl[i] - 900)) // 60 - 1
                if not 0 <= q < 15: continue
                yb, ya, px = c.get('yes_bid') or {}, c.get('yes_ask') or {}, c.get('price') or {}
                for k, v in (('bid', yb.get('close_dollars')), ('ask', ya.get('close_dollars')), ('bid_hi', yb.get('high_dollars')), ('bid_lo', yb.get('low_dollars')),
                             ('ask_hi', ya.get('high_dollars')), ('ask_lo', ya.get('low_dollars')), ('px', px.get('close_dollars')), ('px_hi', px.get('high_dollars')),
                             ('px_lo', px.get('low_dollars')), ('px_mean', px.get('mean_dollars')), ('vol', c.get('volume_fp')), ('oi', c.get('open_interest_fp'))): A[k][i, q] = f(v)
        print(coin, name, e, '/', n, flush=True) if e % 240 < 24 else None; time.sleep(0.8)
    np.savez_compressed(f'{OUT}/k-{coin}-{name}.npz', close=cl, strike=np.array([float(m['floor_strike']) for m in ms]), yes=np.array([m['result'] == 'yes' for m in ms]),
                        expv=np.array([f(m.get('expiration_value')) for m in ms]), ticker=np.array([m['ticker'] for m in ms]), **A)
    print('done', coin, name, n, 'windows', flush=True)

def spot(sym, name):
    guard(name); a, b = SETS[name]; os.makedirs(OUT, exist_ok=True); day = a - dt.timedelta(days=2)
    while day <= b:
        s = day.strftime('%Y-%m-%d'); fn = f'{OUT}/s-{sym}-{s}.npz'
        if not os.path.exists(fn):
            url = f'https://data.binance.vision/data/spot/daily/klines/{sym}/1s/{sym}-1s-{s}.zip'
            try: raw = urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'research-client'}), timeout=300).read()
            except Exception as e: print(sym, s, 'FAILED', str(e)[:80], flush=True); day += dt.timedelta(days=1); continue
            z = zipfile.ZipFile(io.BytesIO(raw)); M = np.loadtxt(io.BytesIO(z.read(z.namelist()[0])), delimiter=',', usecols=(0, 1, 2, 3, 4, 5, 8, 9))
            t = M[:, 0]; t = t / 1e6 if t[0] > 1e14 else t / 1e3    # open time, seconds
            np.savez_compressed(fn + '.tmp.npz', t=t.astype('i8'), o=M[:, 1], h=M[:, 2], l=M[:, 3], c=M[:, 4], v=M[:, 5].astype('f4'), n=M[:, 6].astype('i4'), tb=M[:, 7].astype('f4')); os.replace(fn + '.tmp.npz', fn)
            print(sym, s, len(t), flush=True)
        day += dt.timedelta(days=1)



def perp(sym, name):
    """Binance USD-M futures trades reduced to 1-second closes, for a coin with no Binance spot archive. Same file format as spot()."""
    guard(name); a, b = SETS[name]; os.makedirs(OUT, exist_ok=True); day = a - dt.timedelta(days=2)
    while day <= b:
        s = day.strftime('%Y-%m-%d'); fn = f'{OUT}/s-{sym}-{s}.npz'
        if not os.path.exists(fn):
            url = f'https://data.binance.vision/data/futures/um/daily/aggTrades/{sym}/{sym}-aggTrades-{s}.zip'
            try: raw = urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'research-client'}), timeout=300).read()
            except Exception as e: print(sym, s, 'FAILED', str(e)[:80], flush=True); day += dt.timedelta(days=1); continue
            z = zipfile.ZipFile(io.BytesIO(raw)); txt = z.read(z.namelist()[0]).decode(); rows = [l.split(',') for l in txt.splitlines() if l and l[0].isdigit()]
            t = np.array([int(r[5]) for r in rows], 'i8') // 1000; p = np.array([float(r[1]) for r in rows]); q = np.array([float(r[2]) for r in rows]); buy = np.array([r[6].strip().lower() != 'true' for r in rows])
            u, first = np.unique(t, return_index=True); last = np.r_[first[1:], len(t)] - 1
            np.savez_compressed(fn + '.tmp.npz', t=u, o=p[first], h=np.maximum.reduceat(p, first), l=np.minimum.reduceat(p, first), c=p[last], v=np.add.reduceat(q, first).astype('f4'),
                                n=(last - first + 1).astype('i4'), tb=np.add.reduceat(q * buy, first).astype('f4')); os.replace(fn + '.tmp.npz', fn)
            print(sym, s, len(u), flush=True)
        day += dt.timedelta(days=1)

if __name__ == '__main__':
    {'kalshi': kalshi, 'spot': spot, 'perp': perp}[sys.argv[1]](sys.argv[2], sys.argv[3])
