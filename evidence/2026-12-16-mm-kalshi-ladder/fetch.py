"""Download public Kalshi history for the hourly/daily BTC ladder (KXBTCD): settled markets
(strike, settlement value) and 1-minute candles (yes bid/ask) for strikes within 0.7% of the settlement value, final
65 minutes. Unauthenticated public REST, one batch request per hourly event every 2 seconds or slower, waiting 4 seconds after any 429. No orders, no account.

Dates touched: 2026-11-16T00Z..2026-11-27T00Z, 2026-11-28T04Z..2026-12-03T00Z (DESIGN) and
2026-12-08T13Z..2026-12-16T00Z (TEST, downloaded but not analysed until a rule is frozen and
committed). The periods sealed for the PM US / Kalshi 15-minute work are not requested at all.
"""
import json, sys, time, urllib.request
from datetime import datetime, UTC
from pathlib import Path
OUT = Path('/tmp/claude-0/s/731705863877/scratchpad/ladder'); B = 'https://api.elections.kalshi.com/trade-api/v2'
ts = lambda *a: int(datetime(*a, tzinfo=UTC).timestamp())
SPANS = [(ts(2026, 11, 16), ts(2026, 11, 27)), (ts(2026, 11, 28, 4), ts(2026, 12, 3)), (ts(2026, 12, 8, 13), ts(2026, 12, 16))]
def get(url, tries=60):
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'research-client'}), timeout=30) as r:
                return json.load(r)
        except Exception as e:
            if k == tries - 1 or ' 400' in str(e) or ' 404' in str(e): raise
            time.sleep(4.0 if '429' in str(e) else 1.5 * (k + 1))
def c_ok(t, ticker, grp):
    c = {e: cc for e, cc, _ in grp}[ticker.rsplit('-T', 1)[0]]
    return c - 3900 <= t <= c
step = sys.argv[1]
if step == 'markets':
    with open(OUT / 'markets.jsonl', 'w') as f:
        for a, b in SPANS:
            cur = ''; n = 0
            while True:
                j = get(f'{B}/markets?series_ticker=KXBTCD&status=settled&limit=1000&min_close_ts={a}&max_close_ts={b}' + (f'&cursor={cur}' if cur else ''))
                for m in j.get('markets', []):
                    f.write(json.dumps({k: m.get(k) for k in ('ticker', 'event_ticker', 'close_time', 'floor_strike', 'expiration_value', 'result', 'volume_fp')}) + '\n'); n += 1
                cur = j.get('cursor') or ''
                if not cur or not j.get('markets'): break
                time.sleep(1.2)
            print(a, b, n, flush=True)
