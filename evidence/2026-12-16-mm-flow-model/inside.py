"""Taker brain, maker hands (concrete rule). DESIGN2, simulation, walk-forward predictions from passive.py.

Rule: each second, if the spread is 2c or more, rest ONE order of 100 contracts one tick inside the
spread (bid+1 to buy, ask-1 to sell), for one second, then cancel. Maker fee 0.
  gate 'signal':  only on the side the 2-second model predicts, when |prediction| >= theta
  gate 'both':    both sides every second (no model)  -- the control
  gate 'against': only on the side AGAINST the prediction -- the placebo
Fills (conservative): our order reaches the book 100 ms after the decision. If by 150 ms the book
already shows someone else at our price or better, we get nothing. Otherwise we are first at the
best price and are filled by takers on the other side printing at our price or worse for them,
from 100 ms to 1.1 s after the decision, up to 100 contracts. At most 300 contracts a side a window.
Result per contract = side x (value - our price): value = mid 5 s and 60 s later, and settlement.
"""
import sys, pickle, math
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
from pathlib import Path
from mmx.data import Cache
S = '/tmp/claude-0/s/731705863877/scratchpad/'; NS = 10**9; MS = 10**6
f, m = pickle.load(open(S + 'takerfeat-design2.pkl', 'rb')); z = dict(np.load(S + 'model/feat-design2.npz')); x = dict(np.load(S + 'model/flow-design2.npz'))
pred = np.load(S + 'model/pred2-design2.npy'); blk = z['blk']; day = x['day'].astype(int)
spread = f['ba'] - f['bb']; cand = np.isfinite(pred) & (spread >= 2) & (f['bb'] > 0)
tot = int(np.isfinite(pred).sum()); print(f'DESIGN2, SIMULATION. Decision seconds with a prediction: {tot}; with spread >= 2c: {int(cand.sum())} ({100 * cand.sum() / tot:.0f}%)')
cache = Cache(Path(S + 'mmcache')); out = []           # rows: blk, day, s*pred, s, qty, pnl5, pnl60, pnl_settle
for w_i, slug in enumerate(m['slug']):
    r0, k = int(m['row0'][w_i]), int(m['n'][w_i]); rows = np.nonzero(cand[r0:r0 + k])[0] + r0
    if len(rows) == 0: continue
    w = cache.window(slug); b, tr = w.book, w.trades; o = np.argsort(tr.tt, kind='stable'); tt = tr.tt[o]; px = tr.px[o].astype(float); q = tr.qty[o].astype(float); tb = tr.taker_buy[o]
    bmid = np.where((b.bid_px[:, 0] > 0) & (b.ask_px[:, 0] > 0), (b.bid_px[:, 0] + b.ask_px[:, 0]) / 2.0, np.nan)
    for r in rows:
        t = int(f['t'][r]); ib = np.searchsorted(b.tw, t + 150 * MS, side='right') - 1
        i0, i1 = np.searchsorted(tt, t + 100 * MS, side='right'), np.searchsorted(tt, t + 1100 * MS, side='right')
        for s in (1, -1):
            our = f['bb'][r] + 1 if s > 0 else f['ba'][r] - 1
            if ib >= 0 and ((s > 0 and b.bid_px[ib, 0] >= our) or (s < 0 and 0 < b.ask_px[ib, 0] <= our)): fill = 0.0
            else:
                sl = slice(i0, i1); hit = (~tb[sl] & (px[sl] <= our)) if s > 0 else (tb[sl] & (px[sl] >= our)); fill = min(100.0, float(q[sl][hit].sum()))
            if fill <= 0: out.append((blk[r], day[r], s * pred[r], s, 0.0, 0.0, 0.0, 0.0, w_i)); continue
            def mark(dt):
                if t + dt * NS >= (w.end - 2) * NS: return np.nan
                i = np.searchsorted(b.tw, t + dt * NS, side='right') - 1; return bmid[i] if i >= 0 else np.nan
            out.append((blk[r], day[r], s * pred[r], s, fill, s * (mark(5) - our), s * (mark(60) - our), s * (f['y'][r] - our), w_i))
A = np.array(out); np.save(S + 'model/inside-orders.npy', A)
bk, dy, ag, sd_, qty, p5, p60, ps, wid = A.T; nd = len(set(dy)); nb = len(set(blk[np.isfinite(pred)]))
def run(label, sel):
    # cap 300 contracts a side a window, in time order (rows are already in time order within a window)
    keep = np.zeros(len(A), bool); used = {}
    for i in np.nonzero(sel & (qty > 0))[0]:
        key = (wid[i], sd_[i]); u = used.get(key, 0.0)
        if u < 300: keep[i] = True; used[key] = u + qty[i]
    posted = int(sel.sum()); n = int(keep.sum())
    if n < 20: print(f'  {label:28s} orders {posted:>7d}  fills {n}'); return
    def t_of(v):
        d = {}
        for b_, vv in zip(bk[keep], (qty * v)[keep]):
            if vv == vv: d[b_] = d.get(b_, 0.0) + vv
        g = np.array(list(d.values()) + [0.0] * max(nb - len(d), 0)); return g.mean() / (g.std(ddof=1) / math.sqrt(len(g)))
    wm = lambda v: np.nansum((qty * v)[keep]) / qty[keep & np.isfinite(v)].sum()
    dsum = [round(float((qty * ps)[keep & (dy == d)].sum() / 100)) for d in sorted(set(dy))]
    print(f'  {label:28s} orders {posted:>7d}  filled {100 * n / posted:>4.1f}%  contracts/day {qty[keep].sum() / nd:>8,.0f}  c/ct 5s {wm(p5):+.2f} (t {t_of(p5):+.1f})  60s {wm(p60):+.2f} (t {t_of(p60):+.1f})  settle {wm(ps):+.2f} (t {t_of(ps):+.1f})  $/day {(qty * ps)[keep].sum() / 100 / nd:>+7,.0f}  by day {dsum}')
print('\ncontrol, no model:'); run('both sides, every second', np.ones(len(A), bool))
for th in (0.25, 0.5, 0.75, 1.0):
    print(f'\ntheta {th}c:'); run('signal side', ag >= th); run('against the signal (placebo)', ag <= -th)
