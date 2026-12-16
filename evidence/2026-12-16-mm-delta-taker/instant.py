"""Red-team harness for the delta-gated taker (design data only, simulation).

Same rule as deltatake.py at kappa 1, margin 2c, cap 100 unless a flag changes it. Adds:
  - a third fill bound, "prints": the lower bound plus any quantity that PM US trade prints
    show other takers took at passing prices AFTER our arrival time (we would have been first);
    quotes that vanished with no print are counted as lost
  - marks at 5, 30 and 60 s and at settlement
  - placebos: flip the sign; act 5 s late on the same move
  - other trigger (Coinbase spot) and other period (DEV+SPENT)
  - optional final-60 s extension (T = s/3 there; see RESULT)
  - calibration of the predicted shift against the realised 5 s mid change
  - concentration of profit
usage: redteam.py NAME [trig=binance|coinbase] [period=design2|devspent] [flip] [late5] [last60] [arr=a,b,c]
"""
import sys, math
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
from pathlib import Path
from datetime import datetime, UTC
from scipy.stats import norm
from mmx.data import Cache, settle_from_index

NS = 10**9; MS = 10**6
C = Path('/tmp/claude-0/s/731705863877/scratchpad/mmcache')
ts = lambda *a: int(datetime(*a, tzinfo=UTC).timestamp())
opt = {a.split('=')[0]: (a.split('=')[1] if '=' in a else True) for a in sys.argv[2:]}
TRIG = opt.get('trig', 'binance'); PERIOD = opt.get('period', 'design2')
FLIP = -1 if opt.get('flip') else 1; LATE = 5 * NS if opt.get('late5') else 0; LAST60 = bool(opt.get('last60'))
T0, T1 = {'design2': (ts(2026, 11, 28, 3), ts(2026, 12, 3, 0)), 'devspent': (ts(2026, 11, 25, 22), ts(2026, 11, 26, 20))}[PERIOD]
assert not (T0 < ts(2026, 11, 28, 3) and T1 > ts(2026, 11, 27, 1)) and T1 <= ts(2026, 12, 3, 0), 'sealed period'
ARR = [int(x) for x in opt['arr'].split(',')] if 'arr' in opt else ([-50, 0, 30, 65, 80, 95, 110, 135] if TRIG == 'binance' else [0, 15, 30, 50, 80])
KAP = float(opt.get('kappa', 1.0)); MG = float(opt.get('margin', 2.0)); CAP = float(opt.get('cap', 100.0)); MINBP = 0.5
BINMS = int(opt.get('binms', 20)); MARKS = (5, 30, 60); CLIP = float(opt.get('clip', 100))  # ms; cap on (receive - venue stamp) when rebuilding venue time


def last(t, v, at):
    i = np.searchsorted(t, at, side='right') - 1
    return np.where(i >= 0, v[np.clip(i, 0, None)], np.nan)

def srt(t, v):
    o = np.argsort(t, kind='stable'); return t[o], v[o]

def fee_c(px): return 6.95 * (px / 100.0) * (1 - px / 100.0)

def passes(a, sgn, edge_px): return 0 < a < 100 and sgn * (edge_px - a) - fee_c(a) >= MG

def walk(px, qty, sgn, edge_px, cap):
    got = 0.0; cost = 0.0
    for a, q in zip(px, qty):
        if q <= 0 or not (0 < a < 100): continue
        if not passes(a, sgn, edge_px): break
        t = min(float(q), cap - got); got += t; cost += t * a
        if got >= cap: break
    return got, cost

