"""Generated from the minute-model study file of the same name (see gen notes in RESULT.md): point-price settlement (5 s mean of the perp at the window marks), market hours, gold as the companion series."""
import mcfg
"""Shared pieces for the minute-level model: loading, volatility forecast, clustered statistics, trade pricing."""
import numpy as np
from scipy.special import ndtr, ndtri
from fetchmin import OUT

COINS = ('GOLD', 'SILVER')
fee = lambda p: 7.0 * p * (1.0 - p)

def load(name):
    D = dict(np.load(f'{OUT}/panel-{name}.npz')); ok = np.isfinite(D['bid']) & np.isfinite(D['ask']) & (D['ask'] > D['bid'] - 1e-9) & np.isfinite(D['d']) & np.isfinite(D['rT'])
    D = {k: v[ok] for k, v in D.items()}; D['day'] = (D['slot'] // 86400).astype(int); D['spread'] = D['ask'] - D['bid']; return D

def clus(v, g):
    """mean, t (clustered by g), n clusters."""
    v = np.asarray(v, float); k = np.isfinite(v); v, g = v[k], g[k]
    if len(v) < 30: return np.nan, np.nan, 0
    u, inv = np.unique(g, return_inverse=True); m = v.mean(); s = np.bincount(inv, v - m); se = np.sqrt((s ** 2).sum()) / len(v)
    return m, (m / se if se > 0 else np.nan), len(u)

VOLX = ('rv60', 'rv300', 'rv900', 'rv3600', 'rv14400')
def vol_design(D):
    h = D['hour'] * 2 * np.pi / 24
    return np.c_[np.ones(len(D['tau'])), *[np.log(D[k] + 1e-7) for k in VOLX], np.log(D['brv300'] + 1e-7), np.sin(h), np.cos(h), np.sin(2 * h), np.cos(2 * h), np.log(D['tau'] / 900.0),
                 np.log((D['sv60'] + 1e-9) / (D['sv14400'] / 240 + 1e-9)).clip(-5, 5)]
def vol_fit(D, rows):
    """log of realised volatility over the rest of the window on past volatilities, time of day and time left; per coin dummies."""
    X = vol_design(D); k = rows & np.isfinite(D['fut_rv']) & (D['tau'] >= 180); y = np.log(D['fut_rv'][k] + 1e-7)
    C = np.eye(6)[D['coin'].astype(int)]; Z = np.c_[X, C[:, 1:]]; beta = np.linalg.lstsq(Z[k], y, rcond=None)[0]
    res = y - Z[k] @ beta; return dict(beta=beta, s2=float(res.var()))
def vol_pred(D, m):
    C = np.eye(6)[D['coin'].astype(int)]; Z = np.c_[vol_design(D), C[:, 1:]]
    return np.exp(Z @ m['beta'] + 0.5 * m['s2'] * 0)        # median forecast, per sqrt(second)

def zscore(D, sig): return D['d'] / (sig * np.sqrt(D['tau']))

def taker(D, buy, sell, delay=0, fee=fee, cent=False):
    """result in cents per contract and the side-signed spot return to settlement, for taker buys of yes (at ask) and sells (at bid).
    delay 0: the closing quote of the decision minute. delay 1: the closing quote one minute later, whatever it is.
    delay 'worst': the worst quote seen during the next minute (highest ask for a buy, lowest bid for a sale)."""
    A, Bd = {0: ('ask', 'bid'), 1: ('ask_next', 'bid_next'), 'worst': ('ask_hi_next', 'bid_lo_next')}[delay]; A, Bd = D[A], D[Bd]
    if cent: A = np.ceil(A * 100 - 1e-6) / 100; Bd = np.floor(Bd * 100 + 1e-6) / 100      # entry moved to the next whole cent against us (as if only whole-cent prices had size)
    ok = np.isfinite(A) & np.isfinite(Bd) & (A <= 1) & (Bd >= 0); buy = buy & ok & (A < 0.9999); sell = sell & ok & (Bd > 0.0001)
    pnl = np.r_[(D['Y'][buy] - A[buy]) * 100 - fee(A[buy]), (Bd[sell] - D['Y'][sell]) * 100 - fee(Bd[sell])]
    return pnl, np.r_[D['rT'][buy], -D['rT'][sell]], np.r_[D['slot'][buy], D['slot'][sell]], np.r_[np.flatnonzero(buy), np.flatnonzero(sell)]
def maker(D, buy, sell):
    b = buy & D['fill_buy'].astype(bool); s = sell & D['fill_sell'].astype(bool)
    pnl = np.r_[(D['Y'][b] - D['bid'][b]) * 100, (D['ask'][s] - D['Y'][s]) * 100]
    # control for a maker uses the spot return AFTER the fill minute only: the move during that minute is the cost of being picked off, not luck
    rp = D['rT'] - D['r1n']; return pnl, np.r_[rp[b], -rp[s]], np.r_[D['slot'][b], D['slot'][s]], np.r_[np.flatnonzero(b), np.flatnonzero(s)]

def report(lab, pnl, r, slot, sigtau, beta=None):
    """raw mean (t) and mean after subtracting beta x standardised signed spot return (zero-mean control)."""
    if len(pnl) < 30: return f'  {lab:<44}{len(pnl):>8,}  too few'
    x = r / sigtau; b = beta if beta is not None else float(np.cov(pnl, x)[0, 1] / x.var())
    m, t, n = clus(pnl, slot); mc, tc, _ = clus(pnl - b * x, slot)
    return f'  {lab:<44}{len(pnl):>8,}{n:>7,}{m:>+9.2f} ({t:>+5.1f}){mc:>+9.2f} ({tc:>+5.1f})   beta {b:5.1f}'
HDR = f"  {'':<44}{'trades':>8}{'slots':>7}{'raw c (t)':>17}{'controlled c (t)':>17}"

def law_file(name): return f'law-L{name[1:]}.json' if name[0] == 'A' else 'law.json'
def law_apply(D, lawfile='law.json'):
    """spot-only law fitted on PRE (law.py): volatility forecast, z, calibrated probability. No Kalshi input."""
    import json
    from mlaw import vol_design as vd, zfeat
    L = json.load(open(f'{OUT}/{lawfile}'))['law']; X = vd(D); n = len(D['tau']); sig = np.full(n, np.nan); pc = np.full(n, np.nan)
    g = np.where(D['tau'] <= 240, 0, np.where(D['tau'] <= 540, 1, 2))
    for ci, coin in enumerate(COINS):
        k = D['coin'] == ci
        if not k.any() or coin not in L: continue
        sig[k] = np.exp(X[k] @ np.array(L[coin]['vol'])); z = D['d'][k] / (sig[k] * np.sqrt(D['tau'][k])); Z = zfeat(z); p = np.zeros(k.sum())
        for q in range(3):
            c = L[coin]['cal'][str(q)]; m = g[k] == q; p[m] = 1 / (1 + np.exp(-(Z[m] @ np.array(c['w']) + c['b'])))
        pc[k] = p
    return sig, D['d'] / (sig * np.sqrt(D['tau'])), pc
