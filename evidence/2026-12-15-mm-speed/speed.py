"""What would faster data and faster orders buy a maker at the best price? DESIGN2 replay.

A maker rests 100 contracts at the best bid and the best ask of each PM US BTC window. Fills are
matched at venue time (see mmx.sim venue_time). Varied: how old our view of the book is, order
latency, place in the queue, and a guard that pulls the side at risk when a spot/perp feed has
moved against it by `theta` cents of P(Up) within the last `W` ms. Guard feeds are the recorded
trades either as received at nyc1 or shifted to "exchange time + D ms" (a hypothetical relay).
Research replay on design data only; no orders, no sealed hours.
"""
import sys, json, time, pickle
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
from pathlib import Path
from datetime import datetime, UTC
from concurrent.futures import ProcessPoolExecutor
from mmx.data import Cache, settle_from_index
from mmx.sim import SimParams, run_window, MarketView

NS = 10**9
S = '/tmp/claude-0/s/731705863877/scratchpad/'
C = Path(S + 'mmcache')
ts = lambda *a: int(datetime(*a, tzinfo=UTC).timestamp())
T0, T1 = ts(2026, 11, 28, 3), ts(2026, 12, 3, 0)  # DESIGN2
THETA, W_MS = 0.5, 1000.0

# name -> (stream, kind, D ms or None for "as received")
FEEDS = {
    'none': None,
    'binance as received': ('lead_binance_perp_trades', 'lead', None),
    'binance +75 ms': ('lead_binance_perp_trades', 'lead', 75.0),
    'binance +60 ms': ('lead_binance_perp_trades', 'lead', 60.0),
    'binance +0 ms': ('lead_binance_perp_trades', 'lead', 0.0),
    'coinbase as received': ('spot_coinbase', 'spot', None),
    'coinbase +2 ms': ('spot_coinbase', 'spot', 2.0),
}
# name -> SimParams kwargs
TIMING = {
    'old sim (receive time), 100 ms orders': dict(latency_ms=100.0),
    'view as received, 100 ms orders': dict(latency_ms=100.0, venue_time=True),
    'view as received, 20 ms orders': dict(latency_ms=20.0, venue_time=True),
    'view 2 ms old, 2 ms orders': dict(latency_ms=2.0, venue_time=True, view_ms=2.0),
}


class Guarded:
    """Touch-joining maker; pulls the ask when the feed rose >= theta cents of P(Up) in the last
    W ms, the bid when it fell that much. No quotes if the feed is silent for 2 s."""

    def __init__(self, end, track, feed, theta=THETA, w_ms=W_MS, size=100.0, stop_s=35.0):
        self.end, self.track, self.feed, self.th, self.w, self.size, self.stop = end, track, feed, theta, int(w_ms * 1e6), size, stop_s

    def decide(self, mv: MarketView):
        if mv.t >= (self.end - self.stop) * NS or mv.best_bid <= 0 or mv.best_ask <= 0 or mv.best_ask <= mv.best_bid:
            return None, None
        g = self.track.at(mv.t)
        if g < 0:
            return None, None
        dp = self.track.dpdd_c[g]
        if not dp == dp:
            return None, None
        b = (mv.best_bid, self.size) if 5 <= mv.best_bid <= 95 else None
        a = (mv.best_ask, self.size) if 5 <= mv.best_ask <= 95 else None
        if self.feed is not None:
            arr, px = self.feed
            i = np.searchsorted(arr, mv.t, side='right') - 1
            j = np.searchsorted(arr, mv.t - self.w, side='right') - 1
            if i < 0 or j < 0 or mv.t - arr[i] > 2 * NS:
                return None, None
            m = dp * (px[i] - px[j])
            if m >= self.th:
                a = None
            elif m <= -self.th:
                b = None
        return b, a


def feed_arrays(cache, spec, t0, t1):
    stream, kind, d = spec
    z = (cache.spot if kind == 'spot' else cache.lead)(stream, t0 - 120, t1 + 120)
    arr = z['tw'] if d is None else z['te'] + int(d * 1e6)
    o = np.argsort(arr, kind='stable')
    return arr[o].astype(np.int64), z['px'][o]


def guard_ticks(feed, track, theta, w):
    """Arrival times at which the guard switches on (switch-off is caught by the 100 ms grid)."""
    arr, px = feed
    if len(arr) == 0:
        return np.zeros(0, np.int64)
    j = np.clip(np.searchsorted(arr, arr - w, side='right') - 1, 0, None)
    g = np.clip(np.searchsorted(track.grid_ns, arr, side='right') - 1, 0, None)
    m = track.dpdd_c[g] * (px - px[j])
    st = np.where(m >= theta, 1, np.where(m <= -theta, -1, 0))
    on = np.r_[False, (st[1:] != st[:-1]) & (st[1:] != 0)]
    return arr[on]


