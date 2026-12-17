"""Objection 6 (engine): exposure per slot and tail losses of R1 at 1 contract per signal and at a first-signal-per-(coin,window) unit."""
import sys, numpy as np
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/adv2')
from common import *
D = dict(np.load('/tmp/claude-0/s/731705863877/scratchpad/adv2/mypanel.npz'))
by, sn = r1(D); v, ix, side = pnl_at(D, by, sn); slot = D['slot'][ix]; coin = D['coin'][ix]; q = np.where(side > 0, D['ask'][ix], 1 - D['bid'][ix])
u, inv = np.unique(slot, return_inverse=True); n = np.bincount(inv); ss = np.bincount(inv, v); cost = np.bincount(inv, q)
print(f'trades per slot: median {np.median(n):.0f}, p95 {np.percentile(n, 95):.0f}, max {n.max()}; capital at risk per slot ($ per contract-unit): p95 {np.percentile(cost, 95):.2f}, max {cost.max():.2f}')
print(f'worst slot result (c, 1 lot per signal) {ss.min():.0f}; worst 1% slot {np.percentile(ss, 1):.0f}; coins per slot p95 {np.percentile(np.array([len(np.unique(coin[inv == i])) for i in range(0, len(u), 7)]), 95):.0f}')
day = slot // 86400; du, dinv = np.unique(day, return_inverse=True); dsum = np.bincount(dinv, v)
print(f'worst day (c, 1 lot) {dsum.min():.0f}; mean day {dsum.mean():.0f}; sd {dsum.std():.0f}')
# growth-profile mapping: stop distance = price (binary held to settlement), risk per trade 3% of $10k
for risk in (0.015, 0.03):
    print(f'  risk {risk*100:.1f}% of $10k with stop = full premium: max contracts per trade at q=0.94: {int(risk * 10000 / 0.94)}; win per contract at q=0.94 is {(1 - 0.94) / 0.94:.3f} R, so a 2R target is unreachable (max payoff {0.06/0.94:.3f} R)')
