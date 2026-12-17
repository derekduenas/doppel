"""Download for the minute-level outcome model. Sets are fixed in
evidence/prereg/2026-12-16-mm-minute-model-split.md. No account, no orders.

  fetchmin.py kalshi COIN SET      market records + 1-minute candlesticks -> {OUT}/k-{COIN}-{SET}.npz
  fetchmin.py spot SYMBOL SET      Binance spot 1-second klines           -> {OUT}/s-{SYMBOL}-{day}.npz

Every set except PRE and DISCOVERY needs RULE_FROZEN=yes in the environment (set only after the amendment is pushed).
  fetchmin.py hist COIN            market list from the historical tier   -> {OUT}/hm-{COIN}.json
"""
import sys, os, json, time, io, zipfile, urllib.request, urllib.error, datetime as dt
import numpy as np

OUT = os.environ.get('MINUTE', '/tmp/claude-0/s/731705863877/scratchpad/minute')
B = 'https://api.elections.kalshi.com/trade-api/v2'; U = dt.timezone.utc
D = lambda *a: dt.datetime(*a, tzinfo=U)
# PRE: spot only, before the Kalshi series existed; used to fit the law of the underlying with no market data
SETS = {'PRE': (D(2026, 9, 1), D(2026, 10, 9)), 'DISCOVERY': (D(2026, 10, 10), D(2026, 11, 3)), 'VALIDATION': (D(2026, 11, 3), D(2026, 11, 27)), 'SPARE': (D(2026, 11, 28, 3), D(2026, 12, 3))}
COINS = ('ETH', 'SOL', 'XRP', 'DOGE', 'BNB', 'HYPE')
# ARCHIVE (amendment 1): calendar months 2026-01 .. 2026-08, from Kalshi's historical tier. 'A<month>' is the test month;
# 'L<month>' is the 38 days before it, spot only, on which the law for that month is fitted (same procedure as PRE -> DISCOVERY).
MONTHS = [(2026, m) for m in range(1, 9)]
for y_, m_ in MONTHS:
    s_ = D(y_, m_, 1); e_ = D(y_ + (m_ == 12), m_ % 12 + 1, 1); SETS[f'A{y_}-{m_:02d}'] = (s_, e_); SETS[f'L{y_}-{m_:02d}'] = (s_ - dt.timedelta(days=38), s_)
ARCHIVE = [f'A{y_}-{m_:02d}' for y_, m_ in MONTHS]
SETS['FORWARD'] = (D(2026, 11, 3), D(2026, 11, 25, 22))      # VALIDATION cut at the start of periods already used for BTC work on other venues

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
def f(x): return float(x.replace(',', '') if isinstance(x, str) else x) if x not in (None, '') else np.nan   # some archive values carry a thousands comma

def hist(coin, name=None):
    """market records from the historical tier (its date filters are ignored, so page the whole series once and keep the fields used)."""
    guard('A'); series = f'KX{coin}15M'; fn = f'{OUT}/hm-{coin}.json'; ms, cur = [], ''
    if os.path.exists(fn): return json.load(open(fn))
    while True:
        j = get(f'/historical/markets?series_ticker={series}&limit=1000' + (f'&cursor={cur}' if cur else ''))
        ms += [{k: m.get(k) for k in ('ticker', 'close_time', 'floor_strike', 'result', 'expiration_value', 'price_level_structure')} for m in j.get('markets', [])]; cur = j.get('cursor') or ''; time.sleep(1.5)
        if not cur or not j.get('markets'): break
    json.dump(ms, open(fn, 'w')); print('historical list', coin, len(ms), flush=True); return ms