elif step == 'older':
    # Replication set R (prereg 2026-12-16-mm-kalshi-ladder-fade.md): events closing
    # 2026-10-31T00Z..2026-11-16T00Z. One light request per event for its settlement value, then
    # one batch candle request for strikes on the $100 grid within 0.7% of it.
    from zoneinfo import ZoneInfo
    a, b = ts(2026, 10, 31), ts(2026, 11, 16)
    have = {json.loads(x)['event'] for x in open(OUT / 'candlesR.jsonl')} if (OUT / 'candlesR.jsonl').exists() else set()
    with open(OUT / 'candlesR.jsonl', 'a') as f:
        for c in range(a + 3600, b + 1, 3600):
            lt = datetime.fromtimestamp(c, ZoneInfo('America/New_York')); e = f"KXBTCD-{lt:%y}{lt:%b}".upper() + f"{lt:%d%H}"
            if e in have: continue
            j = get(f'{B}/markets?event_ticker={e}&limit=1'); ms = j.get('markets', [])
            try: v = float(ms[0]['expiration_value'])
            except (IndexError, TypeError, ValueError, KeyError):
                f.write(json.dumps({'event': e, 'close': c, 'x': None, 'm': []}) + '\n'); time.sleep(1.0); continue
            ks = [k * 100 for k in range(int(v * 0.993 // 100) + 1, int(v * 1.007 // 100) + 1)]
            time.sleep(1.0)
            jj = get(f"{B}/markets/candlesticks?market_tickers={','.join(f'{e}-T{k - 0.01:.2f}' for k in ks)}&start_ts={c - 3900}&end_ts={c}&period_interval=1")
            out = [{'ticker': mm['market_ticker'], 'c': [(x['end_period_ts'], x.get('yes_bid', {}).get('close_dollars'), x.get('yes_ask', {}).get('close_dollars'), x.get('volume_fp')) for x in mm.get('candlesticks', [])]} for mm in jj.get('markets', [])]
            f.write(json.dumps({'event': e, 'close': c, 'x': v, 'm': out}) + '\n'); f.flush(); time.sleep(2.0)
    print('older done', flush=True)
elif step == 'exante':
    # Clean re-download. The earlier steps chose strikes within 0.7% of the SETTLEMENT value, which
    # drops live strikes as a function of the outcome (26% of them 45 minutes out). Here the strike
    # window is fixed by information known an hour before the close: the $100 grid within 2% of the
    # Binance perp close at (close - 60 min). Sets: design (A and B) and R. Two hourly events a request (larger requests are refused).
    import numpy as np
    from zoneinfo import ZoneInfo
    name = sys.argv[2]; lim = int(sys.argv[3]) if len(sys.argv) > 3 else 10 ** 9
    spans = {'design': SPANS[:2], 'R': [(ts(2026, 10, 31), ts(2026, 11, 16))], 'TEST': SPANS[2:]}[name]   # TEST: only after amendment 2 is pushed
    bn = np.load(OUT.parent / 'bn' / ('perp1m_test.npy' if name == 'TEST' else 'perp1m.npy')); p0 = dict(zip(bn[:, 0].astype(int).tolist(), bn[:, 1].tolist()))
    xs = {}
    if (OUT / 'markets.jsonl').exists():
        for line in open(OUT / 'markets.jsonl'):
            m = json.loads(line)
            try: xs[m['event_ticker']] = float(m['expiration_value'])
            except (TypeError, ValueError): pass
    if (OUT / 'candlesR.jsonl').exists():
        for line in open(OUT / 'candlesR.jsonl'):
            m = json.loads(line)
            if m['x'] is not None: xs[m['event']] = m['x']
    out = OUT / f'x-{name}.jsonl'
    have = {json.loads(x)['event'] for x in open(out)} if out.exists() else set()
    todo = []
    for a, b in spans:
        for c in range(a + 3600, b + 1, 3600):
            lt = datetime.fromtimestamp(c, ZoneInfo('America/New_York')); e = f"KXBTCD-{lt:%y}{lt:%b}".upper() + f"{lt:%d%H}"
            if e not in have: todo.append((e, c))
    with open(out, 'a') as f:
        for g in range(0, min(len(todo), lim), 2):
            grp = []; tick = []
            for e, c in todo[g:g + 2]:
                P = p0.get(c - 3600)
                if e not in xs:
                    ms = get(f'{B}/markets?event_ticker={e}&limit=1').get('markets', []); time.sleep(1.0)
                    try: xs[e] = float(ms[0]['expiration_value'])
                    except (IndexError, TypeError, ValueError, KeyError): xs[e] = None
                if P is None or xs[e] is None:
                    f.write(json.dumps({'event': e, 'close': c, 'x': xs[e], 'p0': P, 'm': []}) + '\n'); continue
                ks = [k * 100 for k in range(int(P * 0.98 // 100) + 1, int(P * 1.02 // 100) + 1)]
                grp.append((e, c, P)); tick += [f'{e}-T{k - 0.01:.2f}' for k in ks]
            if not grp: continue
            jj = get(f"{B}/markets/candlesticks?market_tickers={','.join(tick)}&start_ts={grp[0][1] - 3900}&end_ts={grp[-1][1]}&period_interval=1")
            by = {}
            for mm in jj.get('markets', []):
                by.setdefault(mm['market_ticker'].rsplit('-T', 1)[0], []).append({'ticker': mm['market_ticker'], 'c': [(x['end_period_ts'], x.get('yes_bid', {}).get('close_dollars'), x.get('yes_ask', {}).get('close_dollars'), x.get('volume_fp')) for x in mm.get('candlesticks', []) if c_ok(x['end_period_ts'], mm['market_ticker'], grp)]})
            for e, c, P in grp: f.write(json.dumps({'event': e, 'close': c, 'x': xs[e], 'p0': P, 'm': by.get(e, [])}) + '\n')
            f.flush(); time.sleep(2.0)
    print('exante done', name, flush=True)
else:
    # one batch request per hourly event: all strikes within 0.7% of the settlement value
    from collections import defaultdict
    ev = defaultdict(list)
    for x in open(OUT / 'markets.jsonl'):
        m = json.loads(x)
        try: v, k = float(m['expiration_value']), float(m['floor_strike'])
        except (TypeError, ValueError): continue
        if abs(k / v - 1) <= 0.007: ev[(m['event_ticker'], m['close_time'])].append(m['ticker'])
    have = {json.loads(x)['ticker'] for x in open(OUT / 'candles.jsonl')} if (OUT / 'candles.jsonl').exists() else set()
    with open(OUT / 'candles.jsonl', 'a') as f:
        for n, ((e, ct), tick) in enumerate(sorted(ev.items(), key=lambda kv: kv[0][1])):
            if any(t in have for t in tick): continue          # resume: event already fetched
            c = int(datetime.fromisoformat(ct.replace('Z', '+00:00')).timestamp())
            j = get(f"{B}/markets/candlesticks?market_tickers={','.join(tick)}&start_ts={c - 3900}&end_ts={c}&period_interval=1")
            for mm in j.get('markets', []):
                rows = [(x['end_period_ts'], x.get('yes_bid', {}).get('close_dollars'), x.get('yes_ask', {}).get('close_dollars'), x.get('volume_fp')) for x in mm.get('candlesticks', [])]
                f.write(json.dumps({'ticker': mm['market_ticker'], 'c': rows}) + '\n')
            f.flush(); time.sleep(2.0)
            if n % 50 == 0: print(n, e, flush=True)
    print('candles done', flush=True)
