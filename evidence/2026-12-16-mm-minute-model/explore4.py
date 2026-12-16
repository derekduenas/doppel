"""DISCOVERY exploration 4: the spot-only law (fitted before the Kalshi series existed) against Kalshi's quotes.
SIMULATION on candle-close quotes. Free looking; nothing here is a finding."""
import sys, numpy as np
from scipy.special import ndtri
from scipy.stats import norm
from lib import *
D = load('DISCOVERY'); sig, z, pc = law_apply(D); ok = np.isfinite(pc); D = {k: v[ok] for k, v in D.items()}; sig, z, pc = sig[ok], z[ok], pc[ok]
mid, Y, slot, tau = D['mid'], D['Y'], D['slot'], D['tau']; st = sig * np.sqrt(np.maximum(tau - 40, 20))
print(f"DISCOVERY, coins {[COINS[int(c)] for c in np.unique(D['coin'])]}, {len(np.unique(slot)):,} slots, {len(Y):,} rows.")
print('\n1. Brier, law against market mid'); 
for lab, k in [('all', mid > -1)] + [(COINS[int(c)], D['coin'] == c) for c in np.unique(D['coin'])]:
    m, t, n = clus((pc[k] - Y[k]) ** 2 - (mid[k] - Y[k]) ** 2, slot[k]); print(f"  {lab:<5} market {((mid[k] - Y[k]) ** 2).mean():.4f}  law {((pc[k] - Y[k]) ** 2).mean():.4f}  law minus market {m:+.5f} (t {t:+.1f})")
print('\n2. Outcome minus market (c), by law minus market')
g = pc - mid
for lo, hi in ((-1, -0.06), (-0.06, -0.03), (-0.03, -0.015), (-0.015, 0.015), (0.015, 0.03), (0.03, 0.06), (0.06, 1)):
    k = (g >= lo) & (g < hi) & (mid > 0.02) & (mid < 0.98); m, t, n = clus((Y[k] - mid[k]) * 100, slot[k]); print(f"  {lo:+.3f} to {hi:+.3f}: {m:+.2f} (t {t:+.1f})  rows {k.sum():,}")
print('\n3. Residual of the MARKET (outcome minus mid, c) on each term; t by slot')
zm = ndtri(np.clip(mid, 0.01, 0.99)); dens = norm.pdf(zm); e = (Y - mid) * 100; inr = (mid > 0.03) & (mid < 0.97)
F = {'law minus market': pc - mid, 'spot move 60 s': dens * D['m60'] / st, 'spot move 5 min': dens * D['m300'] / st, 'spot move 15 min': dens * D['m900'] / st, 'spot move 1 h': dens * D['m3600'] / st,
     'buy share 5 min': dens * D['i300'], 'buy share 15 min': dens * D['i900'], 'BTC move 5 min': dens * D['b300'] / st, 'Kalshi mid change 3 min': D['dmid3']}
def uni(x, k):
    x = np.where(np.isfinite(x), x, 0.0)[k]; y = e[k]; x = x - x.mean(); b = (x * y).sum() / (x * x).sum(); u, inv = np.unique(slot[k], return_inverse=True); s = np.bincount(inv, x * (y - b * x)); return b, b / (np.sqrt((s ** 2).sum()) / (x * x).sum()), b * x.std()
print(f"  {'term':<26}{'coef':>9}{'t':>7}{'c per sd':>10}   per coin t")
for n_, x in F.items():
    b, t, c1 = uni(x, inr); pcs = ' '.join(f"{COINS[int(c)]} {uni(x, inr & (D['coin'] == c))[1]:+.1f}" for c in np.unique(D['coin'])); print(f"  {n_:<26}{b:>9.3f}{t:>+7.1f}{c1:>+10.2f}   {pcs}")
print('\n4. TAKER on law: buy yes when law - ask exceeds fee + margin (sell when bid - law does)'); print(HDR)
for th in (0, 1, 2, 3, 5):
    eb = (pc - D['ask']) * 100 - fee(D['ask']); es = (D['bid'] - pc) * 100 - fee(D['bid']); buy = (eb > th); sell = (es > th) & ~buy; pnl, r, gslot, ix = taker(D, buy, sell); print(report(f'margin {th} c', pnl, r, gslot, st[ix]))
print('\n5. TAKER, reversal rule: after a 15-minute spot move, bet against it when the market is near the money'); print(HDR)
x = D['m900'] / (sig * np.sqrt(900))
for th in (1.0, 1.5, 2.0):
    for a, b in ((0.25, 0.75), (0.1, 0.9)):
        nm = (mid > a) & (mid < b); buy = nm & (x < -th); sell = nm & (x > th); pnl, r, gslot, ix = taker(D, buy, sell); print(report(f'|15-min move| > {th} sd, mid {a}-{b}', pnl, r, gslot, st[ix]))