def hcandles(tickers, cl, rate=float(os.environ.get('KRATE', '8'))):
    """1-minute candles from /historical/markets/{ticker}/candlesticks, `rate` requests a second over 6 threads, retried on any error."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    lock = threading.Lock(); nxt = [time.time()]; done = [0]
    def one(i):
        u = f'{B}/historical/markets/{tickers[i]}/candlesticks?start_ts={int(cl[i]) - 900}&end_ts={int(cl[i])}&period_interval=1'
        for k in range(200):
            with lock: w = max(0.0, nxt[0] - time.time()); nxt[0] = max(nxt[0], time.time()) + 1.0 / rate
            time.sleep(w)
            try:
                with urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': 'research-client'}), timeout=60) as r: cs = json.load(r).get('candlesticks', [])
                with lock:
                    done[0] += 1
                    if done[0] % 1000 == 0: print('  candles', done[0], '/', len(tickers), flush=True)
                return i, cs
            except urllib.error.HTTPError as e:
                if e.code == 404: return i, []
                time.sleep(min(8, 0.5 + 0.5 * k))        # about half of all requests are refused with 429 whatever the pace; retry soon
            except Exception: time.sleep(min(8, 0.5 + 0.5 * k))
        raise SystemExit('gave up: ' + u)
    with ThreadPoolExecutor(6) as ex: return list(ex.map(one, range(len(tickers))))

def kalshi(coin, name):
    guard(name); a, b = SETS[name]; series = f'KX{coin}15M'; os.makedirs(OUT, exist_ok=True); ms, cur = [], ''
    if os.path.exists(f'{OUT}/k-{coin}-{name}.npz'): print('have', coin, name); return
    while name[0] != 'A':
        j = get(f'/markets?series_ticker={series}&min_close_ts={int(a.timestamp()) + 1}&max_close_ts={int(b.timestamp())}&limit=1000' + (f'&cursor={cur}' if cur else ''))
        ms += j.get('markets', []); cur = j.get('cursor') or ''; time.sleep(1.0)
        if not cur or not j.get('markets'): break
    if name[0] == 'A': ms = [m for m in hist(coin) if a < dt.datetime.fromisoformat(m['close_time'].replace('Z', '+00:00')) <= b]
    ms = sorted([m for m in ms if m.get('result') in ('yes', 'no') and m.get('floor_strike')], key=lambda m: m['close_time'])
    if os.environ.get('HIST_PATH') == 'yes': ms = [m for m in ms if m['close_time'] < '2026-10-17']      # proof mode: only markets that are in the historical tier
    if not ms: print('no markets', coin, name, flush=True); return
    for m in ms: assert a < dt.datetime.fromisoformat(m['close_time'].replace('Z', '+00:00')) <= b
    n = len(ms); cl = np.array([ts(m['close_time']) for m in ms]); idx = {m['ticker']: i for i, m in enumerate(ms)}
    F = ('bid', 'ask', 'bid_hi', 'bid_lo', 'ask_hi', 'ask_lo', 'px', 'px_hi', 'px_lo', 'px_mean', 'vol', 'oi'); A = {k: np.full((n, 15), np.nan) for k in F}
    chunks, s = [], 0        # the endpoint caps tickers x minutes in range at 10,000
    while s < n:
        e = s + 1
        while e < n and e - s < 24 and (e + 1 - s) * ((cl[e] - cl[s]) // 60 + 16) <= 9000: e += 1
        chunks.append((s, e)); s = e
    def put(i, cs):
        # one market's candles into the arrays. Live tier names fields close_dollars / volume_fp; the historical tier names them close / volume.
        for c in cs:
            q = (c['end_period_ts'] - (cl[i] - 900)) // 60 - 1
            if not 0 <= q < 15: continue
            yb, ya, px = c.get('yes_bid') or {}, c.get('yes_ask') or {}, c.get('price') or {}; g = lambda d, k: d.get(k + '_dollars', d.get(k))
            for k, v in (('bid', g(yb, 'close')), ('ask', g(ya, 'close')), ('bid_hi', g(yb, 'high')), ('bid_lo', g(yb, 'low')), ('ask_hi', g(ya, 'high')), ('ask_lo', g(ya, 'low')),
                         ('px', g(px, 'close')), ('px_hi', g(px, 'high')), ('px_lo', g(px, 'low')), ('px_mean', g(px, 'mean')),
                         ('vol', c.get('volume_fp', c.get('volume'))), ('oi', c.get('open_interest_fp', c.get('open_interest')))): A[k][i, q] = f(v)
    if name[0] == 'A' or os.environ.get('HIST_PATH') == 'yes':        # historical tier: one market per request, paced
        for i, cs in hcandles([m['ticker'] for m in ms], cl): put(i, cs)
        chunks = []
    for s, e in chunks:
        chunk = ms[s:e]; t0 = cl[s] - 900; t1 = cl[e - 1]
        j = get('/markets/candlesticks?market_tickers=' + ','.join(m['ticker'] for m in chunk) + f'&start_ts={t0}&end_ts={t1}&period_interval=1')
        for mk in j.get('markets', []): put(idx[mk['market_ticker']], mk.get('candlesticks', []))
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
    {'kalshi': kalshi, 'spot': spot, 'perp': perp, 'hist': hist}[sys.argv[1]](sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
