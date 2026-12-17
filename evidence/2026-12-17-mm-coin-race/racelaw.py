"""Joint law of five coins from spot alone: P(coin i has the highest return over the window | partial returns so far,
volatility forecasts, time left), by filtered historical simulation.

For each coin the remaining move x_i (from 1 s before the decision to the last-60-s average) is scaled by a volatility
forecast s_i (the minute-model's volatility regression, refitted here per coin on PRE). The joint distribution of the
scaled vector e = x / s is taken as it was observed on PRE synthetic windows (five coins at the same instant, so
correlation and fat tails come with it), in three time-left bands. P_i = share of bank vectors k with
a_i + s_i e_ik the largest of the five. No Kalshi data is used.

  racelaw.py fit            -> {OUT}/racelaw.npz (volatility coefficients, residual bank) and a report on PRE's second half
"""
import sys, os, numpy as np, datetime as dt
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '2026-12-16-mm-minute-model'))
from panel import spot, fresh
from law import vol_design
from racefetch import SETS, OUT, COINS
SYM = {'BTC': 'BTCUSDT', 'ETH': 'ETHUSDT', 'SOL': 'SOLUSDT', 'XRP': 'XRPUSDT', 'HYPE': 'HYPEUSDT'}

def feat(S, B, op, j):
    """decision rows at T = op + 60 (j + 1) for one coin (S) with BTC (B) as the market factor. Same formulas as law.synth."""
    T = op + 60 * (j + 1); tau = 900 - 60 * (j + 1.0); cl = op + 900
    avg = lambda X, T0, T1: (X['cl'][T1 - X['t0']] - X['cl'][T0 - X['t0']]) / (T1 - T0)
    at = lambda X, T: X['lp'][T - X['t0'] - 2]; rv = lambda X, T, h: np.sqrt(np.maximum(X['q'][T - X['t0'] - 1] - X['q'][T - X['t0'] - 1 - h], 1e-14) / h)
    volu = lambda X, h: X['cv'][T - X['t0'] - 1] - X['cv'][T - X['t0'] - 1 - h]
    k = avg(S, op - 60, op); e = avg(S, cl - 60, cl); lpT = at(S, T)
    return dict(ok=fresh(S, T) & fresh(B, T) & fresh(S, op) & fresh(S, cl), slot=cl, tau=tau, a=lpT - k, x=e - lpT, R=e - k,
                rv60=rv(S, T, 60), rv300=rv(S, T, 300), rv900=rv(S, T, 900), rv3600=rv(S, T, 3600), rv14400=rv(S, T, 14400), brv300=rv(B, T, 300),
                sv60=volu(S, 60), sv14400=volu(S, 14400), hour=(T % 86400) / 3600.0,
                fut_rv=np.where(tau > 60, np.sqrt(np.maximum(S['q'][cl - S['t0'] - 60] - S['q'][T - S['t0']], 1e-14) / np.maximum(tau - 60, 1)), np.nan))

def load_spot(a, b): return {c: spot(s, a, b) for c, s in SYM.items()}
def band(tau): return np.where(tau <= 240, 0, np.where(tau <= 540, 1, 2))
def scale(F, beta): return np.exp(vol_design(F) @ beta) * np.sqrt(np.maximum(F['tau'] - 40, 20))

def rows(SP, op, j):
    F = {c: feat(SP[c], SP['BTC'], op, j) for c in COINS}; ok = np.all([F[c]['ok'] for c in COINS], 0); return F, ok

def prob(a, s, tau, bank, K=3000, seed=0, chunk=400):
    """a, s: (n, 5) partial returns and scales; returns (n, 5) probabilities of being the highest."""
    rng = np.random.default_rng(seed); g = band(tau); P = np.full(a.shape, np.nan)
    for q in range(3):
        idx = np.flatnonzero(g == q); Bk = bank[q]; Bk = Bk[rng.choice(len(Bk), min(K, len(Bk)), replace=False)]
        for i in range(0, len(idx), chunk):
            r = idx[i:i + chunk]; fin = a[r][:, None, :] + s[r][:, None, :] * Bk[None, :, :]; w = fin.argmax(2); P[r] = np.stack([(w == c).mean(1) for c in range(5)], 1)
    return P

def fit():
    a, b = SETS['PRE']; SP = load_spot(a, b); a2 = a + dt.timedelta(days=1); op = np.arange(int(a2.timestamp()), int(b.timestamp()) - 900, 60); j = np.random.default_rng(0).integers(0, 14, len(op))
    F, ok = rows(SP, op, j); F = {c: {k: v[ok] for k, v in F[c].items()} for c in COINS}; n = int(ok.sum()); tau = F['BTC']['tau']; slot = F['BTC']['slot']
    half = slot < (a2.timestamp() + b.timestamp()) / 2; beta, betah = {}, {}
    for c in COINS:
        X = vol_design(F[c]); k = np.isfinite(F[c]['fut_rv']) & (tau >= 180); y = np.log(F[c]['fut_rv'] + 1e-7)
        betah[c] = np.linalg.lstsq(X[k & half], y[k & half], rcond=None)[0]; beta[c] = np.linalg.lstsq(X[k], y[k], rcond=None)[0]
    def pieces(bt, rws):
        s = np.stack([scale({k: v[rws] for k, v in F[c].items()}, bt[c]) for c in COINS], 1); A = np.stack([F[c]['a'][rws] for c in COINS], 1); X = np.stack([F[c]['x'][rws] for c in COINS], 1); return A, s, X
    # out-of-sample check: bank and volatility from the first half, scored on the second half
    A1, s1, X1 = pieces(betah, half); e1 = X1 / s1; bank1 = [e1[band(tau[half]) == q] for q in range(3)]
    A2, s2, X2 = pieces(betah, ~half); t2 = tau[~half]; k2 = t2 >= 180; P = prob(A2[k2], s2[k2], t2[k2], bank1); R2 = np.stack([F[c]['R'][~half][k2] for c in COINS], 1); W = np.eye(5)[R2.argmax(1)]
    naive = np.eye(5)[A2[k2].argmax(1)]; print(f'PRE rows {n:,}; second half scored {k2.sum():,}')
    print(f"  Brier per market: law {((P - W) ** 2).mean():.4f}; leader-so-far takes all {((naive - W) ** 2).mean():.4f}; uniform {((0.2 - W) ** 2).mean():.4f}")
    for lo, hi in ((0, 0.02), (0.02, 0.05), (0.05, 0.1), (0.1, 0.2), (0.2, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, 0.9), (0.9, 0.95), (0.95, 0.98), (0.98, 1.01)):
        m = (P >= lo) & (P < hi); print(f"    law {lo:.2f}-{hi:.2f}: n {m.sum():>7,}  mean law {P[m].mean() * 100:6.2f}  outcome {W[m].mean() * 100:6.2f}")
    print('  by coin, mean law vs share of wins: ' + '; '.join(f"{c} {P[:, i].mean() * 100:.1f} / {W[:, i].mean() * 100:.1f}" for i, c in enumerate(COINS)))
    print('  correlation of scaled residuals (first half):'); print(np.round(np.corrcoef(e1.T), 2))
    A, s, X = pieces(beta, np.ones(n, bool)); e = X / s
    np.savez_compressed(f'{OUT}/racelaw.npz', **{f'beta_{c}': beta[c] for c in COINS}, **{f'bank{q}': e[band(tau) == q] for q in range(3)}, fitted_on=np.array([str(a), str(b)])); print('saved racelaw.npz')

if __name__ == '__main__': fit()
