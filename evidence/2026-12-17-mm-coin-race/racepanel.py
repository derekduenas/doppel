"""Decision panel for the Coin Race: one row per (event, minute), five markets each.
  racepanel.py SET [lawfile]  -> {OUT}/racepanel-{SET}.npz
Decision at the close of candle j (j = 0..13), time left 840 .. 60 s. Spot with a 1-second lag. Law: racelaw.npz (spot only)."""
import sys, os, numpy as np
from racefetch import SETS, OUT, COINS, guard
from racelaw import load_spot, rows, scale, prob

def build(name, lawfile='racelaw.npz'):
    guard(name); a, b = SETS[name]; K = np.load(f'{OUT}/race-{name}.npz'); L = np.load(f'{OUT}/{lawfile}'); SP = load_spot(a, b); E = len(K['close']); out = []
    bank = [L[f'bank{q}'] for q in range(3)]
    for j in range(14):
        op = K['close'] - 900; F, ok = rows(SP, op, np.full(E, j)); tau = F['BTC']['tau']
        A = np.stack([F[c]['a'] for c in COINS], 1); s = np.stack([scale(F[c], L[f'beta_{c}']) for c in COINS], 1); P = np.full((E, 5), np.nan); P[ok] = prob(A[ok], s[ok], tau[ok], bank, seed=j)
        R = np.stack([F[c]['R'] for c in COINS], 1); g = lambda k, jj=j: K[k][:, :, jj]
        out.append(dict(slot=K['close'], j=np.full(E, j), tau=tau, ok=ok, P=P, a=A, s=s, Rspot=R, y=K['y'], sv=K['sv'], bid=g('bid'), ask=g('ask'), vol=g('vol'), oi=g('oi'), px=g('px'),
                        bid_next=g('bid', j + 1), ask_next=g('ask', j + 1), ask_hi_next=g('ask_hi', j + 1), bid_lo_next=g('bid_lo', j + 1), pxlo_next=g('px_lo', j + 1), pxhi_next=g('px_hi', j + 1)))
    D = {k: np.concatenate([o[k] for o in out]) for k in out[0]}; np.savez_compressed(f'{OUT}/racepanel-{name}.npz', **D)
    W = K['y']; full = np.isfinite(W).all(1); print(name, E, 'events;', 'five results present', int(full.sum()), '; yes per event', np.round(np.bincount(np.nansum(W[full], 1).astype(int), minlength=3)[:4] / max(full.sum(), 1), 4))
    Rl = out[13]['Rspot']; k = full & out[13]['ok'] & (W.sum(1) == 1); print('  Kalshi winner equals the winner by Binance returns:', round(float((W[k].argmax(1) == Rl[k].argmax(1)).mean()), 4), 'of', int(k.sum()))
    print('  winners by coin:', {c: round(float(W[full][:, i].mean()), 3) for i, c in enumerate(COINS)}); print('  candles with a two-sided quote:', round(float(np.isfinite(K['bid'][:, :, :14] + K['ask'][:, :, :14]).mean()), 4), '; rows', len(D['tau']))
if __name__ == '__main__': build(sys.argv[1], *(sys.argv[2:3]))