def rmid(bid, ask):
    bid = bid.astype(float); ask = ask.astype(float)
    return np.where((bid <= 0) & (ask <= 0), np.nan, (bid + np.where(ask > 0, ask, 100.0)) / 2)


TRACKS = None


def job(args):
    global TRACKS
    slug, y, cfgs = args
    if TRACKS is None:
        TRACKS = pickle.load(open(S + 'tracks-design2-received.pkl', 'rb'))
    if slug not in TRACKS:
        return None
    track = TRACKS[slug]
    cache = Cache(C); w = cache.window(slug); b = w.book
    if len(b.tw) < 10:
        return None
    mid = rmid(b.bid_px[:, 0], b.ask_px[:, 0])
    feeds = {}
    # same windows for every config: both guard feeds must cover the window
    for name in ('binance as received', 'coinbase as received'):
        feeds[name] = feed_arrays(cache, FEEDS[name], w.start, w.end)
        arr = feeds[name][0]
        k0, k1 = np.searchsorted(arr, [w.start * NS, w.end * NS])
        if k1 - k0 < 100 or arr[k0] > (w.start + 5) * NS or arr[k1 - 1] < (w.end - 40) * NS or np.diff(arr[k0:k1]).max() > 30 * NS:
            return None
    out = {}
    for ci, (tname, fname, frac, theta, w_ms) in enumerate(cfgs):
        spec = FEEDS[fname]
        if spec is not None and fname not in feeds:
            feeds[fname] = feed_arrays(cache, spec, w.start, w.end)
        feed = feeds.get(fname)
        ticks = guard_ticks(feed, track, theta, int(w_ms * 1e6)) if feed is not None else None
        res = run_window(w, Guarded(w.end, track, feed, theta, w_ms), SimParams(max_inv=10**9, queue_frac=frac, **TIMING[tname]),
                         y, (w.start + 5) * NS, (w.end - 1) * NS, extra_ticks=ticks)
        agg = {}
        for f in res.fills:
            def m(H):
                return float(y) if f.t + H * NS >= w.end * NS else float(mid[max(np.searchsorted(b.tw, f.t + H * NS, side='right') - 1, 0)])
            a = agg.setdefault(f.source, [0.0, 0.0, 0.0, 0.0])
            a[0] += f.qty
            for h, v in enumerate((f.side * (m(5) - f.px), f.side * (m(30) - f.px), f.side * (y - f.px))):
                if v == v:
                    a[1 + h] += f.qty * v
        out[ci] = (res.n_orders, agg)
    return slug, w.end - w.start, w.start // 900, out


def configs(which):
    if which == 'main':
        return [(t, f, fr, THETA, W_MS) for t in TIMING for f in FEEDS for fr in (1.0, 0.0)
                if not (t.startswith('old sim') and f != 'none')]
    if which == 'sens':  # guard settings, one timing, front of queue
        t = 'view as received, 20 ms orders'
        return [(t, f, 0.0, th, w) for f in ('binance as received', 'binance +75 ms', 'binance +0 ms', 'coinbase +2 ms')
                for th in (0.25, 0.5, 1.0) for w in (300.0, 1000.0, 3000.0) if not (th == THETA and w == W_MS)]
    raise SystemExit(which)


if __name__ == '__main__':
    which, step, outp = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    cfgs = configs(which)
    cache = Cache(C); brti = cache.brti_raw(T0 - 3600, T1 + 3600); jobs = []
    for slug in cache.slugs(T0, T1):
        w_s = int(datetime.strptime(slug[-16:], '%Y-%m-%d-%H%Mz').replace(tzinfo=UTC).timestamp()); dur = 900 if '-15m-' in slug else 300
        y = settle_from_index(brti, w_s, w_s + dur)
        if y is None or (w_s // dur) % step != 0:
            continue
        jobs.append((slug, y, cfgs))
    if len(sys.argv) > 4:
        jobs = jobs[:int(sys.argv[4])]
    t = time.time()
    with ProcessPoolExecutor(4) as ex:
        rows = [r for r in ex.map(job, jobs, chunksize=2) if r]
    json.dump(dict(cfgs=cfgs, rows=rows), open(outp, 'w'))
    print(f'{which}: {len(cfgs)} configs x {len(rows)} windows in {time.time() - t:.0f}s', flush=True)
