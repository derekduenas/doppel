"""Taker brain, maker hands: what did resting orders earn when they sat on the side the 2-second
model predicted? DESIGN2, simulation from public PM US prints, walk-forward by day.

For every print: the maker is the side that was resting (bought if the taker sold). The model's
prediction is the one made at the last whole second at least 100 ms before the print, so a quote
placed on that prediction would already be resting. "Agreement" = maker side x prediction (cents):
positive means the resting order was on the side the model expected the price to move to.
Maker result per contract = side x (later value - print price); no fee (PM US maker fee is 0).
This measures the prize by signal bucket for ALL resting orders. It is not yet our share: that
depends on queue position (touch prints) or on being first at a better price.
"""
import sys, pickle, math
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
from pathlib import Path
from scipy.stats import norm
from mmx.data import Cache
S = '/tmp/claude-0/s/731705863877/scratchpad/'; NS = 10**9; MS = 10**6
f, m = pickle.load(open(S + 'takerfeat-design2.pkl', 'rb')); z = dict(np.load(S + 'model/feat-design2.npz')); x = dict(np.load(S + 'model/flow-design2.npz'))
NAMES = ['bofi1', 'bofi5', 'bofi30', 'bofi120', 'sv5', 'br1', 'br5', 'br30', 'br120', 'hofi5', 'hofi30', 'hlead5', 'cbr5', 'bdev', 'gap', 'mom60', 'mom300', 'flow10', 'flow60', 'dm30', 'imb']
n = len(f['t']); mid = f['mid']; wi = f['wi']; day = x['day'].astype(int); blk = z['blk']
base = f['valid'] & x['ok'] & np.isfinite(z['zF']) & (mid >= 5) & (mid <= 95) & (f['tte'] >= 70)
X = np.column_stack([np.nan_to_num((z[k] if k in z else x[k]) * 100.0 * norm.pdf(z['zM'])) for k in NAMES]); days = sorted(set(day[base]))
H = 2; tgt = np.full(n, np.nan); tgt[:-H] = np.where(wi[H:] == wi[:-H], mid[H:] - mid[:-H], np.nan)
ok = base & np.isfinite(tgt); pred = np.full(n, np.nan); sub = ok & (f['t'] // NS % 2 == 0)
for d_ in days[1:]:
    trn = sub & (day < d_); tst = base & (day == d_); A = X[trn]; sd = A.std(0); sd[sd == 0] = 1
    pred[tst] = (X[tst] / sd) @ np.linalg.solve((A / sd).T @ (A / sd) + 50.0 * np.eye(A.shape[1]), (A / sd).T @ tgt[trn])
np.save(S + 'model/pred2-design2.npy', pred)
cache = Cache(Path(S + 'mmcache')); out = []
for w_i, slug in enumerate(m['slug']):
    r0, k = int(m['row0'][w_i]), int(m['n'][w_i])
    if not np.isfinite(pred[r0:r0 + k]).any(): continue
    w = cache.window(slug); b, tr = w.book, w.trades
    if len(tr.tt) == 0: continue
    tr_ = f['t'][r0:r0 + k]; j = np.searchsorted(tr_, tr.tt - 100 * MS, side='right') - 1; jj = np.clip(j, 0, k - 1); row = r0 + jj
    good = (j >= 0) & (tr.tt - tr_[jj] < 1100 * MS) & np.isfinite(pred[row])
    bmid = np.where((b.bid_px[:, 0] > 0) & (b.ask_px[:, 0] > 0), (b.bid_px[:, 0] + b.ask_px[:, 0]) / 2.0, np.nan)
    def mark(dt):
        i = np.searchsorted(b.tw, tr.tt + dt * NS, side='right') - 1; v = bmid[np.clip(i, 0, None)]
        return np.where((tr.tt + dt * NS < (w.end - 2) * NS) & (i >= 0), v, np.nan)
    sm = np.where(tr.taker_buy, -1.0, 1.0); px = tr.px.astype(float); y = f['y'][row]
    touch = np.where(sm > 0, px == f['bb'][row], px == f['ba'][row]); inside = np.where(sm > 0, px > f['bb'][row], px < f['ba'][row])
    for g in np.nonzero(good)[0]:
        out.append((blk[row[g]], day[row[g]], sm[g] * pred[row[g]], tr.qty[g], sm[g] * (mark(5)[g] - px[g]) if False else 0.0, 0.0, sm[g] * (y[g] - px[g]), touch[g], inside[g], sm[g], px[g], f['tte'][row[g]]))
    m5, m60 = mark(5), mark(60); base_i = len(out) - int(good.sum())
    for q, g in enumerate(np.nonzero(good)[0]):
        o = list(out[base_i + q]); o[4] = sm[g] * (m5[g] - px[g]); o[5] = sm[g] * (m60[g] - px[g]); out[base_i + q] = tuple(o)
A = np.array(out, dtype=float); np.save(S + 'model/passive-prints.npy', A)
bk, dy, ag, qty, p5, p60, ps, touch, inside = A[:, 0], A[:, 1], A[:, 2], A[:, 3], A[:, 4], A[:, 5], A[:, 6], A[:, 7] > 0, A[:, 8] > 0
nd = len(set(dy)); nb = len(set(blk[np.isfinite(pred)]))
def tstat(sel, v):
    d = {}
    for b_, vv in zip(bk[sel], (qty * v)[sel]):
        if vv == vv: d[b_] = d.get(b_, 0.0) + vv
    g = np.array(list(d.values()) + [0.0] * max(nb - len(d), 0)); return g.mean() / (g.std(ddof=1) / math.sqrt(len(g))) if g.std() > 0 else 0.0
def wmean(sel, v):
    k_ = sel & np.isfinite(v); return (qty[k_] * v[k_]).sum() / max(qty[k_].sum(), 1e-9)
print(f'DESIGN2, SIMULATION from public prints. Test days {nd}, 15-minute blocks {nb}, prints {len(A)}, contracts {qty.sum():,.0f}. Maker fee 0.')
for label, cat in (('all prints', np.ones(len(A), bool)), ('prints at the best price shown a second earlier', touch), ('prints at a better price than was shown', inside)):
    print(f'\n{label}:')
    print(f"  {'agreement (c)':>16s} {'contracts/day':>13s} {'c/ct at 5 s':>11s} {'c/ct at 60 s':>12s} {'c/ct settle':>11s} {'t settle':>8s} {'$ a day, settle':>15s}")
    for lo, hi in ((-9, -0.75), (-0.75, -0.25), (-0.25, 0.25), (0.25, 0.75), (0.75, 1.25), (1.25, 9)):
        sel = cat & (ag >= lo) & (ag < hi)
        if sel.sum() < 30: continue
        print(f"  {lo:>+7.2f} to {hi:>+5.2f} {qty[sel].sum() / nd:>13,.0f} {wmean(sel, p5):>+11.2f} {wmean(sel, p60):>+12.2f} {wmean(sel, ps):>+11.2f} {tstat(sel, ps):>+8.1f} {(qty * ps)[sel].sum() / 100 / nd:>+15,.0f}")
