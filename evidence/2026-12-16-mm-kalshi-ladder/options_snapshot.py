"""Options-implied fair value for Kalshi's daily BTC ladder (one snapshot, 2026-12-16 03:20:54Z).
P(S_T > K) = -dC/dK from Deribit's smile, total variance interpolated linearly in time between
the two expiries that bracket Kalshi's close. Read-only public data; nothing is traded."""
import json, math, sys
import numpy as np
from scipy.stats import norm
from scipy.interpolate import PchipInterpolator
d = json.load(open(__file__.rsplit('/', 1)[0] + '/options-snapshot-input.json'))['options']
NOW = 1797391253.9; TK = (22 - 3) * 3600 - 20 * 60 - 54          # seconds to Kalshi close (22:00:00Z)
EXP = {'16DEC26': 8 * 3600 - 3 * 3600 - 20 * 60 - 54, '17DEC26': 24 * 3600 + 8 * 3600 - 3 * 3600 - 20 * 60 - 54}
YR = 365 * 86400.0
def smile(e):
    rows = {}
    for x in d:
        n = x['instrument_name'].split('-')
        if n[1] != e or x.get('mark_iv') in (None, 0): continue
        k = float(n[2]); F = x['underlying_price']
        otm = (n[3] == 'C') == (k >= F)                       # use the out-of-the-money side
        if otm or k not in rows: rows[k] = (x['mark_iv'] / 100.0, x.get('bid_price'), x.get('ask_price'), x.get('open_interest'))
    ks = np.array(sorted(rows)); iv = np.array([rows[k][0] for k in ks])
    return ks, iv, F, rows
S = {e: smile(e) for e in EXP}
for e, (ks, iv, F, rows) in S.items():
    m = (ks > 0.94 * F) & (ks < 1.06 * F)
    print(e, f'T={EXP[e] / 3600:.2f}h forward {F:.0f}', ' '.join(f'{int(k)}:{v * 100:.0f}' for k, v in zip(ks[m], iv[m])))
def w_at(e, k):                                               # total variance at log-moneyness k
    ks, iv, F, _ = S[e]; x = np.log(ks / F)
    return float(PchipInterpolator(x, iv * iv * EXP[e] / YR, extrapolate=True)(k))
def prob(K, F):
    def call(Kx):
        k = math.log(Kx / F); w1, w2 = w_at('16DEC26', k), w_at('17DEC26', k)
        a = (TK - EXP['16DEC26']) / (EXP['17DEC26'] - EXP['16DEC26']); w = w1 + a * (w2 - w1); s = math.sqrt(w)
        d1 = (math.log(F / Kx) + w / 2) / s
        return F * norm.cdf(d1) - Kx * norm.cdf(d1 - s), s
    h = 25.0; (c1, _), (c2, _), (_, s) = call(K - h), call(K + h), call(K)
    return -(c2 - c1) / (2 * h), s, norm.cdf((math.log(F / K) - s * s / 2) / s)
KAL = {43250: (82, 83), 44250: (63, 64), 44750: (51, 52), 45250: (37, 38), 46250: (15, 16)}
spot = 44705.0; fwd = S['17DEC26'][2]
fee = lambda p: 7.0 * (p / 100) * (1 - p / 100)               # Kalshi taker fee, cents per contract (before round-up per order)
print(f'\nKalshi close in {TK / 3600:.2f} h. spot {spot:.0f}, Deribit forward {fwd:.0f}')
print(f"{'strike':>7s} {'Kalshi bid/ask':>14s} {'fair@spot':>9s} {'no-skew':>8s} {'fair@fwd':>8s} {'vol %':>6s} {'edge buy':>8s} {'edge sell':>9s}  (edges vs fair@spot, after taker fee, cents)")
for K, (b, a) in KAL.items():
    p, s, p0 = prob(K, spot); pf, _, _ = prob(K, fwd)
    print(f'{K:>7d} {b:>6d}/{a:<7d} {p * 100:>9.1f} {p0 * 100:>8.1f} {pf * 100:>8.1f} {s / math.sqrt(TK / YR) * 100:>6.0f} {p * 100 - a - fee(a):>8.1f} {b - p * 100 - fee(b):>9.1f}')
