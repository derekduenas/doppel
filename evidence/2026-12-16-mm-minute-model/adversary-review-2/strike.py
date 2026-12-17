"""Objection 1d/1e: is floor_strike known at the open? is result = expv >= strike? is expv = Binance last-60-s average + basis?"""
import sys, numpy as np
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/adv2')
from common import *
for coin in COINS:
    S = spot(SYM[coin]); out = []
    K = {k: np.concatenate([kal(coin, m)[k] for m in MONTHS]) for k in ('close', 'strike', 'expv', 'yes')}
    o = np.argsort(K['close']); K = {k: v[o] for k, v in K.items()}
    cl = K['close']; op = cl - 900
    # chain: strike of the window opening at t equals expv of the window closing at t?
    nxt = np.searchsorted(cl, op); has = (nxt < len(cl)) & (cl[np.minimum(nxt, len(cl) - 1)] == op)
    prev_expv = np.where(has, K['expv'][np.minimum(nxt, len(cl) - 1)], np.nan)
    rel = (K['strike'] - prev_expv) / K['strike'] * 1e4
    basis = (np.log(K['strike']) - S.avg(op - 60, op)) * 1e4
    bend = (np.log(K['expv']) - S.avg(cl - 60, cl)) * 1e4
    fut = (S.avg(cl - 60, cl) - S.avg(op - 60, op)) * 1e4          # Binance return over the window, in bp
    after = (S.px(cl + 900) - S.px(cl)) * 1e4
    # basis demeaned by a causal 1-day rolling median (basis level drifts slowly)
    bdm = basis - np.array([np.nanmedian(basis[max(0, i - 96):i]) if i > 10 else np.nan for i in range(len(basis))])
    k = np.isfinite(bdm) & np.isfinite(fut)
    c1 = np.corrcoef(bdm[k], fut[k])[0, 1]; c2 = np.corrcoef(bdm[k], after[k])[0, 1]
    tie = np.mean(np.abs(K['expv'] - K['strike']) < 1e-9)
    mism = (K['expv'] >= K['strike']) != K['yes']
    print(f"{coin}: n {len(cl):,}; strike==prev expv exact {np.mean(np.abs(rel[has]) < 1e-6) * 100:.1f}% of {has.sum():,} (|diff|>0.5bp {np.mean(np.abs(rel[has]) > 0.5) * 100:.2f}%); "
          f"basis bp mean {np.nanmean(basis):+.2f} sd {np.nanstd(basis):.2f}; end-basis minus open-basis sd {np.nanstd(bend - basis):.2f} bp; "
          f"corr(demeaned basis, window return) {c1:+.4f} (n {k.sum()}, ~1/sqrt(n) {1 / np.sqrt(k.sum()):.4f}); corr with next-15-min return {c2:+.4f}; "
          f"result mismatches {mism.sum()} (ties expv==strike {tie * 100:.2f}%; mismatches that are ties {np.sum(mism & (np.abs(K['expv'] - K['strike']) < 1e-9))}, mismatch rel diff bp {np.round((K['expv'][mism] / K['strike'][mism] - 1) * 1e4, 3)[:8]})")
