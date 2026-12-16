import sys
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
from pathlib import Path
from datetime import datetime, UTC
from mmx.data import Cache
C = Path('/tmp/claude-0/s/731705863877/scratchpad/mmcache')
ts = lambda *a: int(datetime(*a, tzinfo=UTC).timestamp())
bl, tl, days = [], [], []
for d in (28, 29, 30):
    for hh in (4, 12, 20):
        h = ts(2026, 11, d, hh); cache = Cache(C)
        for slug in cache.slugs(h, h + 3600):
            w = cache.window(slug)
            if len(w.book.tw) < 100: continue
            lag = -np.nan_to_num(w.book.tt_lag_ms, nan=np.nan); bl.append(lag[np.isfinite(lag)])
            t = w.trades
            if len(t.tw): tl.append((t.tw - t.tt) / 1e6)
        for name in ('spot_coinbase', 'lead_binance_perp_trades'):
            z = (cache.spot if name.startswith('spot') else cache.lead)(name, h, h + 3600)
            if len(z['tw']): days.append((name, d, hh, np.percentile((z['tw'] - z['te']) / 1e6, [0.1, 1, 5, 50])))
P = [0.01, 0.1, 1, 5, 25, 50]
b = np.concatenate(bl); t = np.concatenate(tl)
print('receive at nyc1 minus venue stamp, ms; percentiles', P)
print('PM US book  ', np.percentile(b, P).round(1), 'n', len(b), 'min', b.min().round(1))
print('PM US trades', np.percentile(t, P).round(1), 'n', len(t), 'min', t.min().round(1))
for name, d, hh, p in days: print(f'{name:26s} 11-{d} {hh:02d}h  p0.1/1/5/50: {p.round(1)}')
