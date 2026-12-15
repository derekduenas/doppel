"""After a sharp Binance perp move, when do Coinbase and the PM US book respond? DESIGN2 event study.

Event: the Binance BTCUSDT perp trade price moves >= THR bp within 50 ms (exchange time) after
500 ms of quiet. Onset = first trade past 1 bp from the pre-move level. Responses are averaged,
signed by the jump direction, on a 10 ms grid: Coinbase trades and the PM US 5m book mid.
Two clocks: "source" (each venue's own timestamp) and "New York" (arrival at the nyc1 recorder).
Design data only.
"""
import sys
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
from jumpdef import triggers
from pathlib import Path
from datetime import datetime, UTC
from mmx.data import Cache, window_bounds

NS = 10**9; MS = 10**6
C = Path('/tmp/claude-0/s/731705863877/scratchpad/mmcache')
ts = lambda *a: int(datetime(*a, tzinfo=UTC).timestamp())
T0, T1 = ts(2026, 11, 28, 3), ts(2026, 12, 3, 0)
THR = float(sys.argv[1]) if len(sys.argv) > 1 else 3.0
K = np.arange(-200, 1001, 10)


def last(t, v, at):
    i = np.searchsorted(t, at, side='right') - 1
    return np.where(i >= 0, v[np.clip(i, 0, None)], np.nan)


def srt(t, v):
    o = np.argsort(t, kind='stable'); return t[o], v[o]


acc = {}
def add(name, x):
    a = acc.setdefault(name, [np.zeros(len(K)), np.zeros(len(K))])
    m = np.isfinite(x); a[0][m] += x[m]; a[1][m] += 1

n_ev = 0; n_pm = 0
h = T0
while h < T1:
    cache = Cache(C)
    bz = cache.lead('lead_binance_perp_trades', h - 5, h + 3605); cz = cache.spot('spot_coinbase', h - 5, h + 3605)
    if len(bz['te']) < 1000 or len(cz['te']) < 1000:
        h += 3600; continue
    bte, bpx = srt(bz['te'], np.log(bz['px'])); btw, bpxw = srt(bz['tw'], np.log(bz['px']))
    cte, cpx = srt(cz['te'], np.log(cz['px'])); ctw, cpxw = srt(cz['tw'], np.log(cz['px']))
    # PM 5m windows live in this hour, venue-time mid
    pm = []
    for slug in cache.slugs(h - 300, h + 3900):
        if '-5m-' not in slug: continue
        w = cache.window(slug); b = w.book
        if len(b.tw) < 100: continue
        lag = np.clip(-np.nan_to_num(b.tt_lag_ms), 0, 100)
        tv = np.maximum.accumulate(b.tw - (lag * MS).astype(np.int64))
        bid = b.bid_px[:, 0].astype(float); ask = b.ask_px[:, 0].astype(float)
        mid = np.where((bid <= 0) | (ask <= 0), np.nan, (bid + ask) / 2)
        pm.append((w.start, w.end, tv, b.tw, mid))
    for on, sgn in triggers(bte, bpx, THR, h * NS + NS, (h + 3600) * NS - 2 * NS):
        at = on + K * MS
        n_ev += 1
        add('binance (source)', sgn * (last(bte, bpx, at) - last(bte, bpx, np.array([on - 200 * MS]))[0]) * 1e4)
        add('coinbase (source)', sgn * (last(cte, cpx, at) - last(cte, cpx, np.array([on - 200 * MS]))[0]) * 1e4)
        add('binance (New York)', sgn * (last(btw, bpxw, at) - last(btw, bpxw, np.array([on - 200 * MS]))[0]) * 1e4)
        add('coinbase (New York)', sgn * (last(ctw, cpxw, at) - last(ctw, cpxw, np.array([on - 200 * MS]))[0]) * 1e4)
        for s, e, tv, tw, mid in pm:
            if s + 20 <= on / NS <= e - 40:
                m0 = last(tv, mid, np.array([on - 200 * MS]))[0]
                if m0 == m0 and 20 <= m0 <= 80:
                    n_pm += 1
                    add('PM US mid (source)', sgn * (last(tv, mid, at) - m0))
                    add('PM US mid (New York)', sgn * (last(tw, mid, at) - last(tw, mid, np.array([on - 200 * MS]))[0]))
                break
    h += 3600

print(f'DESIGN2: {n_ev} Binance perp jumps of >= {THR:g} bp in 50 ms after 500 ms of quiet; {n_pm} with a live PM US 5m window priced 20-80c.')
print('Average signed response; time 0 = the Binance trade at which the move reaches the threshold (when a trigger could really fire), on Binance\'s clock. bp for spot, cents for PM US.')
cols = [-100, -50, -20, 0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 120, 150, 200, 300, 500, 1000]
print(f"{'series':22s}" + ''.join(f'{c:>7d}' for c in cols) + '   half-way at')
for name in ('binance (source)', 'coinbase (source)', 'PM US mid (source)', 'binance (New York)', 'coinbase (New York)', 'PM US mid (New York)'):
    s, n = acc[name]; m = s / np.maximum(n, 1)
    fin = m[K == 1000][0]; half = K[np.nonzero(m >= 0.5 * fin)[0][0]]
    print(f'{name:22s}' + ''.join(f'{m[K == c][0]:7.2f}' for c in cols) + f'   {half:+d} ms')
