"""Kalshi guard under venue-time matching, K-DESIGN 15m windows. Research replay; no orders."""
import sys, math, pickle
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm'); sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad')
import numpy as np
from concurrent.futures import ProcessPoolExecutor
from mmx.data import Cache
from mmx.sim import SimParams, run_window
import qsim, qsim_k
NS = 10**9
W = qsim_k.W
TIMING = {
    'old sim (receive time), 100 ms orders': dict(latency_ms=100.0),
    'old sim (receive time), 20 ms orders': dict(latency_ms=20.0),
    'view as received, 100 ms orders': dict(latency_ms=100.0, venue_time=True),
    'view as received, 20 ms orders': dict(latency_ms=20.0, venue_time=True),
    'view 2 ms old, 2 ms orders': dict(latency_ms=2.0, venue_time=True, view_ms=2.0),
}
def job(args):
    i, theta, frac, tname, kview = args
    d = W[i]; cache = Cache(qsim.C); w = cache.window(d['slug']); b = w.book
    kb = d['kbid'][:, 0].astype(float); ka = d['kask'][:, 0].astype(float)
    kmid = np.where((kb <= 0) & (ka <= 0), np.nan, (kb + np.where(ka > 0, ka, 100.0)) / 2)
    chg = np.r_[True, kmid[1:] != kmid[:-1]]
    ticks = (d['ktw'][chg] + int(kview * 1e6)) if theta is not None else None
    t_from = max((w.start + 5) * NS, int(d['ktw'][0]) + NS)
    res = run_window(w, qsim_k.KGuard(w.end, d['ktw'], kmid, theta, 100.0, kview_ms=kview), SimParams(max_inv=10**9, queue_frac=frac, **TIMING[tname]), d['y'], t_from, (w.end - 1) * NS, extra_ticks=ticks)
    mid = qsim.rmid(b.bid_px[:, 0], b.ask_px[:, 0]); out = []
    for f in res.fills:
        m = lambda H: (float(d['y']) if f.t + H * NS >= w.end * NS else float(mid[max(np.searchsorted(b.tw, f.t + H * NS, side='right') - 1, 0)]))
        out.append((f.source, f.qty, f.side * (m(5) - f.px), f.side * (m(30) - f.px), f.side * (d['y'] - f.px)))
    return i, res.n_orders, out
def tstat(x): return x.mean() / (x.std(ddof=1) / math.sqrt(len(x))) if x.std() > 0 else 0.0
if __name__ == '__main__':
    hours = len(W) * 0.25
    print(f'K-DESIGN, {len(W)} fifteen-minute windows ({hours:.1f} h). Maker rests 100 at the best bid and ask. Kalshi is seen as received at nyc1 (about 21 ms after exchange time) unless stated; "-15 ms" is a hypothetical view next to Kalshi. t-scores are across the 20 windows.')
    cfgs = [(th, fr, t, kv) for t in TIMING for th in (None, 1.0) for fr in (1.0, 0.0) for kv in ((0,) if th is None else (0, -15))]
    with ProcessPoolExecutor(4) as ex:
        for th, fr, tname, kv in cfgs:
            rows = list(ex.map(job, [(i, th, fr, tname, kv) for i in range(len(W))]))
            per = {h: np.zeros(len(W)) for h in (0, 1, 2)}; src = {}; Q = 0
            for i, _, fills in rows:
                for s, q, m5, m30, st in fills:
                    Q += q; a = src.setdefault(s, [0.0, 0.0]); a[0] += q
                    for h, v in enumerate((m5, m30, st)):
                        if v == v:
                            per[h][i] += q * v / 100
                            if h == 0: a[1] += q * v / 100
            lab = f"{tname} | {'no guard' if th is None else 'Kalshi guard 1c' + (' (Kalshi 15 ms earlier)' if kv else '')} | {'back of queue' if fr else 'always first'}"
            print(f"  {lab}: {Q:,.0f} contracts | 5 s ${per[0].sum():+,.0f} ({100 * per[0].sum() / max(Q, 1):+.2f}c, t {tstat(per[0]):+.1f}, ${per[0].sum() / hours * 24:+,.0f}/day) | 30 s ${per[1].sum():+,.0f} (t {tstat(per[1]):+.1f}) | settle ${per[2].sum():+,.0f} (t {tstat(per[2]):+.1f})")
            print('      ' + ' | '.join(f"{name}: {100 * src[k][0] / Q:4.1f}%, 5 s {100 * src[k][1] / src[k][0]:+.2f}c" for k, name in (('print_at', 'queue fill'), ('print_through', 'trade through us'), ('cross', 'book through us')) if k in src), flush=True)
