"""Null simulation: ladder exactly right (x ~ N(m, s) at each snapshot), full $100 strike grid rebuilt from the fit,
then the SAME download window (strikes within 0.7% of the simulated settlement). What does the v2 fit show? Design set only."""
import sys, numpy as np
p = '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/evidence/2026-12-16-mm-kalshi-ladder/analyze2.py'
src = open(p).read().split("NAMES = ")[0]; sys.argv = ['x']; exec(src)
snaps = []
for (ev, c, x), q in quotes.items():
    for tau in TAUS:
        t = c - tau * 60; f = ladder(q.get(t, [])); i = bars(t)
        if not f or i is None or i < 300: continue
        m, s, r, res = f; P = bp[i]; T = tau - 0.67; v = [rv(i, h) for h in (15, 240)]
        if any(u is None or u <= 0 for u in v): continue
        bd = [M[t - 60 * k] - bp[bars(t - 60 * k)] for k in range(5, 61) if (t - 60 * k) in M and bars(t - 60 * k) is not None]
        bdev = float(np.clip(((m - P) - float(np.mean(bd))) / s if len(bd) >= 20 else 0.0, -3, 3))
        snaps.append((c, m, s, [math.log(s / (P * u * math.sqrt(T))) for u in v], bdev))
rng = np.random.default_rng(7)
def fit(X, y, off, cl):
    b = np.zeros(X.shape[1])
    for _ in range(60):
        pr = 1 / (1 + np.exp(-(off + X @ b))); st = np.linalg.solve(X.T @ (X * (pr * (1 - pr))[:, None]) + 1e-6 * np.eye(len(b)), X.T @ (y - pr)); b += st
        if np.abs(st).max() < 1e-9: break
    return b
for label, trunc in (('window on outcome (as downloaded)', True), ('no window', False)):
    B = []
    for rep in range(200):
        rows = []
        for c, m, s, lv, bdev in snaps:
            x = m + s * rng.standard_normal()
            ks = np.arange(math.ceil((m - 1.645 * s) / 100) * 100, m + 1.645 * s, 100.0)
            if trunc: ks = ks[(ks > x * 0.993) & (ks <= x * 1.007)]
            if trunc and len(ks) < 3: continue
            for K in ks:
                z = (m - K) / s; rows.append((c, z, z * lv[0], z * lv[1], bdev, 1.0 if x > K else 0.0))
        A = np.array(rows); B.append(fit(A[:, 2:5], A[:, 5], np.log(norm.cdf(A[:, 1]) / norm.cdf(-A[:, 1])), A[:, 0]))
    B = np.array(B)
    print(f'{label}: rows/rep ~{len(A)}; mean coef vr15 {B[:, 0].mean():+.3f} (sd {B[:, 0].std():.3f}), vr240 {B[:, 1].mean():+.3f} (sd {B[:, 1].std():.3f}), bdev {B[:, 2].mean():+.3f} (sd {B[:, 2].std():.3f})')
print('real design fit: vr15 -0.454, vr240 -0.735, bdev +1.644')
