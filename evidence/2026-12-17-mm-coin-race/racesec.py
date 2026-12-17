"""Per-second joint law for every event of a set: P (events, seconds, 5) for decision seconds T = open + 60 .. open + 840
(time left 840 .. 60 s). The value at T uses spot known at T - 1 s. Spot only.
  racesec.py SET -> {OUT}/racesec-{SET}.npz  (P as float16, ok mask)"""
import sys, numpy as np
from racefetch import SETS, OUT, COINS, guard
from racelaw import load_spot, scale, band, fresh
from law import vol_design
G = np.arange(60, 841)            # seconds after the open

def feat_T(S, B, op, T):
    tau = (op + 900 - T).astype(float); avg = lambda X, T0, T1: (X['cl'][T1 - X['t0']] - X['cl'][T0 - X['t0']]) / (T1 - T0)
    rv = lambda X, h: np.sqrt(np.maximum(X['q'][T - X['t0'] - 1] - X['q'][T - X['t0'] - 1 - h], 1e-14) / h); volu = lambda X, h: X['cv'][T - X['t0'] - 1] - X['cv'][T - X['t0'] - 1 - h]
    return dict(ok=fresh(S, T) & fresh(B, T) & fresh(S, op), tau=tau, a=S['lp'][T - S['t0'] - 2] - avg(S, op - 60, op), rv60=rv(S, 60), rv300=rv(S, 300), rv900=rv(S, 900), rv3600=rv(S, 3600),
                rv14400=rv(S, 14400), brv300=rv(B, 300), sv60=volu(S, 60), sv14400=volu(S, 14400), hour=(T % 86400) / 3600.0)

def build(name, K=1000):
    guard(name); a, b = SETS[name]; R = np.load(f'{OUT}/race-{name}.npz'); L = np.load(f'{OUT}/racelaw.npz'); SP = load_spot(a, b); op = R['close'] - 900; E = len(op)
    rng = np.random.default_rng(0); bank = [L[f'bank{q}'] for q in range(3)]; bank = [x[rng.choice(len(x), min(K, len(x)), replace=False)].astype('f4') for x in bank]
    P = np.zeros((E, len(G), 5), 'f2'); OK = np.zeros((E, len(G)), bool)
    for e0 in range(0, E, 40):
        o = np.repeat(op[e0:e0 + 40], len(G)); T = o + np.tile(G, len(op[e0:e0 + 40])); F = {c: feat_T(SP[c], SP['BTC'], o, T) for c in COINS}; ok = np.all([F[c]['ok'] for c in COINS], 0)
        A = np.stack([F[c]['a'] for c in COINS], 1).astype('f4'); s = np.stack([scale(F[c], L[f'beta_{c}']) for c in COINS], 1).astype('f4'); g = band(F['BTC']['tau']); p = np.zeros((len(T), 5), 'f4')
        for q in range(3):
            idx = np.flatnonzero(g == q)
            for i in range(0, len(idx), 500):
                r = idx[i:i + 500]; w = (A[r][:, None, :] + s[r][:, None, :] * bank[q][None, :, :]).argmax(2); p[r] = np.stack([(w == c).mean(1) for c in range(5)], 1)
        P[e0:e0 + 40] = p.reshape(-1, len(G), 5); OK[e0:e0 + 40] = ok.reshape(-1, len(G))
        if e0 % 400 == 0: print(name, e0, '/', E, flush=True)
    np.savez_compressed(f'{OUT}/racesec-{name}.npz', P=P, ok=OK, G=G); print('done', name, P.shape)
if __name__ == '__main__': build(sys.argv[1])
