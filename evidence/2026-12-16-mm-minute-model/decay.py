"""Post hoc description on opened sets (ARCHIVE-B, DISCOVERY, FORWARD, SPARE): how the favourite trade, the law's selection and
the market's accuracy changed over time. Decides nothing."""
import numpy as np, datetime as dt
from lib import *
from rules import signals, lg
from test import R1
SETS_ = ['A2026-05', 'A2026-06', 'A2026-07', 'A2026-08', 'DISCOVERY', 'FORWARD', 'SPARE']
rows = []
for nm in SETS_:
    D = load(nm); sig, z, pc = law_apply(D, law_file(nm)); ok = np.isfinite(pc); D = {k: v[ok] for k, v in D.items()}; pc = pc[ok]
    t = (D['tau'] >= 180) & (D['tau'] <= 840); qy = D['ask']; qn = 1 - D['bid']
    fy = t & (qy >= 0.90) & (qy <= 0.98); fn = t & (qn >= 0.90) & (qn <= 0.98) & ~fy
    q = np.where(fy, qy, qn); pl = np.where(fy, pc, 1 - pc); win = np.where(fy, D['Y'], 1 - D['Y']); k = fy | fn
    pnl = (win - q) * 100 - fee(q); half = np.array([dt.datetime.utcfromtimestamp(s).strftime('%m-') + ('a' if dt.datetime.utcfromtimestamp(s).day <= 15 else 'b') for s in D['slot'][k]])
    rows.append(dict(set=np.full(k.sum(), nm), per=half, pnl=pnl[k], gap=(pl - q)[k], slot=D['slot'][k], spread=D['spread'][k], kvol=np.nan_to_num(D['kvol'][k]), q=q[k], day=D['day'][k]))
    b = t & (D['mid'] > 0.02) & (D['mid'] < 0.98); bm = (D['mid'] - D['Y']) ** 2; bl = (pc - D['Y']) ** 2; c = R1 and [-0.0218, 0.7226, 0.3344]; pb = 1 / (1 + np.exp(-(c[0] + c[1] * lg(D['mid']) + c[2] * lg(pc)))); bb = (pb - D['Y']) ** 2
    m, tt, n = clus((bm - bb)[b], D['slot'][b]); m2, t2, _ = clus((bm - bl)[b], D['slot'][b])
    print(f"{nm:<10} Brier mid {bm[b].mean():.4f}  law {bl[b].mean():.4f}  blend {bb[b].mean():.4f};  mid minus blend {m * 1e4:+.1f}e-4 (t {tt:+.1f});  mid minus law {m2 * 1e4:+.1f}e-4 (t {t2:+.1f})")
T = {k: np.concatenate([r[k] for r in rows]) for k in rows[0]}
print('\nfavourite side at 90-98 c, time left 180-840 s, one contract at the closing quote, after fee (c). se is slot-clustered')
print(f"{'period':<8}{'days':>5}{'law agrees (R1)':>26}{'law disagrees':>24}{'all':>22}{'agree minus all':>17}{'gap>=3c':>20}{'R1/day':>8}{'med spread':>11}{'med vol':>9}")
def ms(k):
    m, t, n = clus(T['pnl'][k], T['slot'][k]); return (m, m / t if t else np.nan, int(k.sum()))
for p in sorted(set(T['per']), key=lambda x: (x < '05', x)):
    k = T['per'] == p; a = k & (T['gap'] >= 0); d = k & (T['gap'] < 0); g3 = k & (T['gap'] >= 0.03); A, Dd, Al, G = ms(a), ms(d), ms(k), ms(g3); nd = len(np.unique(T['day'][k]))
    print(f"{p:<8}{nd:>5}{A[0]:>+9.2f} ±{A[1]:.2f} (n {A[2]:>6,}){Dd[0]:>+9.2f} ±{Dd[1]:.2f} (n {Dd[2]:>6,}){Al[0]:>+9.2f} ±{Al[1]:.2f}{A[0] - Al[0]:>+12.2f}{G[0]:>+11.2f} ±{G[1]:.2f}{A[2] / nd:>8.0f}{np.median(T['spread'][a]) * 100:>10.1f}{np.median(T['kvol'][a]):>10,.0f}")
