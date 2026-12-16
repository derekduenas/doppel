"""Order-flow and volume features for the PM US taker model (DESIGN2 only: the only period with
Binance perp and Hyperliquid trades recorded). One row per window-second of the taker table.
Every input is taken at the recorder's RECEIVE time <= the row's decision time.

Units: moves are in units of the index's remaining std to settlement (Sd, from the model track),
so a feature of 1 means "one remaining standard deviation". Flow ratios are multiplied by
kap = (30-second realised std) / Sd, so the same flow counts for more near the close.
  bofi{1,5,30,120}  Binance perp signed volume / volume over W seconds, x kap
  bvs{1,5,30}       log(volume rate over W / volume rate over 600 s)        (unsigned, for the tree model)
  sv5               bvs5 x sign(Binance 5 s move) x kap                      (volume-confirmed move)
  br{1,5,30,120}    Binance perp move over W seconds / Sd
  hofi{5,30}        Hyperliquid signed volume ratio x kap;  hlead5 = (Hyperliquid - Binance 5 s move) / Sd
  cbr5              Coinbase trade-price move over 5 s / Sd
  bdev              (Binance perp - Coinbase) minus its own 300 s mean, / Sd   (perp premium jump)
  kap, spread, tte, dur5, day
"""
import sys, pickle
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
from pathlib import Path
from scipy.stats import norm
from mmx.data import Cache
S = '/tmp/claude-0/s/731705863877/scratchpad/'; NS = 10**9
f, m = pickle.load(open(S + 'takerfeat-design2.pkl', 'rb')); tr = pickle.load(open(S + 'tracks-design2-received.pkl', 'rb'))
from datetime import datetime, UTC
D0, D1 = int(datetime(2026, 11, 28, 3, tzinfo=UTC).timestamp()), int(datetime(2026, 12, 3, tzinfo=UTC).timestamp())   # DESIGN2
t = f['t']; n = len(t); T0, T1 = max(int(t.min() // NS) - 1000, D0), int(t.max() // NS) + 5
assert int(t.min() // NS) >= D0 and T1 <= D1 + 10, 'DESIGN2 only'
cache = Cache(Path(S + 'mmcache'))
Sd = np.full(n, np.nan)
for wi, slug in enumerate(m['slug']):
    ft = tr[slug]; r0, k = int(m['row0'][wi]), int(m['n'][wi]); g = np.searchsorted(ft.grid_ns, t[r0:r0 + k], side='right') - 1
    p = np.clip(ft.p_up_c[np.clip(g, 0, None)], 0.2, 99.8) / 100.0
    with np.errstate(divide='ignore', invalid='ignore'): sd = 100.0 * norm.pdf(norm.ppf(p)) / ft.dpdd_c[np.clip(g, 0, None)]
    Sd[r0:r0 + k] = np.where((g < 0) | ~np.isfinite(sd) | (sd <= 0), np.nan, sd)
grid = np.arange(T0, T1 + 1, dtype=np.int64) * NS                         # 1-second grid for prices
def feed(stream, signed):
    d = cache.lead(stream, T0, T1) if signed else cache.spot(stream, T0, T1)
    tw, px, sz = d['tw'], d['px'], d['sz']; sg = np.where(d['buy'] > 0, 1.0, -1.0) if signed else np.zeros(len(tw))
    cv = np.concatenate([[0.0], np.cumsum(sz)]); cs = np.concatenate([[0.0], np.cumsum(sg * sz)])
    def idx(at): return np.searchsorted(tw, at, side='right')
    def vol(at, W): return cv[idx(at)] - cv[idx(at - W * NS)]
    def sig(at, W): return cs[idx(at)] - cs[idx(at - W * NS)]
    def price(at):
        i = idx(at) - 1; ok = (i >= 0) & (at - tw[np.clip(i, 0, None)] < 5 * NS)       # stale after 5 s without a trade
        return np.where(ok, np.log(px[np.clip(i, 0, None)]), np.nan)
    return vol, sig, price
bv, bs, bpx = feed('lead_binance_perp_trades', True); hv, hs, hpx = feed('lead_hyperliquid_trades', True); _, _, cpx = feed('spot_coinbase', False)
P = np.exp(bpx(t))
g1 = np.nan_to_num(np.diff(bpx(grid), prepend=np.nan)); ok1 = np.isfinite(np.diff(bpx(grid), prepend=np.nan)).astype(float)
c2 = np.concatenate([[0.0], np.cumsum(g1 * g1)]); cn = np.concatenate([[0.0], np.cumsum(ok1)])
gi = np.clip((t // NS - T0).astype(int), 600, len(grid) - 1)
with np.errstate(divide='ignore', invalid='ignore'):
    rv1 = np.sqrt((c2[gi + 1] - c2[gi + 1 - 600]) / np.maximum(cn[gi + 1] - cn[gi + 1 - 600], 1)); rv1[cn[gi + 1] - cn[gi + 1 - 600] < 300] = np.nan
    kap = np.clip(P * rv1 * np.sqrt(30.0) / Sd, 0, 3)
    X = {}
    def ratio(sigf, volf, W):
        v = volf(t, W); return np.where(v > 0, sigf(t, W) / np.maximum(v, 1e-12), 0.0)
    for W in (1, 5, 30, 120): X[f'bofi{W}'] = ratio(bs, bv, W) * kap
    v600 = bv(t, 600) / 600.0
    for W in (1, 5, 30): X[f'bvs{W}'] = np.clip(np.log(np.maximum(bv(t, W) / W, 1e-9) / np.maximum(v600, 1e-9)), -3, 3)
    for W in (1, 5, 30, 120): X[f'br{W}'] = np.clip(P * (bpx(t) - bpx(t - W * NS)) / Sd, -3, 3)
    X['sv5'] = np.clip(X['bvs5'], 0, 3) * np.sign(X['br5']) * kap
    for W in (5, 30): X[f'hofi{W}'] = ratio(hs, hv, W) * kap
    X['hlead5'] = np.clip(P * ((hpx(t) - hpx(t - 5 * NS)) - (bpx(t) - bpx(t - 5 * NS))) / Sd, -3, 3)
    X['cbr5'] = np.clip(P * (cpx(t) - cpx(t - 5 * NS)) / Sd, -3, 3)
    basis = bpx(grid) - cpx(grid); bok = np.isfinite(basis); cb_ = np.concatenate([[0.0], np.cumsum(np.nan_to_num(basis))]); cbn = np.concatenate([[0.0], np.cumsum(bok.astype(float))])
    mean300 = (cb_[gi] - cb_[gi - 300]) / np.maximum(cbn[gi] - cbn[gi - 300], 1)
    X['bdev'] = np.clip(P * ((bpx(t) - cpx(t)) - mean300) / Sd, -3, 3); X['bdev'][cbn[gi] - cbn[gi - 300] < 150] = np.nan
ok = np.isfinite(kap) & np.isfinite(P) & np.isfinite(X['br120']) & np.isfinite(X['bdev']) & np.isfinite(X['cbr5'])
for k in X: X[k] = np.nan_to_num(X[k])
X['kap'] = np.nan_to_num(kap); X['spread'] = np.nan_to_num(f['ba'] - f['bb']); X['tte'] = f['tte']; X['dur5'] = (f['dur'] == 300).astype(float); X['day'] = (t // NS // 86400).astype(float)
np.savez(S + 'model/flow-design2.npz', ok=ok, **X)
print('rows', n, 'with all feeds', int(ok.sum()), 'days', sorted(set(X['day'][ok].astype(int) - 20420)))
for k in X:
    if k not in ('day',): print(f'  {k:8s} mean {X[k][ok].mean():+.3f} sd {X[k][ok].std():.3f} p1 {np.percentile(X[k][ok], 1):+.2f} p99 {np.percentile(X[k][ok], 99):+.2f}')
