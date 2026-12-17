"""Objection 2: independent recomputation of R1 on ARCHIVE-B from raw files."""
import sys, time, numpy as np
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/adv2')
from common import *
t=time.time(); D = panel(); print('rows', len(D['Y']), 'build s', round(time.time()-t))
np.savez_compressed('/tmp/claude-0/s/731705863877/scratchpad/adv2/mypanel.npz', **D)
by, sn = r1(D); v, ix, side = pnl_at(D, by, sn)
m, tt, ns = clus(v, D['slot'][ix]); print(f'R1 trades {len(v):,} slots {ns:,} mean {m:+.3f} c t {tt:+.2f}')
for mo in (5,6,7,8):
    k = D['month'][ix]==mo; mm, t2, _ = clus(v[k], D['slot'][ix][k]); print(mo, k.sum(), round(mm,3), round(t2,2))
sub = np.abs(np.r_[D['ask'][ix[side>0]], 1-D['bid'][ix[side<0]]]*100 % 1) > 1e-6; print('subpenny share', sub.mean())
