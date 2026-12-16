"""Features for the price-offset taker model (design data only: DESIGN2, DEV+SPENT).

Everything is in probit units (z = Phi^-1(P(Up))) and known at the recorder at decision time.
  zM     market: Phi^-1(book mid)
  zF     our fair value: Phi^-1(model P(Up)) from the received index, strike and realised vol
  rho    zM / zF = (our vol) / (the market's implied vol) when both see the same distance
  gap    zF - zM                          model vs market (vol and nowcast disagreement)
  cross  zF * (rho_other - rho_own)       the concurrent window of the other length implies a
                                          different vol; what my price would be at its vol
  mom60, mom300   index move over 60 / 300 s in units of the model's remaining std
  flow60, flow10  signed taker contracts / 5,000 (clipped)
  dm30   PM mid change over 30 s in probit units
  imb    top-of-book imbalance
Rows: one per window-second (the taker-search table), kept every 5th second.
"""
import sys, pickle
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
from scipy.stats import norm
from mmx.data import window_bounds
S = '/tmp/claude-0/s/731705863877/scratchpad/'
PER = {'design2': ['tracks-design2-received.pkl'], 'devspent': ['tracks-dev-received.pkl', 'tracks-spent-received.pkl']}
NS = 10**9
for per, trs in PER.items():
    f, m = pickle.load(open(S + f'takerfeat-{per}.pkl', 'rb'))
    tr = {}
    for t in trs: tr.update(pickle.load(open(S + t, 'rb')))
    n = len(f['t']); zF = np.full(n, np.nan); Sd = np.full(n, np.nan); d = np.full(n, np.nan); d60 = np.full(n, np.nan); d300 = np.full(n, np.nan)
    start = np.zeros(len(m['slug']), dtype=np.int64)
    for wi, slug in enumerate(m['slug']):
        ft = tr[slug]; r0, k = int(m['row0'][wi]), int(m['n'][wi]); t = f['t'][r0:r0 + k]; start[wi] = window_bounds(slug)[0]
        def at(tt, ft=ft):
            g = np.searchsorted(ft.grid_ns, tt, side='right') - 1
            p = np.clip(ft.p_up_c[np.clip(g, 0, None)], 0.2, 99.8) / 100.0; z = norm.ppf(p)
            with np.errstate(divide='ignore', invalid='ignore'):
                sd = 100.0 * norm.pdf(z) / ft.dpdd_c[np.clip(g, 0, None)]      # remaining std of the index, $
            bad = (g < 0) | ~np.isfinite(sd) | (sd <= 0)
            return np.where(bad, np.nan, z), np.where(bad, np.nan, sd)
        z, sd = at(t); zF[r0:r0 + k] = z; Sd[r0:r0 + k] = sd; d[r0:r0 + k] = z * sd
        for lag, arr in ((60, d60), (300, d300)):
            z2, sd2 = at(t - lag * NS); arr[r0:r0 + k] = np.where(t - lag * NS >= (start[wi] + 1) * NS, z2 * sd2, np.nan)
    zM = norm.ppf(np.clip(f['mid'], 1.0, 99.0) / 100.0)
    with np.errstate(divide='ignore', invalid='ignore'):
        rho = np.where((np.abs(zF) >= 0.5) & (np.abs(zM) >= 0.25) & (zF * zM > 0), np.clip(zM / zF, 0.3, 3.0), np.nan)
    # the concurrent window of the other length
    idx = {(int(m['dur'][wi]), int(start[wi])): wi for wi in range(len(m['slug']))}
    ts = f['t'] // NS; wi = f['wi']; dur = f['dur']; other = np.full(n, -1, dtype=np.int64)
    for i in range(n):
        od = 900 if dur[i] == 300 else 300; os_ = int(ts[i]) // od * od; w2 = idx.get((od, os_))
        if w2 is None: continue
        j = int(m['row0'][w2]) + int(ts[i]) - os_ - 5
        if int(m['row0'][w2]) <= j < int(m['row0'][w2]) + int(m['n'][w2]) and f['t'][j] == f['t'][i] and f['valid'][j]: other[i] = j
    rho_o = np.where(other >= 0, rho[np.clip(other, 0, None)], np.nan)
    with np.errstate(invalid='ignore'):
        X = dict(
            gap=zF - zM,
            cross=np.where(np.isfinite(rho_o) & np.isfinite(rho), zF * (rho_o - rho), 0.0),
            mom60=np.nan_to_num(np.clip((d - d60) / Sd, -3, 3)), mom300=np.nan_to_num(np.clip((d - d300) / Sd, -3, 3)),
            flow60=np.clip(f['flow60'] / 5000.0, -3, 3), flow10=np.clip(f['flow10'] / 5000.0, -3, 3),
            dm30=np.nan_to_num(np.clip(f['dmid30'] / (100.0 * norm.pdf(zM)), -2, 2)), imb=np.nan_to_num(f['imb']),
            ls=zM, ls5=zM * (dur == 300), lslate=zM * (f['tte'] < 60), lead5=np.nan_to_num(np.clip(f['lead5'] / (100.0 * norm.pdf(zM)), -2, 2)))
    keep = f['valid'] & np.isfinite(zF) & (f['mid'] >= 3) & (f['mid'] <= 97) & (f['tte'] >= 10) & (ts % 5 == 0) & np.isfinite(X['gap'])
    np.savez(S + f'model/feat-{per}.npz', keep=keep, zM=zM, zF=zF, rho=rho, rho_o=rho_o, blk=m['blk'][wi], **X)
    print(per, 'rows', n, 'kept', int(keep.sum()), 'cross defined', int((np.isfinite(rho_o) & np.isfinite(rho) & keep).sum()), 'blocks', len(m['all_blocks']))
