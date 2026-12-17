"""Objection 5: how often was the R1 entry price really obtainable? Uses only the candle fields. Buy side = the side R1 takes
(yes at ask q, or no at 1-bid). Everything is expressed on OUR side's price scale."""
import sys, numpy as np
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/adv2')
from common import *
D = dict(np.load('/tmp/claude-0/s/731705863877/scratchpad/adv2/mypanel.npz'))
by, sn = r1(D); v, ix, side = pnl_at(D, by, sn); g = D['slot'][ix]; Y = D['Y'][ix]
yb = side > 0
def ours(f_yes_for_buy, f_yes_for_no, tr):   # price of our side from a yes-price field; tr: transform for the no side
    return np.where(yb, D[f_yes_for_buy][ix], 1 - D[f_yes_for_no][ix])
q = ours('ask', 'bid', 0)                          # price paid
q_lo_n = ours('ask_lo_n', 'bid_hi_n', 0)           # best price on our side seen during next minute
q_hi_n = ours('ask_hi_n', 'bid_lo_n', 0)           # worst
q_n = ours('ask_n', 'bid_n', 0)                    # next close
q_p = ours('ask_p', 'bid_p', 0)                    # previous close
q_lo_0 = ours('ask_lo_0', 'bid_hi_0', 0)           # best during the decision minute
tr_best_n = ours('px_lo_n', 'px_hi_n', 0)          # best trade price on our scale in next minute (yes px_lo for yes buys, 1 - px_hi for no buys)
tr_best_0 = ours('px_lo_0', 'px_hi_0', 0)
tr_mean_n = ours('px_mean_n', 'px_mean_n', 0); tr_mean_0 = ours('px_mean_0', 'px_mean_0', 0)
vol0 = D['vol_0'][ix]; voln = D['vol_n'][ix]; spread = (D['ask'] - D['bid'])[ix]
win = np.where(yb, Y, 1 - Y)
def rep(lab, k, price=None):
    pr = q if price is None else price; k = k & np.isfinite(pr) & (pr < 0.9999)
    vv = (win[k] - pr[k]) * 100 - FEE(pr[k]); m, t, n = clus(vv, g[k])
    print(f'  {lab:<74} n {k.sum():>7,} ({k.mean()*100:5.1f}%)  mean {m:+6.2f} c  t {t:+5.1f}')
e = 1e-9
print(f'R1 trades {len(v):,}; sub-penny {np.mean(np.abs(q*100 - np.round(q*100)) > 1e-6)*100:.1f}%; spread<=1c {np.mean(spread <= 0.0100001)*100:.1f}%; zero volume in decision minute {np.mean(np.nan_to_num(vol0) == 0)*100:.1f}%, next minute {np.mean(np.nan_to_num(voln) == 0)*100:.1f}%')
print('Consistency: share of ALL panel rows with next-minute ask_lo <= this close ask (carry-over check):', round(float(np.nanmean(D['ask_lo_n'] <= D['ask'] + e)), 4), '; with prev close ask >= this-minute ask_lo:', round(float(np.nanmean(D['ask_lo_0'] <= D['ask_p'] + e)), 4))
print('Obtainability shares among R1 trades:')
for lab, k in (('next-minute best quote on our side <= q (quote persisted or improved at some time)', q_lo_n <= q + e),
               ('next-minute close quote <= q', q_n <= q + e), ('previous-minute close quote == q (quote persisted >= 1 min)', np.abs(q_p - q) < e),
               ('previous-minute close quote <= q', q_p <= q + e), ('a trade printed at or better than q on our scale, next minute', tr_best_n <= q + e),
               ('a trade printed at or better than q, decision minute', tr_best_0 <= q + e), ('decision-minute best quote < q (ours was not the best of the minute)', q_lo_0 < q - e)):
    print(f'  {lab:<84} {np.mean(k)*100:5.1f}%')
print('Results (cents per contract after 7p(1-p) fee):')
rep('all, at closing quote q (as frozen)', np.ones(len(q), bool))
rep('only trades whose quote persisted from previous close (q_prev == q), at q', np.abs(q_p - q) < e)
rep('only trades whose quote did NOT persist (q_prev != q), at q', np.abs(q_p - q) >= e)
rep('only q_prev <= q (no fresh improvement), at q', q_p <= q + e)
rep('only q_prev > q (ask just dropped / bid just rose into us), at q', q_p > q + e)
rep('fill only if next-minute best quote <= q (resting-limit model), at q', q_lo_n <= q + e)
rep('  complement: no fill (next-minute best > q)', q_lo_n > q + e)
rep('fill only if a trade printed at/better than q in next minute, at q', tr_best_n <= q + e)
rep('only whole-cent q', np.abs(q*100 - np.round(q*100)) < 1e-6)
rep('only sub-penny q', np.abs(q*100 - np.round(q*100)) >= 1e-6)
rep('entry at next-minute mean trade price (px_mean on our scale)', np.isfinite(tr_mean_n), tr_mean_n)
rep('entry at decision-minute mean trade price', np.isfinite(tr_mean_0), tr_mean_0)
rep('entry at next-minute WORST quote', np.ones(len(q), bool), q_hi_n)
rep('entry at max(q, next-minute mean trade)', np.isfinite(tr_mean_n), np.maximum(q, tr_mean_n))
rep('entry at q + 1 tick-ish (q + 0.5 c)', np.ones(len(q), bool), q + 0.005)
rep('entry at q + 1 c', np.ones(len(q), bool), q + 0.01)
for a, b in ((0, 1), (1, 100), (100, 1000), (1000, 10000), (10000, 1e12)):
    rep(f'decision-minute volume {a:,.0f}-{b:,.0f}', (np.nan_to_num(vol0) >= a) & (np.nan_to_num(vol0) < b))
print('Break-even extra cost per contract (c):', round(float(v.mean()), 2))
