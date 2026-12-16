"""Who pays whom on PM US BTC windows? Every public print in DESIGN2 (simulation-free: a measurement).
Maker = the resting side. Per contract, in cents:
  spread earned = side x (mid just before the print - print price)      (book snapshot received >= 30 ms before the print)
  move against  = -side x (mid later - mid before)                      (how far the price then went against the resting side)
  maker result  = spread earned - move against = side x (mid later - print price)
Split by how long the print's price level had been the best price ("age of the touch").
"""
import sys, pickle, math
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
from pathlib import Path
from mmx.data import Cache
S = '/tmp/claude-0/s/731705863877/scratchpad/'; NS = 10**9; MS = 10**6
f, m = pickle.load(open(S + 'takerfeat-design2.pkl', 'rb')); cache = Cache(Path(S + 'mmcache')); R = []
for w_i, slug in enumerate(m['slug']):
    w = cache.window(slug); b, tr = w.book, w.trades
    if len(tr.tt) < 5 or len(b.tw) < 50: continue
    bid = b.bid_px[:, 0].astype(float); ask = b.ask_px[:, 0].astype(float); okb = (bid > 0) & (ask > 0); mid = np.where(okb, (bid + ask) / 2, np.nan)
    # time since the current best bid / ask price was set (age of the touch), per snapshot
    def age(px):
        ch = np.concatenate([[True], px[1:] != px[:-1]]); start = np.maximum.accumulate(np.where(ch, b.tw, 0)); return (b.tw - start) / NS
    abid, aask = age(bid), age(ask)
    i = np.searchsorted(b.tw, tr.tt - 30 * MS, side='right') - 1; ii = np.clip(i, 0, None)
    sm = np.where(tr.taker_buy, -1.0, 1.0); px = tr.px.astype(float); m0 = mid[ii]
    def later(dt):
        j = np.searchsorted(b.tw, tr.tt + dt * NS, side='right') - 1; return np.where(tr.tt + dt * NS < (w.end - 2) * NS, mid[np.clip(j, 0, None)], np.nan)
    y = float(m['y'][w_i]); tte = w.end - tr.tt / NS
    good = (i >= 0) & np.isfinite(m0) & (m0 >= 5) & (m0 <= 95) & (tte >= 70) & (tr.tt / NS >= w.start + 5)
    at_touch = np.where(sm > 0, px == bid[ii], px == ask[ii]); ag = np.where(sm > 0, abid[ii], aask[ii]); spr = ask[ii] - bid[ii]
    R.append(np.column_stack([np.full(good.sum(), m['blk'][w_i]), tr.qty[good], (sm * (m0 - px))[good], (sm * (later(5) - m0))[good], (sm * (later(60) - m0))[good], (sm * (y - px))[good], at_touch[good], ag[good], spr[good], np.full(good.sum(), m['dur'][w_i])]))
A = np.concatenate(R); bk, q, se, mv5, mv60, ps, touch, ag, spr, dur = A.T; touch = touch > 0; nb = len(set(bk)); hours = 117.0
def line(label, sel):
    k5 = sel & np.isfinite(mv5); k60 = sel & np.isfinite(mv60); w = lambda v, k: (q[k] * v[k]).sum() / q[k].sum()
    d = {}
    for b_, vv in zip(bk[sel], (q * ps)[sel]): d[b_] = d.get(b_, 0.0) + vv
    g = np.array(list(d.values()) + [0.0] * (nb - len(d))); t = g.mean() / (g.std(ddof=1) / math.sqrt(len(g)))
    print(f'  {label:44s} {q[sel].sum() / len(set(bk)) * 96:>12,.0f} {w(se, sel):>+7.2f} {w(se, k5) + w(mv5, k5):>+9.2f} {w(se, k60) + w(mv60, k60):>+9.2f} {w(ps, sel):>+8.2f} {t:>+6.1f}')
print(f'DESIGN2, all public prints with 70 s or more left and mid 5-95: {len(A):,} prints, {q.sum():,.0f} contracts, {nb} 15-minute blocks')
print(f"  {'':44s} {'contracts/day':>12s} {'spread':>7s} {'at 5 s':>9s} {'at 60 s':>9s} {'settle':>8s} {'t':>6s}   (maker result, cents per contract)")
line('all prints', np.ones(len(A), bool)); line('15m windows', dur == 900); line('5m windows', dur == 300)
line('at the best price shown before the print', touch); line('at a worse price for the taker (deeper)', ~touch & (se > 0.0) & ~touch); 
for lo, hi in ((0, 0.2), (0.2, 1), (1, 5), (5, 30), (30, 1e9)): line(f'best price was set {lo:g} to {hi:g} s earlier', touch & (ag >= lo) & (ag < hi))
for s_ in (1, 2, 3): line(f'spread before the print = {s_}c', touch & (spr == s_))
line('spread before the print >= 4c', touch & (spr >= 4))
