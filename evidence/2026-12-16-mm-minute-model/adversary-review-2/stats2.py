"""Objection 4: dependence and concentration of R1 on ARCHIVE-B."""
import sys, numpy as np
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/adv2')
from common import *
D = dict(np.load('/tmp/claude-0/s/731705863877/scratchpad/adv2/mypanel.npz'))
by, sn = r1(D); v, ix, side = pnl_at(D, by, sn); slot = D['slot'][ix]; coin = D['coin'][ix]
print(f'R1 n {len(v):,} mean {v.mean():+.3f}')
for lab, g in (('slot (15 min)', slot), ('hour', slot // 3600), ('6 hours', slot // 21600), ('UTC day', slot // 86400), ('week', (slot - 345600) // 604800), ('coin x day', coin * 10**6 + slot // 86400)):
    m, t, n = clus(v, g); print(f'  clustered by {lab:<14} t {t:+.2f} ({n:,} clusters)')
# slot-level sums on the full grid of 15-min slots; autocorrelation
s0 = (slot.min() // 900); idx = slot // 900 - s0; S = np.bincount(idx, v); C = np.bincount(idx).astype(float)
res = S - C * v.mean()
def ac(x, l): return np.corrcoef(x[:-l], x[l:])[0, 1]
print('  autocorrelation of slot-level demeaned sums, lags 1,2,3,4 (=1 h),8,96 (=1 day):', [round(ac(res, l), 4) for l in (1, 2, 3, 4, 8, 96)], ' ~1/sqrt(n) =', round(1 / np.sqrt(len(res)), 4))
H = np.bincount(np.arange(len(res)) // 4, res); print('  hour-level sums autocorrelation lags 1,2,24:', [round(ac(H, l), 4) for l in (1, 2, 24)])
# day block bootstrap of the mean (resample days)
day = slot // 86400; u, inv = np.unique(day, return_inverse=True); ds = np.bincount(inv, v); dc = np.bincount(inv).astype(float)
rng = np.random.default_rng(1); B = 20000; mm = np.empty(B)
for b in range(B): k = rng.integers(0, len(u), len(u)); mm[b] = ds[k].sum() / dc[k].sum()
print(f'  day block bootstrap ({len(u)} days, {B} resamples): 95% [{np.percentile(mm, 2.5):+.2f}, {np.percentile(mm, 97.5):+.2f}], share <= 0 {np.mean(mm <= 0):.5f}, share <= 0.5 {np.mean(mm <= 0.5):.4f}')
# concentration
o = np.argsort(-ds); tot = ds.sum()
print(f'  total {tot/100:,.0f} $ at 1 lot; best 5 days carry {ds[o[:5]].sum()/tot*100:.1f}%, best 10 {ds[o[:10]].sum()/tot*100:.1f}%; positive days {np.mean(ds > 0)*100:.0f}%')
for kdrop in (5, 10):
    keep = ~np.isin(day, u[o[:kdrop]]); m, t, n = clus(v[keep], slot[keep]); print(f'  leave out best {kdrop} days: n {keep.sum():,} mean {m:+.3f} c t {t:+.2f}')
print('  best 5 days:', [str(np.datetime64(int(d) * 86400, 's'))[:10] for d in u[o[:5]]], [round(ds[i] / dc[i], 2) for i in o[:5]])
# leave-one-month-out and by coin is in the frozen output. Common shock across coins: within a slot, are losses of different coins concurrent?
loss = v < -50
sl, inv2 = np.unique(slot, return_inverse=True)
lc = np.zeros((len(sl), 6)); tc = np.zeros((len(sl), 6))
np.add.at(lc, (inv2, coin), loss); np.add.at(tc, (inv2, coin), 1)
has = tc > 0; L = (lc > 0)
both = 0; exp = 0; npair = 0
for a in range(6):
    for b in range(a + 1, 6):
        k = has[:, a] & has[:, b]; npair += k.sum(); both += (L[k, a] & L[k, b]).sum(); exp += (L[k, a].mean() * L[k, b].mean()) * k.sum()
print(f'  coin pairs traded in the same slot: {npair:,}; both lost (>50c) {both} vs {exp:.1f} expected if independent')
# correlation of coin-level slot sums across coins
cs = np.zeros((len(sl), 6)); np.add.at(cs, (inv2, coin), v - v.mean())
cc = np.corrcoef(cs.T); print('  mean pairwise corr of coin-slot demeaned sums:', round(float((cc.sum() - 6) / 30), 4))
# naive (iid trade) t vs slot t: the design effect
print(f'  iid t {v.mean() / (v.std() / np.sqrt(len(v))):+.2f}')
