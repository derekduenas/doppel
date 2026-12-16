"""Delta-gated latency taker on PM US BTC windows (design data only, simulation).

Idea. A window pays 1 if the 60 s index average before the end beats the 60 s average before
the start. With p the market's own probability, s the per-second volatility and T the effective
seconds left, a log move r in spot shifts fair value by
    dP = phi(Phi^-1(p)) * r / (s * sqrt(T)),      T = max(seconds_left - 40, 10)
(T drops 40 s because the final 60 s are averaged: variance of the average is 60/3).
The taker fires on the first Binance move whose predicted shift pays for the trade:
    kappa * |dP| - fee(price) - (price - mid) >= margin
and sends one immediate-or-cancel limit order that takes every level passing that test.
No strike or index is needed: p comes from the PM US mid 200 ms before the move.

Move r: trade price vs the last price 50 ms earlier, after 500 ms of quiet (within 1 bp), as in
jumpdef.py, but with no fixed bp threshold; at most one order per window per second.
s: std of 1 s Binance log returns over the trailing 900 s (causal).
Fill bounds: upper = book in effect at arrival (venue time); lower = only what the NEXT snapshot
after arrival still offers at passing prices. Fee: full 2027 rate, 0.0695 p (1-p) per contract.
P&L: mid 5 s after the move, and settlement, both net of the fee.
"""
import sys, math
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
from pathlib import Path
from datetime import datetime, UTC
from scipy.stats import norm
from mmx.data import Cache, settle_from_index

NS = 10**9; MS = 10**6
C = Path('/tmp/claude-0/s/731705863877/scratchpad/mmcache')
ts = lambda *a: int(datetime(*a, tzinfo=UTC).timestamp())
T0, T1 = ts(2026, 11, 28, 3), ts(2026, 12, 3, 0)   # DESIGN2
CAP = float(sys.argv[1]) if len(sys.argv) > 1 else 100.0
ARR = [0, 30, 65, 80, 95, 110, 135]
KAPPA = [1.0, 0.5]; MARGIN = [1.0, 2.0, 3.0]
MINBP = 0.5  # ignore moves below half a basis point (noise floor, not tuned)


def last(t, v, at):
    i = np.searchsorted(t, at, side='right') - 1
    return np.where(i >= 0, v[np.clip(i, 0, None)], np.nan)

def srt(t, v):
    o = np.argsort(t, kind='stable'); return t[o], v[o]

def fee_c(px):  # cents per contract, full fee
    return 6.95 * (px / 100.0) * (1 - px / 100.0)

def walk(px, qty, sgn, fair_edge_px, margin, cap):
    """Take levels while kappa*dP - fee - (price-mid) >= margin. fair_edge_px = mid + sgn*kappa*dP.
    Returns (contracts, cost-weighted price sum)."""
    got = 0.0; cost = 0.0
    for a, q in zip(px, qty):
        if a <= 0 or a >= 100 or q <= 0: continue
        if sgn * (fair_edge_px - a) - fee_c(a) < margin: break
        t = min(float(q), cap - got)
        got += t; cost += t * a
        if got >= cap: break
    return got, cost

