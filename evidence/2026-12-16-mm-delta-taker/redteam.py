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
MARKS = (5, 30, 60); CLIP = float(opt.get('clip', 100))  # ms; cap on (receive - venue stamp) when rebuilding venue time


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
    bz = cache.lead('lead_binance_perp_trades', h - 910, h + 3605) if TRIG == 'binance' else cache.spot('spot_coinbase', h - 910, h + 3605)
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
            for A in ARR:
                arr = on + A * MS
                j = np.searchsorted(tv, arr, side='right') - 1
                if j < 0 or j + 1 >= len(tv): continue
                P, Q = (bk.ask_px, bk.ask_qty) if sgn > 0 else (bk.bid_px, bk.bid_qty)
                gu, cu = walk(P[j], Q[j], sgn, edge_px, CAP)
                gl, cl = walk(P[j + 1], Q[j + 1], sgn, edge_px, CAP)
                if gl > gu and gl > 0: cl *= gu / gl; gl = gu
                # prints: other takers' fills at passing prices after our arrival and before the next snapshot
                a0 = np.searchsorted(trt, arr, side='right'); a1 = np.searchsorted(trt, tv[j + 1], side='right')
                tq = 0.0
                for k in range(a0, a1):
                    if bool(trb[k]) == (sgn > 0) and passes(float(trp[k]), sgn, edge_px): tq += float(trq[k])
                gp = min(gu, gl + tq); cp = cl + (gp - gl) * (cu / gu if gu > 0 else 0.0)
                for mode, g, c in (('upper', gu, cu), ('prints', gp, cp), ('lower', gl, cl)):
                    if g <= 0: continue
                    avg = c / g; f = fee_c(avg)
                    pn = [g * (sgn * (m - avg) - f) if m == m else float('nan') for m in mk]
                    rows.setdefault((A, mode), []).append((on // (900 * NS), dur, g, pn[0], pn[1], pn[2], g * (sgn * (y - avg) - f)))
    if got_pm: hours.add(h)
    h += 3600

def tstat(blocks, v, nb):
    s = {}
    for b, x in zip(blocks, v): s[b] = s.get(b, 0.0) + x
    x = np.array(list(s.values()) + [0.0] * max(nb - len(s), 0))
    return x.mean() / (x.std(ddof=1) / math.sqrt(len(x))) if len(x) > 1 and x.std() > 0 else 0.0

H = len(hours); nb = H * 4
print(f'SIMULATED [{sys.argv[1]}] trig={TRIG} period={PERIOD} hours={H} flip={FLIP} late={LATE // NS}s last60={LAST60} kappa={KAP} margin={MG} cap={CAP:g}; signals {nsig} ({nsig / max(H, 1) * 24:.0f}/day); 15m+5m together; full 2027 fee')
print(f"{'arrive':>8s} {'bound':>6s} {'orders':>6s} {'contracts':>9s} {'c/ct 5s':>8s} {'t':>5s} {'$/d 5s':>7s} {'$/d 30s':>7s} {'$/d 60s':>7s} {'$/d settle':>10s} {'t':>5s} {'days+':>5s} {'top1%':>6s}")
for A in ARR:
    for mode in ('upper', 'prints', 'lower'):
        r = rows.get((A, mode), [])
        if not r: print(f'{A:>5d} ms {mode:>6s}      0'); continue
        a = np.array(r); blk = a[:, 0]; q = a[:, 2].sum()
        dd = {}
        for x in r: dd[int(x[0]) * 900 // 86400] = dd.get(int(x[0]) * 900 // 86400, 0.0) + x[3]
        srtd = np.sort(a[:, 3])[::-1]; top = srtd[:max(len(srtd) // 100, 1)].sum() / max(a[:, 3].sum(), 1e-9)
        day = lambda c: np.nansum(a[:, c]) / 100 / H * 24
        print(f"{A:>5d} ms {mode:>6s} {len(r):6d} {q:9,.0f} {a[:, 3].sum() / q:+8.2f} {tstat(blk, a[:, 3], nb):+5.1f} {day(3):+7,.0f} {day(4):+7,.0f} {day(5):+7,.0f} {day(6):+10,.0f} {tstat(blk, a[:, 6], nb):+5.1f} {sum(v > 0 for v in dd.values())}/{len(dd):<3d} {top:6.0%}")
c = np.array(calib)
if len(c) > 50:
    print('\ncalibration: realised 5 s mid change in our direction (c) by predicted shift (c)')
    for lo_, hi_ in ((0, 4), (4, 6), (6, 9), (9, 14), (14, 25), (25, 1e9)):
        m = (c[:, 0] >= lo_) & (c[:, 0] < hi_)
        if m.sum(): print(f'  predicted {lo_:>4g}-{hi_:<6g} n {m.sum():6d}  mean predicted {c[m, 0].mean():6.2f}  realised {c[m, 1].mean():+6.2f}  ratio {c[m, 1].mean() / c[m, 0].mean():+.2f}')
    print(f'  slope through origin {np.sum(c[:, 0] * c[:, 1]) / np.sum(c[:, 0] ** 2):+.3f}   by seconds left: ' + '  '.join(f'{a_}-{b_}s {np.sum(c[(c[:, 3] >= a_) & (c[:, 3] < b_), 0] * c[(c[:, 3] >= a_) & (c[:, 3] < b_), 1]) / max(np.sum(c[(c[:, 3] >= a_) & (c[:, 3] < b_), 0] ** 2), 1e-9):+.2f}' for a_, b_ in ((5, 60), (60, 120), (120, 300), (300, 900))))
