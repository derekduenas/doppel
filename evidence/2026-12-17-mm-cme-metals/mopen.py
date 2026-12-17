"""Amendment 2, H-OPEN: one look. RULE_FROZEN=yes python mopen.py fetch | test"""
import mcfg, sys, os, numpy as np, mtape
from fetchmin import OUT, guard
from mlib import fee
SETS = ('TEST-A', 'TEST-B')
def load():
    Ks = [np.load(f'{OUT}/k-GOLD-{s}.npz') for s in SETS]; return np.concatenate([k['ticker'] for k in Ks]), np.concatenate([k['close'] for k in Ks]), np.concatenate([k['yes'] for k in Ks]).astype(float)
def fetch():
    [guard(s) for s in SETS]; tick, close, yes = load(); o = np.argsort(close, kind='stable'); np.savez(f'{OUT}/k-GOLD-TESTALL.npz', ticker=tick[o], close=close[o], yes=yes[o])
    import shutil; real = f'{OUT}/k-GOLD-DISCOVERY.npz'; bak = real + '.keep'; shutil.copy(real, bak)
    try: shutil.copy(f'{OUT}/k-GOLD-TESTALL.npz', real); mtape.fetch(); os.replace(f'{OUT}/tape-GOLD-DISCOVERY.npz', f'{OUT}/tape-GOLD-TESTALL.npz')
    finally: shutil.copy(bak, real)
def bootw(s, c, n=200000, seed=1):
    """studentized cluster bootstrap of the ratio sum(s)/sum(c); one-sided p for a negative ratio."""
    rng = np.random.default_rng(seed); k = len(s); m0 = s.sum() / c.sum(); se0 = np.sqrt(((s - m0 * c) ** 2).sum()) / c.sum(); t0 = m0 / se0; ts = np.empty(n); step = max(1, min(500, int(4e6 // k)))
    for i in range(0, n, step):
        idx = rng.integers(0, k, (min(step, n - i), k)); S = s[idx]; C = c[idx]; cs = C.sum(1); mm = S.sum(1) / cs; se = np.sqrt(((S - mm[:, None] * C) ** 2).sum(1)) / cs; ts[i:i + step] = (mm - m0) / np.where(se > 0, se, np.inf)
    return m0, t0, float((ts <= t0).mean())
def test():
    K = np.load(f'{OUT}/k-GOLD-TESTALL.npz'); T = np.load(f'{OUT}/tape-GOLD-TESTALL.npz'); w = T['w']; y = K['yes'][w]; n = T['n']; N = len(K['yes'])
    pt = np.where(T['side'] > 0, T['price'], 1 - T['price']); g = (np.where(T['side'] > 0, y, 1 - y) - pt) * n; tau = K['close'][w] - T['t']; f_ = fee(pt) / 100 * n; days = 31.0 / 3
    def line(lab, k, nb=20000):
        s = np.bincount(w[k], g[k], minlength=N); c = np.bincount(w[k], n[k], minlength=N); u = c > 0; m, t, p = bootw(s[u], c[u], nb)
        print(f"{lab:<30} trades {k.sum():>9,} windows {u.sum():>4} contracts/day {n[k].sum() / days:>12,.0f}  taker gross {m * 100:+.3f}c/contract, t {t:+.2f}, bootstrap-t one-sided p {p:.5f}; makers ${-g[k].sum() / days:>+10,.0f}/day; fees ${f_[k].sum() / days:>9,.0f}/day")
    print(f"TEST tape, every third window: {len(n):,} trades in {len(np.unique(w)):,} windows (per-day figures scaled to all windows, 31 trading days)")
    line('H-OPEN: first minute', tau > 840, 200000); line('whole tape', n > 0); line('after the first minute', tau <= 840)
    h = 1795478400; line('first minute, Nov 3-24', (tau > 840) & (K['close'][w] < h)); line('first minute, Nov 24-Dec 17', (tau > 840) & (K['close'][w] >= h))
if __name__ == '__main__': {'fetch': fetch, 'test': test}[sys.argv[1]]()
