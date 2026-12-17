"""Independent rebuild of the ARCHIVE-B decision panel from raw files (k-*.npz, s-*.npz).
Own code; only the frozen law COEFFICIENTS (law-L<month>.json) and the rule definitions are taken from the study.
Reads ONLY: k-{COIN}-A2026-0{5..8}.npz, s-{SYM}-{2026-04-26..2026-09-02}.npz, law-L2026-0{5..8}.json.
"""
import os, json, datetime as dt
import numpy as np

M = '/tmp/claude-0/s/731705863877/scratchpad/minute'
COINS = ('ETH', 'SOL', 'XRP', 'DOGE', 'BNB', 'HYPE')
SYM = dict(ETH='ETHUSDT', SOL='SOLUSDT', XRP='XRPUSDT', DOGE='DOGEUSDT', BNB='BNBUSDT', HYPE='HYPEUSDT')
MONTHS = ('2026-05', '2026-06', '2026-07', '2026-08')
U = dt.timezone.utc
T0 = int(dt.datetime(2026, 4, 26, tzinfo=U).timestamp())       # first second of the spot grid
T1 = int(dt.datetime(2026, 9, 3, tzinfo=U).timestamp())
N = T1 - T0
FEE = lambda p: 7.0 * p * (1 - p)

class Spot:
    """per-second grid. close[k] = close of the 1-s kline that OPENS at T0+k, i.e. the price as of time T0+k+1."""
    def __init__(self, sym):
        c = np.full(N, np.nan); v = np.zeros(N); tb = np.zeros(N)
        d = dt.datetime(2026, 4, 26, tzinfo=U)
        while d < dt.datetime(2026, 9, 3, tzinfo=U):
            fn = f"{M}/s-{sym}-{d:%Y-%m-%d}.npz"
            if os.path.exists(fn):
                z = np.load(fn); k = z['t'] - T0; g = (k >= 0) & (k < N); c[k[g]] = z['c'][g]; v[k[g]] = z['v'][g]; tb[k[g]] = z['tb'][g]
            d += dt.timedelta(days=1)
        self.real = np.isfinite(c)
        idx = np.where(self.real, np.arange(N), 0); np.maximum.accumulate(idx, out=idx)
        first = np.argmax(self.real); idx[:first] = first
        self.lp = np.log(c[idx])                                   # forward filled log close
        self.cn = np.r_[0, np.cumsum(self.real)]                   # cn[k] = # real seconds among klines 0..k-1
        self.cv = np.r_[0, np.cumsum(v)]; self.cb = np.r_[0, np.cumsum(tb)]; self.cl = np.r_[0, np.cumsum(self.lp)]
        r5 = np.zeros(N); r5[5:] = self.lp[5:] - self.lp[:-5]
        sec = T0 + np.arange(N); self.q = np.r_[0, np.cumsum(np.where(sec % 5 == 0, r5 ** 2, 0))]

    # all functions take absolute unix seconds; "price known at time T" = close of kline opening at T-1
    def px(self, T):           # log price as of time T (close of the kline that ends at T)
        return self.lp[np.asarray(T) - T0 - 1]
    def avg(self, a, b):       # mean of closes of klines opening in [a, b)
        return (self.cl[b - T0] - self.cl[a - T0]) / (b - a)
    def rv(self, T, h):        # realised vol per sqrt(second) from 5-s returns of prices known up to T (kline opens < T-1)
        i = np.asarray(T) - T0 - 1
        return np.sqrt(np.maximum(self.q[i] - self.q[i - h], 1e-14) / h)
    def vol(self, T, h):
        i = np.asarray(T) - T0 - 1; return self.cv[i] - self.cv[i - h]
    def fresh(self, T):
        i = np.asarray(T) - T0 - 1
        return ((self.cn[i] - self.cn[i - 60]) >= 1) & ((self.cn[i] - self.cn[i - 14400]) >= 7200)

_SP = {}
def spot(sym):
    if sym not in _SP: _SP[sym] = Spot(sym)
    return _SP[sym]

def kal(coin, month):
    return dict(np.load(f'{M}/k-{coin}-A{month}.npz'))

ZK = np.array([-4, -3, -2.5, -2, -1.6, -1.3, -1, -0.75, -0.5, -0.25, 0, 0.25, 0.5, 0.75, 1, 1.3, 1.6, 2, 2.5, 3, 4.0])
def zbasis(z):
    z = np.clip(z, -6, 6); return np.stack([np.clip((z - a) / (b - a), 0, 1) for a, b in zip(ZK[:-1], ZK[1:])], 1)

