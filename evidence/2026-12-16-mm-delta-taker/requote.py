"""Re-quote after a move: post inside the gap that makers leave, priced by the delta model.

Design data only (DESIGN2), simulation. Same signals as deltatake.py (kappa 1, margin 2c would
fire a taker order). Instead of taking, our POST-ONLY quotes reach PM US at on + A ms:
    bid = floor(F - m), ask = ceil(F + m),   F = mid_before + sign * lam * dP
A quote is placed only if it improves the best price on its side and does not cross, checked
against BOTH the last book stamped at or before arrival and the next one (strict clock).
It rests for L seconds, then is cancelled.
Fills (maker fee 0):
  natural  - taker prints on our side at our price or worse for the taker, after arrival, while
             resting (price-time priority: we are alone at the best price)
  picked   - worst case for us: at the first Binance trade after the signal at which the model's
             fair value has moved through our quote by fee + 1c, a faster taker lifts all of it
P&L per contract = our price against the mid 60 s after the fill (and against settlement).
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
T0, T1 = ts(2026, 11, 28, 3), ts(2026, 12, 3, 0)
A_MS = int(sys.argv[1]) if len(sys.argv) > 1 else 110
CAP = 100.0; MINBP = 0.5; KAP = 1.0; MG = 2.0
CONF = [(lam, m, L) for lam in (1.0, 1.4) for m in (1, 2) for L in (1, 3)]

def last(t, v, at):
    i = np.searchsorted(t, at, side='right') - 1
    return np.where(i >= 0, v[np.clip(i, 0, None)], np.nan)
def srt(t, v):
    o = np.argsort(t, kind='stable'); return t[o], v[o]
def fee_c(px): return 6.95 * (px / 100.0) * (1 - px / 100.0)

rows = {c: [] for c in CONF}   # (block, kind, qty, pnl60, pnl_settle)
placed = {c: 0 for c in CONF}; nsig = 0; hours = set(); h = T0
cache0 = Cache(C); brti = cache0.brti_raw(T0 - 3600, T1 + 3600)
while h < T1:
    cache = Cache(C)
    bz = cache.lead('lead_binance_perp_trades', h - 910, h + 3610)
    if len(bz['te']) < 1000:
        h += 3600; continue
    bte, bpx = srt(bz['te'], np.log(bz['px']))
    grid = np.arange((h - 905) * NS, (h + 3601) * NS, NS); r1 = np.diff(last(bte, bpx, grid))
    rr = np.where(np.isfinite(r1), r1, 0.0); ok1 = np.isfinite(r1).astype(float)
    c1 = np.concatenate([[0.0], np.cumsum(rr)]); c2 = np.concatenate([[0.0], np.cumsum(rr * rr)]); cn = np.concatenate([[0.0], np.cumsum(ok1)])
    ref = last(bte, bpx, bte - 50 * MS); refq = last(bte, bpx, bte - 550 * MS); d = bpx - ref
    cand = np.nonzero((np.abs(d) * 1e4 >= MINBP) & (np.abs(ref - refq) * 1e4 < 1.0) & (bte >= h * NS + NS) & (bte < (h + 3600) * NS - 5 * NS))[0]
    kk = np.clip(((bte[cand] - grid[0]) // NS).astype(int), 0, len(r1)); k0 = np.clip(kk - 900, 0, None)
    n = cn[kk] - cn[k0]; mu = (c1[kk] - c1[k0]) / np.maximum(n, 1)
    vol = np.sqrt(np.maximum((c2[kk] - c2[k0]) / np.maximum(n, 1) - mu * mu, 0.0)); vol[n <= 300] = np.nan
    ct = bte[cand]; cd = d[cand]; got_pm = False
    for slug in cache.slugs(h - 900, h + 4500):
        w = cache.window(slug); bk = w.book; tr = w.trades
        y = settle_from_index(brti, w.start, w.end)
        if len(bk.tw) < 100 or y is None: continue
        got_pm = True
        tv = np.maximum.accumulate(bk.tw + (np.nan_to_num(bk.tt_lag_ms) * MS).astype(np.int64))   # strict: the exchange stamp itself
        bid = bk.bid_px[:, 0].astype(float); ask = bk.ask_px[:, 0].astype(float)
        mid = np.where((bid <= 0) | (ask <= 0), np.nan, (bid + ask) / 2)
        left = w.end - ct / NS; m0 = last(tv, mid, ct - 200 * MS)
        with np.errstate(invalid='ignore', divide='ignore'):
            dP = 100.0 * norm.pdf(norm.ppf(m0 / 100.0)) * np.abs(cd) / (vol * np.sqrt(np.maximum(left - 40.0, 10.0)))
            idx = np.nonzero((ct / NS >= w.start + 20) & (left >= 60) & (m0 >= 5) & (m0 <= 95) & np.isfinite(dP) & (KAP * dP - 6.95 * (m0 / 100.0) * (1 - m0 / 100.0) - 0.5 >= MG))[0]
        tro = np.argsort(tr.tt, kind='stable'); trt = tr.tt[tro]; trp = tr.px[tro].astype(float); trq = tr.qty[tro]; trb = tr.taker_buy[tro]
        prev = -10**18
        for i in idx:
            on = int(ct[i])
            if on - prev < NS: continue
            prev = on; nsig += 1
            sgn = 1 if cd[i] > 0 else -1
            arr = on + A_MS * MS
            j = np.searchsorted(tv, arr, side='right') - 1
            if j < 0 or j + 1 >= len(tv): continue
            ib = cand[i]; delta = float(dP[i]) / abs(float(cd[i]))   # cents per unit log move
            for conf in CONF:
                lam, m, L = conf
                F = float(m0[i]) + sgn * lam * float(dP[i])
                end = arr + L * NS
                b0 = np.searchsorted(bte, on, side='right'); b1 = np.searchsorted(bte, end, side='right')
                Ft = F + delta * lam * (bpx[b0:b1] - bpx[ib]); tt_b = bte[b0:b1]
                for side, px in ((+1, math.floor(F - m)), (-1, math.ceil(F + m))):   # +1 = our bid (we buy), -1 = our ask (we sell)
                    if not 1 <= px <= 99: continue
                    okp = True
                    for jj in (j, j + 1):
                        bb = bid[jj]; aa = ask[jj]
                        if side > 0 and not ((bb <= 0 or px > bb) and (aa <= 0 or px < aa)): okp = False
                        if side < 0 and not ((aa <= 0 or px < aa) and (bb <= 0 or px > bb)): okp = False
                    if not okp: continue
                    placed[conf] += 1
                    # picked off: fair value has gone through our quote by fee + 1c
                    thru = (px - Ft) if side > 0 else (Ft - px)     # > 0 means our quote is stale against us
                    bad = np.nonzero(thru - fee_c(px) >= 1.0)[0]
                    t_pick = int(tt_b[bad[0]]) if len(bad) else None
                    t_stop = min(end, t_pick) if t_pick is not None else end
                    a0 = np.searchsorted(trt, max(arr, on), side='right'); a1 = np.searchsorted(trt, t_stop, side='right')
                    filled = 0.0; fills = []
                    for k in range(a0, a1):
                        hit = (not trb[k] and trp[k] <= px) if side > 0 else (trb[k] and trp[k] >= px)
                        if hit and filled < CAP:
                            q = min(float(trq[k]), CAP - filled); filled += q; fills.append((int(trt[k]), q, 'natural'))
                    if t_pick is not None and t_pick >= arr and filled < CAP:
                        fills.append((t_pick, CAP - filled, 'picked'))
                    elif t_pick is not None and t_pick < arr:
                        fills = [(arr, CAP, 'picked')]
                    for tf, q, kind in fills:
                        jm = np.searchsorted(tv, tf + 60 * NS, side='right') - 1; mk = mid[jm]
                        if not mk == mk: continue
                        rows[conf].append((on // (900 * NS), kind, q, q * side * (mk - px), q * side * (y - px)))
    if got_pm: hours.add(h)
    h += 3600

def tstat(blocks, v, nb):
    s = {}
    for b, x in zip(blocks, v): s[b] = s.get(b, 0.0) + x
    x = np.array(list(s.values()) + [0.0] * max(nb - len(s), 0))
    return x.mean() / (x.std(ddof=1) / math.sqrt(len(x))) if len(x) > 1 and x.std() > 0 else 0.0

H = len(hours); nb = H * 4
print(f'SIMULATED. Re-quote after a move. DESIGN2, {H} hours, quotes arrive {A_MS} ms after the Binance trade, cap {CAP:g} a side, maker fee 0, strict clock. Signals {nsig} ({nsig / H * 24:.0f}/day). 15m+5m together. All 8 settings shown.')
print(f"{'lam':>4s} {'m':>2s} {'L':>2s} {'quotes/d':>8s} {'nat fills':>9s} {'nat ct':>8s} {'nat c/ct':>8s} {'picked':>6s} {'pick c/ct':>9s} {'$/d 60s':>8s} {'t':>5s} {'$/d settle':>10s} {'t':>5s} {'days+':>5s}")
for conf in CONF:
    r = rows[conf]; lam, m, L = conf
    nat = [x for x in r if x[1] == 'natural']; pk = [x for x in r if x[1] == 'picked']
    qn = sum(x[2] for x in nat); qp = sum(x[2] for x in pk)
    dd = {}
    for x in r: dd[int(x[0]) * 900 // 86400] = dd.get(int(x[0]) * 900 // 86400, 0.0) + x[3]
    print(f"{lam:4.1f} {m:2d} {L:2d} {placed[conf] / H * 24:8.0f} {len(nat):9d} {qn:8,.0f} {(sum(x[3] for x in nat) / qn if qn else 0):+8.2f} {len(pk):6d} {(sum(x[3] for x in pk) / qp if qp else 0):+9.2f} {sum(x[3] for x in r) / 100 / H * 24:+8,.0f} {tstat([x[0] for x in r], [x[3] for x in r], nb):+5.1f} {sum(x[4] for x in r) / 100 / H * 24:+10,.0f} {tstat([x[0] for x in r], [x[4] for x in r], nb):+5.1f} {sum(v > 0 for v in dd.values())}/{len(dd)}")