rows = {}   # (A, mode) -> [(block, dur, qty, p5, p30, p60, psettle)]
calib = []  # (predicted dP signed-normalised, realised 5 s change in our direction, dur, left)
hours = set(); h = T0; nsig = 0
cache0 = Cache(C); brti = cache0.brti_raw(T0 - 3600, T1 + 3600)
while h < T1:
    cache = Cache(C)
    bz = cache.lead('lead_binance_perp_trades', h - 910, h + 3605) if TRIG == 'binance' else cache.lead('spot_l2_coinbase', h - 910, h + 3605) if TRIG == 'cbl2' else cache.spot('spot_coinbase', h - 910, h + 3605)   # cbl2 = Coinbase best bid/ask mid from the level-2 feed, stamped at Coinbase's own time
    if len(bz['te']) < 1000:
        h += 3600; continue
    bte, bpx = srt(bz['te'], np.log(bz['px']))
    grid = np.arange((h - 905) * NS, (h + 3601) * NS, NS); r1 = np.diff(last(bte, bpx, grid))
    rr = np.where(np.isfinite(r1), r1, 0.0); ok1 = np.isfinite(r1).astype(float)
    c1 = np.concatenate([[0.0], np.cumsum(rr)]); c2 = np.concatenate([[0.0], np.cumsum(rr * rr)]); cn = np.concatenate([[0.0], np.cumsum(ok1)])
    ref = last(bte, bpx, bte - 50 * MS); refq = last(bte, bpx, bte - 550 * MS); d = bpx - ref
    cand = np.nonzero((np.abs(d) * 1e4 >= MINBP) & (np.abs(ref - refq) * 1e4 < 1.0) & (bte >= h * NS + NS) & (bte < (h + 3600) * NS - 2 * NS))[0]
    kk = np.clip(((bte[cand] - grid[0]) // NS).astype(int), 0, len(r1)); k0 = np.clip(kk - 900, 0, None)
    n = cn[kk] - cn[k0]; mu = (c1[kk] - c1[k0]) / np.maximum(n, 1)
    vol = np.sqrt(np.maximum((c2[kk] - c2[k0]) / np.maximum(n, 1) - mu * mu, 0.0)); vol[n <= 300] = np.nan
    ct = bte[cand] + LATE; cd = d[cand]
    got_pm = False
    for slug in cache.slugs(h - 900, h + 4500):
        w = cache.window(slug); bk = w.book; tr = w.trades
        y = settle_from_index(brti, w.start, w.end)
        if len(bk.tw) < 100 or y is None: continue
        got_pm = True
        lag = np.clip(-np.nan_to_num(bk.tt_lag_ms), 0, CLIP)
        tv = np.maximum.accumulate(bk.tw - (lag * MS).astype(np.int64))
        bid = bk.bid_px[:, 0].astype(float); ask = bk.ask_px[:, 0].astype(float)
        mid = np.where((bid <= 0) | (ask <= 0), np.nan, (bid + ask) / 2)
        dur = w.end - w.start; left = w.end - ct / NS
        m0 = last(tv, mid, ct - 200 * MS)
        Teff = np.where(left >= 60, left - 40.0, left / 3.0)
        lo = 5.0 if LAST60 else 60.0
        with np.errstate(invalid='ignore', divide='ignore'):
            dP = 100.0 * norm.pdf(norm.ppf(m0 / 100.0)) * np.abs(cd) / (vol * np.sqrt(np.maximum(Teff, 1.0)))
            base = (ct / NS >= w.start + 20) & (left >= lo) & (m0 >= 5) & (m0 <= 95) & np.isfinite(dP)
            idx = np.nonzero(base & (KAP * dP - 6.95 * (m0 / 100.0) * (1 - m0 / 100.0) - 0.5 >= MG))[0]
        tro = np.argsort(tr.tt, kind='stable'); trt = tr.tt[tro]; trp = tr.px[tro]; trq = tr.qty[tro]; trb = tr.taker_buy[tro]
        prev = -10**18
        for i in idx:
            on = int(ct[i])
            if on - prev < NS: continue
            prev = on; nsig += 1
            sgn = (1 if cd[i] > 0 else -1) * FLIP
            edge_px = float(m0[i]) + sgn * KAP * float(dP[i])
            mk = []
            for s in MARKS:
                jm = np.searchsorted(tv, on + s * NS, side='right') - 1; mk.append(mid[jm])
            if not mk[0] == mk[0]: continue
            calib.append((float(dP[i]), sgn * (mk[0] - float(m0[i])), dur, float(left[i])))
            # exact-instant estimator: what an order would get if it arrived exactly at a book stamp
            k0_ = np.searchsorted(tv, on, side='left'); k1_ = np.searchsorted(tv, on + 200 * MS, side='left')
            P, Q = (bk.ask_px, bk.ask_qty) if sgn > 0 else (bk.bid_px, bk.bid_qty)
            acc = {}
            for k in range(k0_, k1_):
                bn = int((tv[k] - on) // (BINMS * MS))
                g, c_ = walk(P[k], Q[k], sgn, edge_px, CAP)
                if g > 0:
                    avg = c_ / g; f = fee_c(avg)
                    v = (g, g * (sgn * (mk[0] - avg) - f), g * (sgn * (mk[2] - avg) - f) if mk[2] == mk[2] else 0.0, g * (sgn * (y - avg) - f))
                else: v = (0.0, 0.0, 0.0, 0.0)
                acc.setdefault(bn, []).append(v)
            for bn, vs in acc.items():
                m_ = np.mean(np.array(vs), axis=0)
                rows.setdefault(bn, []).append((on // (900 * NS), dur, m_[0], m_[1], m_[2], m_[3]))
    if got_pm: hours.add(h)
    h += 3600

def tstat(blocks, v, nb):
    s = {}
    for b, x in zip(blocks, v): s[b] = s.get(b, 0.0) + x
    x = np.array(list(s.values()) + [0.0] * max(nb - len(s), 0))
    return x.mean() / (x.std(ddof=1) / math.sqrt(len(x))) if len(x) > 1 and x.std() > 0 else 0.0

H = len(hours); nb = H * 4
print(f'SIMULATED exact-instant estimator. DESIGN2 {H} hours, kappa {KAP} margin {MG} cap {CAP:g}, clip {CLIP:g} ms, signals {nsig} ({nsig / H * 24:.0f}/day), 15m+5m, full 2027 fee.')
print(f'Each row: orders that would arrive at a book stamp falling in that {BINMS} ms bin after the trigger ({TRIG}) at that venue own time; $/day = mean per observed signal x signals per day.')
print(f"{'arrive ms':>10s} {'obs':>6s} {'filled':>6s} {'ct/sig':>6s} {'$/d 5s':>8s} {'$/d 60s':>8s} {'$/d settle':>10s} {'t settle':>8s} {'c/ct settle':>11s}")
for bn in range(200 // BINMS):
    r = rows.get(bn, [])
    if not r: continue
    a_ = np.array(r); n_ = len(a_); sc = nsig / H * 24 / 100
    q = a_[:, 2].sum()
    print(f"{bn * BINMS:>4d}-{bn * BINMS + BINMS:<5d} {n_:6d} {(a_[:, 2] > 0).mean():6.0%} {a_[:, 2].mean():6.1f} {a_[:, 3].mean() * sc:+8,.0f} {a_[:, 4].mean() * sc:+8,.0f} {a_[:, 5].mean() * sc:+10,.0f} {tstat(a_[:, 0], a_[:, 5], nb):+8.1f} {(a_[:, 5].sum() / q if q else 0):+11.2f}")
