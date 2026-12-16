"""Kalshi small-coin 15-minute windows: public market records and trade history, and the Binance
public archive of futures trades. DESIGN and REPLICATION periods are fixed in
evidence/prereg/2026-12-16-mm-smallcoin-split.md. No account, no orders.

  fetch.py kalshi COIN SET     COIN in ETH SOL XRP; SET in DESIGN REPLICATION
  fetch.py binance COIN SET
"""
import sys, os, json, time, io, zipfile, urllib.request, urllib.error, datetime as dt
import numpy as np

OUT = os.environ.get('SMALLCOIN', '/tmp/claude-0/s/731705863877/scratchpad/smallcoin')
B = 'https://api.elections.kalshi.com/trade-api/v2'
U = dt.timezone.utc
SETS = {'DESIGN': (dt.datetime(2026, 12, 9, tzinfo=U), dt.datetime(2026, 12, 12, tzinfo=U)),
        'REPLICATION': (dt.datetime(2026, 12, 12, tzinfo=U), dt.datetime(2026, 12, 15, tzinfo=U))}

def get(u):
    for k in range(40):
        try:
            with urllib.request.urlopen(urllib.request.Request(B + u, headers={'User-Agent': 'research-client'}), timeout=40) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (400, 404): raise
            time.sleep(min(30, 2 + 2 * k))
        except Exception:
            time.sleep(min(30, 2 + 2 * k))
    raise SystemExit('gave up: ' + u)

def us(s):   # ISO time -> microseconds
    s = s.rstrip('Z'); d, _, f = s.partition('.')
    return int(dt.datetime.fromisoformat(d).replace(tzinfo=U).timestamp()) * 1_000_000 + int((f + '000000')[:6])

def kalshi(coin, name):
    a, b = SETS[name]; series = f'KX{coin}15M'; d = f'{OUT}/{coin}'; os.makedirs(d, exist_ok=True)
    ms, cur = [], ''
    while True:
        j = get(f'/markets?series_ticker={series}&min_close_ts={int(a.timestamp()) + 1}&max_close_ts={int(b.timestamp())}&limit=1000' + (f'&cursor={cur}' if cur else ''))
        ms += j.get('markets', []); cur = j.get('cursor') or ''
        if not cur or not j.get('markets'): break
        time.sleep(0.3)
    keep = [{k: m.get(k) for k in ('ticker', 'open_time', 'close_time', 'result', 'floor_strike', 'expiration_value', 'volume_fp')} for m in ms]
    for m in keep: assert a < dt.datetime.fromisoformat(m['close_time'].replace('Z', '+00:00')) <= b, m
    json.dump(keep, open(f'{d}/markets-{name}.json', 'w'))
    print(coin, name, len(keep), 'markets', flush=True)
    for i, m in enumerate(sorted(keep, key=lambda m: m['close_time'])):
        f = f"{d}/{m['ticker']}.npz"
        if os.path.exists(f): continue
        T, P, C, Y = [], [], [], []; cur = ''
        while True:
            j = get(f"/markets/trades?ticker={m['ticker']}&limit=1000" + (f'&cursor={cur}' if cur else ''))
            for x in j.get('trades', []):
                T.append(us(x['created_time'])); P.append(float(x['yes_price_dollars'])); C.append(float(x['count_fp'])); Y.append(x['taker_side'] == 'yes')
            cur = j.get('cursor') or ''
            if not cur or not j.get('trades'): break
            time.sleep(0.25)
        o = np.argsort(np.array(T, 'i8'), kind='stable')
        np.savez_compressed(f + '.tmp.npz', t=np.array(T, 'i8')[o], p=np.array(P, 'f4')[o], c=np.array(C, 'f4')[o], y=np.array(Y, bool)[o]); os.replace(f + '.tmp.npz', f)
        if i % 24 == 0: print(' ', m['ticker'], len(T), flush=True)
    print('done', coin, name, flush=True)

def binance(coin, name):
    a, b = SETS[name]; d = f'{OUT}/bn'; os.makedirs(d, exist_ok=True); sym = coin + 'USDT'
    day = a
    while day < b:
        s = day.strftime('%Y-%m-%d'); f = f'{d}/{sym}-{s}.npz'
        if not os.path.exists(f):
            url = f'https://data.binance.vision/data/futures/um/daily/aggTrades/{sym}/{sym}-aggTrades-{s}.zip'
            raw = urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'research-client'}), timeout=300).read()
            z = zipfile.ZipFile(io.BytesIO(raw)); txt = z.read(z.namelist()[0]).decode()
            rows = [l.split(',') for l in txt.splitlines() if l and l[0].isdigit()]
            # agg_trade_id, price, quantity, first_trade_id, last_trade_id, transact_time, is_buyer_maker
            t = np.array([int(r[5]) for r in rows], 'i8'); p = np.array([float(r[1]) for r in rows]); q = np.array([float(r[2]) for r in rows], 'f4')
            bm = np.array([r[6].strip().lower() == 'true' for r in rows])
            np.savez_compressed(f + '.tmp.npz', t=t, p=p, q=q, sell=bm); os.replace(f + '.tmp.npz', f)
            print(sym, s, len(t), 'trades', 'time unit digits', len(str(int(t[0]))), flush=True)
        day += dt.timedelta(days=1)

if __name__ == '__main__':
    step, coin, name = sys.argv[1:4]
    assert name in SETS and (coin in ('ETH', 'SOL', 'XRP') or (coin == 'BTC' and step == 'binance'))   # BTC: Binance side only
    if name == 'REPLICATION': assert os.environ.get('RULE_FROZEN') == 'yes', 'freeze the rule in an amendment first'
    {'kalshi': kalshi, 'binance': binance}[step](coin, name)