def law_prob(coin, month, S, B, Tlaw, tau, d):
    """frozen law for (coin, month): inputs evaluated with spot as of time Tlaw - 1 (the study uses Tlaw = T: 1-s lag).
    S = spot object whose path is used, B = BTC spot. d = log distance (already computed by the caller)."""
    L = json.load(open(f'{M}/law-L{month}.json'))['law'][coin]
    Tq = Tlaw - 1                     # all features from prices known at Tlaw-1
    hr = ((Tlaw % 86400) / 3600.0) * 2 * np.pi / 24
    X = np.stack([np.ones(len(tau)), *[np.log(S.rv(Tlaw, h) + 1e-7) for h in (60, 300, 900, 3600, 14400)],
                  np.log(B.rv(Tlaw, 300) + 1e-7), np.sin(hr), np.cos(hr), np.sin(2 * hr), np.cos(2 * hr), np.log(tau / 900.0),
                  np.clip(np.log((S.vol(Tlaw, 60) + 1e-9) / (S.vol(Tlaw, 14400) / 240 + 1e-9)), -5, 5)], 1)
    sig = np.exp(X @ np.array(L['vol'])); z = d / (sig * np.sqrt(np.maximum(tau - 40, 20)))
    g = np.where(tau <= 240, 0, np.where(tau <= 540, 1, 2)); p = np.full(len(tau), np.nan); Zb = zbasis(z)
    for q in range(3):
        c = L['cal'][str(q)]; m = g == q; p[m] = 1 / (1 + np.exp(-(Zb[m] @ np.array(c['w']) + c['b'])))
    return p, z

def rows(coin, month, shift=0, path_sym=None, lead=0):
    """one row per (window, j=0..13). shift: seconds to move ALL law inputs earlier (>0) (placebo); lead: seconds into the future
    for the distance only (deliberate leak). path_sym: use another symbol's spot path for d and vol (placebo)."""
    K = kal(coin, month); S = spot(path_sym or SYM[coin]); S0 = spot(SYM[coin]); B = spot('BTCUSDT')
    n = len(K['close']); op = K['close'] - 900
    out = []
    for j in range(14):
        T = op + 60 * (j + 1); tau = np.full(n, 900.0 - 60 * (j + 1)); Tl = T - shift
        ref = S.avg(op - 60 - shift, op - shift)              # Binance average over 60 s before the (shifted) open
        d = S.px(Tl - 1 + lead) - ref                          # price known at T-1 (+lead)
        p, z = law_prob(coin, month, S, B, Tl, tau, d)
        ok = S0.fresh(T) & B.fresh(T) & S0.fresh(op) & np.isfinite(K['bid'][:, j]) & np.isfinite(K['ask'][:, j]) & (K['ask'][:, j] >= K['bid'][:, j] - 1e-9) & np.isfinite(K['expv'])
        r = dict(coin=np.full(n, COINS.index(coin)), w=np.arange(n), slot=K['close'], j=np.full(n, j), tau=tau, T=T, Y=K['yes'].astype(float),
                 bid=K['bid'][:, j], ask=K['ask'][:, j], p=p, z=z, d=d, ok=ok, month=np.full(n, int(month[-2:])))
        for f in ('bid', 'ask', 'bid_lo', 'bid_hi', 'ask_lo', 'ask_hi', 'px', 'px_lo', 'px_hi', 'px_mean', 'vol', 'oi'):
            r[f + '_n'] = K[f][:, j + 1]                           # next minute (j+1 <= 14)
            if f not in ('bid', 'ask'): r[f + '_0'] = K[f][:, j]
        r['bid_p'] = K['bid'][:, j - 1] if j > 0 else np.full(n, np.nan); r['ask_p'] = K['ask'][:, j - 1] if j > 0 else np.full(n, np.nan)
        out.append(r)
    return {k: np.concatenate([o[k] for o in out]) for k in out[0]}

def panel(shift=0, path_map=None, lead=0, months=MONTHS):
    P = []
    for m in months:
        for c in COINS:
            P.append(rows(c, m, shift, (path_map or {}).get(c), lead))
    D = {k: np.concatenate([p[k] for p in P]) for k in P[0]}
    D = {k: v[D['ok']] for k, v in D.items()}
    return D

def r1(D, p=None, lo=0.90, hi=0.98, tmin=180, tmax=840, mirror=False):
    """R1 signals. returns boolean buy-yes, sell-yes (buy no)."""
    p = D['p'] if p is None else p
    t = (D['tau'] >= tmin) & (D['tau'] <= tmax); qy = D['ask']; qn = 1 - D['bid']
    if not mirror:
        by = t & (qy >= lo) & (qy <= hi) & (p - qy >= 0); sn = t & (qn >= lo) & (qn <= hi) & ((1 - p) - qn >= 0)
    else:
        by = t & (qy >= lo) & (qy <= hi) & (p - qy < 0); sn = t & (qn >= lo) & (qn <= hi) & ((1 - p) - qn < 0)
    return by & np.isfinite(p), sn & ~by & np.isfinite(p)

def pnl_at(D, by, sn, pa=None, pb=None):
    """taker result, cents per contract after fee; pa = price paid for yes, pb = price received for yes sale."""
    pa = D['ask'] if pa is None else pa; pb = D['bid'] if pb is None else pb
    okb = by & np.isfinite(pa) & (pa < 0.9999) & (pa <= 1); oks = sn & np.isfinite(pb) & (pb > 0.0001) & (pb >= 0)
    ix = np.r_[np.flatnonzero(okb), np.flatnonzero(oks)]
    v = np.r_[(D['Y'][okb] - pa[okb]) * 100 - FEE(pa[okb]), (pb[oks] - D['Y'][oks]) * 100 - FEE(pb[oks])]
    side = np.r_[np.ones(okb.sum()), -np.ones(oks.sum())]
    return v, ix, side

def clus(v, g):
    v = np.asarray(v, float); u, inv = np.unique(g, return_inverse=True); m = v.mean(); s = np.bincount(inv, v - m)
    se = np.sqrt((s ** 2).sum()) / len(v); return m, m / se, len(u)
