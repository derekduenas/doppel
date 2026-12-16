"""DISCOVERY exploration 2: which variables predict the outcome beyond the Kalshi price?
Residual = settled yes minus mid. Each variable is scaled as a probability shift where possible
(density at the market's z times a standardised move), so its coefficient reads as 'share of the
move that persists'. t clustered by slot. Free looking; nothing here is a finding."""
import sys, numpy as np
from scipy.special import ndtr, ndtri
from scipy.stats import norm
from lib import *
D = load('DISCOVERY'); O = np.load(f'{OUT}/oof-DISCOVERY.npz'); sig, fair = O['sig'], O['fair']
mid = np.clip(D['mid'], 0.01, 0.99); zm = ndtri(mid); dens = norm.pdf(zm); st = sig * np.sqrt(np.maximum(D['tau'] - 40, 20)); Y = D['Y']; e = (Y - D['mid']) * 100; slot = D['slot']
F = {
 'model minus market': (fair - D['mid']),
 'spot move 60 s': dens * D['m60'] / st, 'spot move 5 min': dens * D['m300'] / st, 'spot move 15 min': dens * D['m900'] / st, 'spot move 1 h': dens * D['m3600'] / st,
 'buy share 60 s': dens * D['i60'], 'buy share 5 min': dens * D['i300'], 'buy share 15 min': dens * D['i900'],
 'BTC move 60 s': dens * D['b60'] / (D['brv300'] * np.sqrt(np.maximum(D['tau'] - 40, 20))), 'BTC move 5 min': dens * D['b300'] / (D['brv300'] * np.sqrt(np.maximum(D['tau'] - 40, 20))),
 'BTC buy share 60 s': dens * D['bi60'], 'BTC buy share 5 min': dens * D['bi300'],
 'Kalshi mid change 1 min': D['dmid1'], 'Kalshi mid change 3 min': D['dmid3'],
 'Kalshi trades above mid': (D['pxm'] - D['mid']), 'Kalshi last trade minus mid': (D['px'] - D['mid']),
 'vega x vol just rose (60s/15m)': -zm * dens * np.log((D['rv60'] + 1e-7) / (D['rv900'] + 1e-7)), 'vega x vol high vs 4 h': -zm * dens * np.log((D['rv900'] + 1e-7) / (D['rv14400'] + 1e-7)),
 'vega x spot volume surge': -zm * dens * np.log((D['sv60'] + 1e-9) / (D['sv14400'] / 240 + 1e-9)).clip(-5, 5),
 'vega x Kalshi volume': -zm * dens * np.log1p(np.nan_to_num(D['kvol'])), 'vega x spread': -zm * dens * D['spread'] * 100,
 'price level (mid - 0.5)': D['mid'] - 0.5, 'favourite side x late': np.sign(D['mid'] - 0.5) * (D['tau'] <= 240),
}
print(f"DISCOVERY, {len(Y):,} rows, {len(np.unique(slot)):,} slots, coins {[COINS[int(c)] for c in np.unique(D['coin'])]}. One variable at a time: residual (c) on the variable.")
print(f"  {'variable':<34}{'coef':>9}{'t (slot)':>10}{'c per 1 sd':>12}   by time left: t (60-240 | 300-540 | 600-840)")
def uni(x, k):
    x = np.where(np.isfinite(x), x, 0.0)[k]; y = e[k]; g = slot[k]; x = x - x.mean(); b = (x * y).sum() / (x * x).sum()
    u, inv = np.unique(g, return_inverse=True); s = np.bincount(inv, x * (y - b * x)); se = np.sqrt((s ** 2).sum()) / (x * x).sum(); return b, b / se, b * x.std()
allk = (D['mid'] > 0.03) & (D['mid'] < 0.97)
for n, x in F.items():
    b, t, c1 = uni(x, allk); ts = [uni(x, allk & (D['tau'] >= a) & (D['tau'] <= bb))[1] for a, bb in ((60, 240), (300, 540), (600, 840))]
    print(f"  {n:<34}{b:>9.3f}{t:>+10.1f}{c1:>+12.2f}   {ts[0]:+5.1f} | {ts[1]:+5.1f} | {ts[2]:+5.1f}")