rows = {}  # (dur, A, kappa, margin, mode) -> list of (block, qty, pnl5, pnl_settle)
n_sig = {}
hours = set(); h = T0
cache0 = Cache(C); brti = cache0.brti_raw(T0 - 3600, T1 + 3600)
while h < T1:
    cache = Cache(C)
    bz = cache.lead('lead_binance_perp_trades', h - 910, h + 3605)
    if len(bz['te']) < 1000:
        h += 3600; continue
    bte, bpx = srt(bz['te'], np.log(bz['px']))
    # causal per-second volatility: std of 1 s returns over the trailing 900 s
    grid = np.arange((h - 905) * NS, (h + 3601) * NS, NS)
    g = last(bte, bpx, grid); r1 = np.diff(g)
    ref = last(bte, bpx, bte - 50 * MS); refq = last(bte, bpx, bte - 550 * MS)
    d = bpx - ref
    cand = np.nonzero((np.abs(d) * 1e4 >= MINBP) & (np.abs(ref - refq) * 1e4 < 1.0) & (bte >= h * NS + NS) & (bte < (h + 3600) * NS - 2 * NS))[0]
    pm = []
    for slug in cache.slugs(h - 900, h + 4500):
        w = cache.window(slug); b = w.book
        y = settle_from_index(brti, w.start, w.end)
        if len(b.tw) < 100 or y is None: continue
        lag = np.clip(-np.nan_to_num(b.tt_lag_ms), 0, 100)
        tv = np.maximum.accumulate(b.tw - (lag * MS).astype(np.int64))
        bid = b.bid_px[:, 0].astype(float); ask = b.ask_px[:, 0].astype(float)
        mid = np.where((bid <= 0) | (ask <= 0), np.nan, (bid + ask) / 2)
        pm.append((w, tv, mid, float(y)))
    if pm: hours.add(h)
    # volatility at each candidate (vectorised): rolling std of 1 s returns over the trailing 900 s
    rr = np.where(np.isfinite(r1), r1, 0.0); ok1 = np.isfinite(r1).astype(float)
    c1 = np.concatenate([[0.0], np.cumsum(rr)]); c2 = np.concatenate([[0.0], np.cumsum(rr * rr)]); cn = np.concatenate([[0.0], np.cumsum(ok1)])
    kk = np.clip(((bte[cand] - grid[0]) // NS).astype(int), 0, len(r1)); k0 = np.clip(kk - 900, 0, None)
    n = cn[kk] - cn[k0]; mu = (c1[kk] - c1[k0]) / np.maximum(n, 1)
    vol = np.sqrt(np.maximum((c2[kk] - c2[k0]) / np.maximum(n, 1) - mu * mu, 0.0)); vol[n <= 300] = np.nan
    ct = bte[cand]; cd = d[cand]
    for w, tv, mid, y in pm:
        bk = w.book; dur = w.end - w.start
        left = w.end - ct / NS
        m0 = last(tv, mid, ct - 200 * MS)
        with np.errstate(invalid='ignore', divide='ignore'):
            dP = 100.0 * norm.pdf(norm.ppf(m0 / 100.0)) * np.abs(cd) / (vol * np.sqrt(np.maximum(left - 40.0, 10.0)))
            base = (ct / NS >= w.start + 20) & (left >= 60) & (m0 >= 5) & (m0 <= 95) & np.isfinite(dP)
            fee0 = 6.95 * (m0 / 100.0) * (1 - m0 / 100.0)
        for kap in KAPPA:
            for mg in MARGIN:
                with np.errstate(invalid='ignore'):
                    idx = np.nonzero(base & (kap * dP - fee0 - 0.5 >= mg))[0]
                prev = -10**18
                for i in idx:
                    on = int(ct[i])
                    if on - prev < NS: continue
                    prev = on
                    sgn = 1 if cd[i] > 0 else -1
                    edge_px = float(m0[i]) + sgn * kap * float(dP[i])
                    n_sig[(dur, kap, mg)] = n_sig.get((dur, kap, mg), 0) + 1
                    j5 = np.searchsorted(tv, on + 5 * NS, side='right') - 1; m5 = mid[j5]
                    if not m5 == m5: continue
                    for A in ARR:
                        j = np.searchsorted(tv, on + A * MS, side='right') - 1
                        if j < 0 or j + 1 >= len(tv): continue
                        for mode, jj in (('upper', j), ('lower', j + 1)):
                            if sgn > 0: px, qty = bk.ask_px[jj], bk.ask_qty[jj]
                            else: px, qty = bk.bid_px[jj], bk.bid_qty[jj]
                            got, cost = walk(px, qty, sgn, edge_px, mg, CAP)
                            if mode == 'lower':
                                gu, _ = walk(bk.ask_px[j] if sgn > 0 else bk.bid_px[j], bk.ask_qty[j] if sgn > 0 else bk.bid_qty[j], sgn, edge_px, mg, CAP)
                                if got > gu and got > 0: cost *= gu / got; got = gu
                            if got <= 0: continue
                            avg = cost / got
                            p5 = got * (sgn * (m5 - avg) - fee_c(avg)); ps = got * (sgn * (y - avg) - fee_c(avg))
                            rows.setdefault((dur, A, kap, mg, mode), []).append((on // (900 * NS), got, p5, ps))
    h += 3600

def tstat(blocks, v, nb):
    s = {}
    for b, x in zip(blocks, v): s[b] = s.get(b, 0.0) + x
    x = np.array(list(s.values()) + [0.0] * max(nb - len(s), 0))
    return x.mean() / (x.std(ddof=1) / math.sqrt(len(x))) if len(x) > 1 and x.std() > 0 else 0.0

H = len(hours); nb = H * 4
print(f'SIMULATED. DESIGN2, {H} hours with PM US books. Binance perp trigger on its own clock; cap {CAP:g} contracts per order; full 2027 fee; 18 configurations (2 kappa x 3 margins x 15m/5m... all shown).')
days = sorted({int(x[0]) * 900 // 86400 for r in rows.values() for x in r})
for dur in (900, 300):
    for kap in KAPPA:
        for mg in MARGIN:
            print(f"\n{dur // 60}m  kappa {kap:g}  margin {mg:g}c  signals {n_sig.get((dur, kap, mg), 0)} ({n_sig.get((dur, kap, mg), 0) / H * 24:.0f}/day)")
            print(f"{'arrive':>8s} {'bound':>6s} {'orders':>7s} {'contracts':>10s} {'5s c/ct':>8s} {'t':>6s} {'$/day':>8s} {'settle c/ct':>11s} {'t':>6s} {'$/day':>8s}  days+")
            for A in ARR:
                for mode in ('upper', 'lower'):
                    r = rows.get((dur, A, kap, mg, mode), [])
                    if not r: print(f'{A:>5d} ms {mode:>6s}       0'); continue
                    blk = [x[0] for x in r]; q = sum(x[1] for x in r); f = [x[2] for x in r]; st = [x[3] for x in r]
                    dd = {}
                    for x in r: dd[int(x[0]) * 900 // 86400] = dd.get(int(x[0]) * 900 // 86400, 0.0) + x[2]
                    print(f"{A:>5d} ms {mode:>6s} {len(r):7d} {q:10,.0f} {sum(f) / q:+8.2f} {tstat(blk, f, nb):+6.1f} {sum(f) / 100 / H * 24:+8,.0f} {sum(st) / q:+11.2f} {tstat(blk, st, nb):+6.1f} {sum(st) / 100 / H * 24:+8,.0f}  {sum(v > 0 for v in dd.values())}/{len(days)}")
