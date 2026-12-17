"""Shared pieces for the Coin Race study: panel loading (market-level rows), clustered statistics, taker pricing."""
import sys, os, numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '2026-12-16-mm-minute-model'))
from lib import clus, fee
from rules import boot
from racefetch import OUT, COINS
lg = lambda p: np.log(np.clip(p, 0.004, 0.996) / (1 - np.clip(p, 0.004, 0.996)))

def load(name, tmin=180, tmax=840):
    """market-level rows (event-minute x coin) with a two-sided quote, a law value and a result. Also the event-minute arrays (n, 5)."""
    D = dict(np.load(f'{OUT}/racepanel-{name}.npz')); k = D['ok'] & (D['tau'] >= tmin) & (D['tau'] <= tmax) & np.isfinite(D['y']).all(1) & np.isfinite(D['P']).all(1); E = {kk: v[k] for kk, v in D.items()}
    n = len(E['tau']); M = {kk: E[kk].reshape(-1) for kk in ('P', 'y', 'bid', 'ask', 'vol', 'oi', 'bid_next', 'ask_next', 'ask_hi_next', 'bid_lo_next', 'a', 's')}
    M['coin'] = np.tile(np.arange(5), n); M['slot'] = np.repeat(E['slot'], 5); M['tau'] = np.repeat(E['tau'], 5); M['row'] = np.repeat(np.arange(n), 5)
    M['mid'] = (M['bid'] + M['ask']) / 2; M['spread'] = M['ask'] - M['bid']; M['rank'] = (-E['a']).argsort(1).argsort(1).reshape(-1)          # 0 = leader so far
    q = np.isfinite(M['bid']) & np.isfinite(M['ask']) & (M['ask'] >= M['bid'] - 1e-9); M['q'] = q; return E, M

def taker(M, buy, sell, delay=0, extra=0.0):
    """result (c per contract after fee) of buying yes at the ask (buy) or buying no at 1 - bid (sell). extra: cents paid beyond the quote."""
    A, B = {0: ('ask', 'bid'), 1: ('ask_next', 'bid_next'), 'worst': ('ask_hi_next', 'bid_lo_next')}[delay]; A = M[A] + extra / 100; B = M[B] - extra / 100
    ok = np.isfinite(A) & np.isfinite(B); buy = buy & ok & (A < 0.9999) & (A > 0); sell = sell & ok & (B > 0.0001) & (B < 1)
    pnl = np.r_[(M['y'][buy] - A[buy]) * 100 - fee(A[buy]), (B[sell] - M['y'][sell]) * 100 - fee(B[sell])]
    return pnl, np.r_[M['slot'][buy], M['slot'][sell]], np.r_[np.flatnonzero(buy), np.flatnonzero(sell)]
def line(lab, pnl, g): m, t, n = clus(pnl, g); return f"  {lab:<46}{len(pnl):>8,}{n:>7,}{m:>+9.3f}{t:>+7.2f}" if len(pnl) >= 30 else f"  {lab:<46}{len(pnl):>8,}  too few"
HDR = f"  {'':<46}{'trades':>8}{'slots':>7}{'mean c':>9}{'t':>7}"
