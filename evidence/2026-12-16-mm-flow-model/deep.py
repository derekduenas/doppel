"""Slow deep ladder gated by the 2-second model. DESIGN2, simulation, walk-forward predictions (passive.py).

Rule: once a second, rest 100 contracts D ticks behind the best price (bid - D to buy, ask + D to
sell) for one second, then cancel and re-place from the new book. No speed needed: one decision a
second, 100 ms to reach the book. Maker fee 0.
Fills (conservative): only when takers print THROUGH our price (a sell below our bid, a buy above
our ask) between 100 ms and 1.1 s after the decision. Prints exactly at our price are not counted
(we would be last in that queue). Size = min(100, contracts printed through). At most 300 contracts
a side a window.
Gates: both = no model; signal = only the side the model expects the price to move TO (buy when it
predicts up); safe = both sides except the side the model expects to be run over; against = placebo.
usage: deep.py [D=1,2,3] [theta=0.25,0.5]
"""
import sys, pickle, math
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
from pathlib import Path
from mmx.data import Cache
S = '/tmp/claude-0/s/731705863877/scratchpad/'; NS = 10**9; MS = 10**6
OPT = dict(a.split('=', 1) for a in sys.argv[1:] if '=' in a)
DS = [int(v) for v in OPT.get('D', '1,2,3').split(',')]; THS = [float(v) for v in OPT.get('theta', '0.25,0.5').split(',')]
f, m = pickle.load(open(S + 'takerfeat-design2.pkl', 'rb')); z = dict(np.load(S + 'model/feat-design2.npz')); x = dict(np.load(S + 'model/flow-design2.npz'))
pred = np.load(S + 'model/pred2-design2.npy'); blk = z['blk']; day = x['day'].astype(int)
cand = np.isfinite(pred) & (f['bb'] > 0) & (f['ba'] > f['bb'])
cache = Cache(Path(S + 'mmcache')); out = []          # blk, day, s*pred, s, D, qty, p5, p60, settle, window, dur
for w_i, slug in enumerate(m['slug']):
    r0, k = int(m['row0'][w_i]), int(m['n'][w_i]); rows = np.nonzero(cand[r0:r0 + k])[0] + r0
    if len(rows) == 0: continue
    w = cache.window(slug); b, tr = w.book, w.trades; o = np.argsort(tr.tt, kind='stable'); tt = tr.tt[o]; px = tr.px[o].astype(float); q = tr.qty[o].astype(float); tb = tr.taker_buy[o]
    bmid = np.where((b.bid_px[:, 0] > 0) & (b.ask_px[:, 0] > 0), (b.bid_px[:, 0] + b.ask_px[:, 0]) / 2.0, np.nan)
    t = f['t'][rows]; i0 = np.searchsorted(tt, t + 100 * MS, side='right'); i1 = np.searchsorted(tt, t + 1100 * MS, side='right')
    def mark(dt):
        i = np.searchsorted(b.tw, t + dt * NS, side='right') - 1; return np.where((t + dt * NS < (w.end - 2) * NS) & (i >= 0), bmid[np.clip(i, 0, None)], np.nan)
    m5, m60 = mark(5), mark(60)
    for n_, r in enumerate(rows):
        if i1[n_] == i0[n_]: continue
        sl = slice(i0[n_], i1[n_]); p_, q_, b_ = px[sl], q[sl], tb[sl]
        for D in DS:
            for s in (1, -1):
                our = f['bb'][r] - D if s > 0 else f['ba'][r] + D
                if not 1 <= our <= 99: continue
                fill = min(100.0, float(q_[(~b_ & (p_ < our)) if s > 0 else (b_ & (p_ > our))].sum()))
                if fill > 0: out.append((blk[r], day[r], s * pred[r], s, D, fill, s * (m5[n_] - our), s * (m60[n_] - our), s * (f['y'][r] - our), w_i, f['dur'][r]))
A = np.array(out); np.save(S + 'model/deep-fills.npy', A)
bk, dy, ag, sd_, DD, qty, p5, p60, ps, wid, dur = A.T; nb = len(set(blk[np.isfinite(pred)])); hours = nb / 4.0
print(f'DESIGN2, SIMULATION, walk-forward. {nb} 15-minute blocks ({hours:.0f} hours). $ figures are per 24 hours. Maker fee 0.')
def run(label, sel):
    keep = np.zeros(len(A), bool); used = {}
    for i in np.nonzero(sel)[0]:
        key = (wid[i], sd_[i]); u = used.get(key, 0.0)
        if u < 300: keep[i] = True; used[key] = u + qty[i]
    if keep.sum() < 20: print(f'  {label:30s} fills {int(keep.sum())}'); return
    def t_of(v):
        d = {}
        for b_, vv in zip(bk[keep], (qty * v)[keep]):
            if vv == vv: d[b_] = d.get(b_, 0.0) + vv
        g = np.array(list(d.values()) + [0.0] * max(nb - len(d), 0)); return g.mean() / (g.std(ddof=1) / math.sqrt(len(g)))
    wm = lambda v: np.nansum((qty * v)[keep]) / qty[keep & np.isfinite(v)].sum()
    dsum = [round(float((qty * ps)[keep & (dy == d)].sum() / 100)) for d in sorted(set(dy))]
    print(f'  {label:30s} fills {int(keep.sum()):>6d}  contracts/day {qty[keep].sum() / hours * 24:>8,.0f}  c/ct 5s {wm(p5):+.2f} (t {t_of(p5):+.1f})  60s {wm(p60):+.2f} (t {t_of(p60):+.1f})  settle {wm(ps):+.2f} (t {t_of(ps):+.1f})  $/day 60s {np.nansum((qty * p60)[keep]) / 100 / hours * 24:>+7,.0f}  settle {(qty * ps)[keep].sum() / 100 / hours * 24:>+7,.0f}  by day {dsum}')
for D in DS:
    d_ = DD == D
    print(f'\n=== {D} tick(s) behind the best price'); run('both sides (no model)', d_)
    for th in THS:
        print(f' theta {th}c:'); run('signal side only', d_ & (ag >= th)); run('safe: pull the side at risk', d_ & (ag > -th)); run('against (placebo)', d_ & (ag <= -th))
