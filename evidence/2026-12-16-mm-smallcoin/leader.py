"""Does any other public venue move before Binance futures at the jumps the Kalshi pack trades on?
MEASUREMENT, DESIGN set, exchange clocks (each venue's own clock: differences of a few ms between
venues are not reliable; the Kalshi alignment in delay.py trig=... is the real test).

  leader.py fetch COIN      download Binance spot, Bybit and OKX perpetual trades for the DESIGN days
  leader.py lag COIN        for each Binance futures 3 bp trigger, when did each venue cross 3 bp the same way

Saved as {OUT}/bn/{SPOT|BYBIT|OKX}{COIN}USDT-{day}.npz with t in ms, so delay.py trig=SPOTETH works.
"""
import sys, os, io, gzip, zipfile, urllib.request, datetime as dt
import numpy as np
from fetch import OUT, SETS
from delay import load_binance, triggers

def grab(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'research-client'}), timeout=300).read()

def fetch(coin):
    a, b = SETS['DESIGN']; day = a
    while day < b:
        s = day.strftime('%Y-%m-%d'); sym = coin + 'USDT'
        src = {'SPOT': f'https://data.binance.vision/data/spot/daily/aggTrades/{sym}/{sym}-aggTrades-{s}.zip',
               'BYBIT': f'https://public.bybit.com/trading/{sym}/{sym}{s}.csv.gz',
               'OKX': f'https://static.okx.com/cdn/okex/traderecords/trades/daily/{s.replace("-", "")}/{coin}-USDT-SWAP-trades-{s}.zip'}
        for v, url in src.items():
            f = f'{OUT}/bn/{v}{sym}-{s}.npz'
            if os.path.exists(f): continue
            try:
                raw = grab(url)
                if v == 'BYBIT': txt = gzip.decompress(raw).decode()
                else: z = zipfile.ZipFile(io.BytesIO(raw)); txt = z.read(z.namelist()[0]).decode(errors='replace')
                L = txt.splitlines(); head = L[0] if not L[0][0].isdigit() else ''
                rows = [l.split(',') for l in L if l and l[0].isdigit()]
                if v == 'SPOT':     # id, price, qty, first, last, time (microseconds since 2025), buyer maker, best match
                    t = np.array([int(r[5]) for r in rows], 'f8'); t = t / 1000.0 if t[0] > 1e14 else t; p = np.array([float(r[1]) for r in rows])
                elif v == 'BYBIT':  # timestamp (s), symbol, side, size, price, ...
                    t = np.array([float(r[0]) for r in rows]) * 1000.0; p = np.array([float(r[4]) for r in rows])
                else:               # header names the columns
                    h = [c.split('/')[0].strip().lower() for c in head.split(',')]
                    it = next(i for i, c in enumerate(h) if c in ('created_time', 'timestamp', 'ts')); ip = next(i for i, c in enumerate(h) if c in ('price', 'px'))
                    t = np.array([float(r[it]) for r in rows]); p = np.array([float(r[ip]) for r in rows])
                o = np.argsort(t, kind='stable'); np.savez_compressed(f + '.tmp.npz', t=t[o], p=p[o]); os.replace(f + '.tmp.npz', f)
                print(v, sym, s, len(t), 'trades; first stamp', repr(t[o][0]), flush=True)
            except Exception as e:
                print(v, sym, s, 'FAILED', type(e).__name__, str(e)[:120], flush=True)
        day += dt.timedelta(days=1)

def lag(coin):
    ft, fp = load_binance(coin, 'DESIGN'); tt, td = triggers(ft, fp, 3.0, 500, 2000); q = tt / 1000.0
    print(f'{coin} DESIGN: {len(q):,} Binance futures triggers (3 bp in 500 ms, first after 2 s quiet). MEASUREMENT.')
    print('When each venue first shows 3 bp the same way (against its own price 500 ms before), relative to the futures trigger, ms:')
    print(f"  {'venue':<8}{'found':>7}{'p10':>7}{'p25':>7}{'p50':>7}{'p75':>7}{'p90':>7}{'earlier by 10+':>16}{'earlier by 20+':>16}")
    for v in ('SPOT', 'BYBIT'):   # OKX archive did not parse; not used
        try: t, p = load_binance(v + coin, 'DESIGN')
        except FileNotFoundError: print(f'  {v:<8} no data'); continue
        i = np.searchsorted(t, t - 500, 'right') - 1; ok = i >= 0; r = np.zeros(len(t)); r[ok] = np.log(p[ok] / p[i[ok]]) * 1e4
        D = []
        for x, s in zip(q, td):
            a, b = np.searchsorted(t, x - 400), np.searchsorted(t, x + 400); h = np.flatnonzero(s * r[a:b] >= 3.0)
            if len(h): D.append(t[a + h[0]] - x)
        D = np.array(D); pc = lambda k: np.percentile(D, k)
        print(f"  {v:<8}{len(D) / len(q) * 100:>6.0f}%{pc(10):>7.0f}{pc(25):>7.0f}{pc(50):>7.0f}{pc(75):>7.0f}{pc(90):>7.0f}{np.mean(D <= -10) * 100:>15.0f}%{np.mean(D <= -20) * 100:>15.0f}%")

if __name__ == '__main__':
    {'fetch': fetch, 'lag': lag}[sys.argv[1]](sys.argv[2])
