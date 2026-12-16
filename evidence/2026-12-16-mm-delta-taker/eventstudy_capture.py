"""Event study around delta-taker signals (design data, DESIGN2): who moves first?

For every signal (deltatake rule, kappa 1, margin 2c; time 0 = the Binance perp trade's
exchange stamp), in 10 ms steps from -300 to +300 ms:
  - each venue's log price move since -300 ms, signed in the signal's direction, in bp
    (venue exchange clocks)
  - PM US: share of signals whose book, AT A BOOK STAMP in that step, still offers a quote the
    rule would take; and the PM mid move in cents (book stamps only)
Also: how long the Binance move took to build (first trade 0.2 bp away from the reference
price, to the signal trade).
"""
import sys, math
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
from pathlib import Path
from datetime import datetime, UTC
from scipy.stats import norm
from mmx.data import Cache

NS = 10**9; MS = 10**6
C = Path('/tmp/claude-0/s/731705863877/scratchpad/mmcache')
ts = lambda *a: int(datetime(*a, tzinfo=UTC).timestamp())
T0, T1 = ts(2026, 11, 28, 3), ts(2026, 12, 3, 0)
MINBP = 0.5; KAP = 1.0; MG = 2.0; STEP = 10; OFF = np.arange(-300, 301, STEP)
VEN = [('binance perp', 'lead', 'lead_binance_perp_trades'), ('hyperliquid', 'lead', 'lead_hyperliquid_trades'), ('coinbase', 'spot', 'spot_coinbase'), ('kraken', 'spot', 'spot_kraken'), ('bitstamp', 'spot', 'spot_bitstamp'), ('coinbase L2 mid', 'lead', 'spot_l2_coinbase'), ('gemini L2 mid', 'lead', 'spot_l2_gemini')]
MINSZ = float(sys.argv[1]) if len(sys.argv) > 1 else 0.0   # only signals with predicted shift >= this many cents

def last(t, v, at):
    i = np.searchsorted(t, at, side='right') - 1
    return np.where(i >= 0, v[np.clip(i, 0, None)], np.nan)
def srt(t, v):
    o = np.argsort(t, kind='stable'); return t[o], v[o]
def fee_c(px): return 6.95 * (px / 100.0) * (1 - px / 100.0)

vsum = {v[0]: np.zeros(len(OFF)) for v in VEN}; vn = {v[0]: np.zeros(len(OFF)) for v in VEN}
av_n = np.zeros(len(OFF)); av_y = np.zeros(len(OFF)); md_s = np.zeros(len(OFF))
build = []; nsig = 0; h = T0; ROW = []
while h < T1:
    cache = Cache(C)
    bz = cache.lead('lead_binance_perp_trades', h - 910, h + 3605)
    if len(bz['te']) < 1000:
        h += 3600; continue
    bte, bpx = srt(bz['te'], np.log(bz['px']))
    vd = {}
    for name, kind, stream in VEN:
        try:
            z = (cache.spot if kind == 'spot' else cache.lead)(stream, h - 10, h + 3605)
            if len(z['te']) > 50: vd[name] = srt(z['te'], np.log(z['px']))
        except Exception: pass
    grid = np.arange((h - 905) * NS, (h + 3601) * NS, NS); r1 = np.diff(last(bte, bpx, grid))
    rr = np.where(np.isfinite(r1), r1, 0.0); ok1 = np.isfinite(r1).astype(float)
    c1 = np.concatenate([[0.0], np.cumsum(rr)]); c2 = np.concatenate([[0.0], np.cumsum(rr * rr)]); cn = np.concatenate([[0.0], np.cumsum(ok1)])
    ref = last(bte, bpx, bte - 50 * MS); refq = last(bte, bpx, bte - 550 * MS); d = bpx - ref
    cand = np.nonzero((np.abs(d) * 1e4 >= MINBP) & (np.abs(ref - refq) * 1e4 < 1.0) & (bte >= h * NS + NS) & (bte < (h + 3600) * NS - 2 * NS))[0]
    kk = np.clip(((bte[cand] - grid[0]) // NS).astype(int), 0, len(r1)); k0 = np.clip(kk - 900, 0, None)
    n = cn[kk] - cn[k0]; mu = (c1[kk] - c1[k0]) / np.maximum(n, 1)
    vol = np.sqrt(np.maximum((c2[kk] - c2[k0]) / np.maximum(n, 1) - mu * mu, 0.0)); vol[n <= 300] = np.nan
    ct = bte[cand]; cd = d[cand]
    seen = set()
    for slug in cache.slugs(h - 900, h + 4500):
        w = cache.window(slug); bk = w.book
        if len(bk.tw) < 100: continue
        tv = np.maximum.accumulate(bk.tw + (np.nan_to_num(bk.tt_lag_ms) * MS).astype(np.int64))
        bid = bk.bid_px[:, 0].astype(float); ask = bk.ask_px[:, 0].astype(float)
        mid = np.where((bid <= 0) | (ask <= 0), np.nan, (bid + ask) / 2)
        left = w.end - ct / NS; m0 = last(tv, mid, ct - 300 * MS)
        with np.errstate(invalid='ignore', divide='ignore'):
            dP = 100.0 * norm.pdf(norm.ppf(m0 / 100.0)) * np.abs(cd) / (vol * np.sqrt(np.maximum(left - 40.0, 10.0)))
            idx = np.nonzero((ct / NS >= w.start + 20) & (left >= 60) & (m0 >= 5) & (m0 <= 95) & np.isfinite(dP) & (KAP * dP - 6.95 * (m0 / 100.0) * (1 - m0 / 100.0) - 0.5 >= MG) & (dP >= MINSZ))[0]
        prev = -10**18
        for i in idx:
            on = int(ct[i])
            if on - prev < NS: continue
            prev = on; nsig += 1
            sgn = 1 if cd[i] > 0 else -1; edge_px = float(m0[i]) + sgn * KAP * float(dP[i])
            tk = np.full(len(OFF), np.nan); mdv = np.full(len(OFF), np.nan)
            # PM book at stamps
            k0_ = np.searchsorted(tv, on - 300 * MS, side='left'); k1_ = np.searchsorted(tv, on + 305 * MS, side='left')
            for k in range(k0_, k1_):
                b = int(round((tv[k] - on) / MS / STEP)) + 30
                if not 0 <= b < len(OFF): continue
                a = float(bk.ask_px[k, 0] if sgn > 0 else bk.bid_px[k, 0])
                okq = 0 < a < 100 and sgn * (edge_px - a) - fee_c(a) >= MG
                av_n[b] += 1; av_y[b] += okq
                if mid[k] == mid[k]: md_s[b] += sgn * (mid[k] - float(m0[i])); mdv[b] = sgn * (mid[k] - float(m0[i]))
                tk[b] = okq
            j0 = np.searchsorted(bte, on - 50 * MS, side='right'); j1 = cand[i]
            dev = np.abs(bpx[j0:j1 + 1] - ref[cand[i]]) * 1e4 >= 0.2
            bld = (on - bte[j0 + int(np.argmax(dev))]) / MS if dev.any() else 0.0
            cbv = np.full(len(OFF), np.nan)
            if 'coinbase' in vd:
                t_, p_ = vd['coinbase']; base = last(t_, p_, np.array([on - 300 * MS]))[0]
                cbv = sgn * (last(t_, p_, on + OFF * MS) - base) * 1e4
            ROW.append((on, sgn, float(dP[i]), bld, float(abs(cd[i]) * 1e4), int(w.end - w.start), float(m0[i]), tk, mdv, cbv))
            if on in seen: continue
            seen.add(on)
            # how long the Binance move took to build
            j0 = np.searchsorted(bte, on - 50 * MS, side='right'); j1 = cand[i]
            dev = np.abs(bpx[j0:j1 + 1] - ref[cand[i]]) * 1e4 >= 0.2
            build.append((on - bte[j0 + int(np.argmax(dev))]) / MS if dev.any() else 0.0)
            for name, (t_, p_) in vd.items():
                base = last(t_, p_, np.array([on - 300 * MS]))[0]
                v = sgn * (last(t_, p_, on + OFF * MS) - base) * 1e4
                okv = np.isfinite(v); vsum[name][okv] += v[okv]; vn[name][okv] += 1
    h += 3600

np.savez('/tmp/claude-0/s/731705863877/scratchpad/speed/out/events.npz', on=np.array([r[0] for r in ROW]), sgn=np.array([r[1] for r in ROW]), dP=np.array([r[2] for r in ROW]), build=np.array([r[3] for r in ROW]), rbp=np.array([r[4] for r in ROW]), wlen=np.array([r[5] for r in ROW]), m0=np.array([r[6] for r in ROW]), tk=np.array([r[7] for r in ROW]), md=np.array([r[8] for r in ROW]), cb=np.array([r[9] for r in ROW]))
b = np.array(build)
print(f'DESIGN2 event study. {nsig} signal-windows, {len(b)} distinct Binance signal trades, min predicted shift {MINSZ:g}c.')
print(f'Binance move build time before the signal trade, ms: share 0 ms {np.mean(b <= 0.5):.0%}; pct 50/75/90/95: {np.percentile(b, [50, 75, 90, 95]).round(0)}')
names = [v[0] for v in VEN if vn[v[0]].sum() > 0]
print(f"\n{'ms':>5s} " + ' '.join(f'{n_[:13]:>13s}' for n_ in names) + f" {'PM mid c':>9s} {'PM takeable':>11s} {'stamps':>7s}")
for q, o in enumerate(OFF):
    if o % 20 and abs(o) > 100: continue
    print(f'{o:>5d} ' + ' '.join(f'{vsum[n_][q] / max(vn[n_][q], 1):>13.2f}' for n_ in names) + f" {md_s[q] / max(av_n[q], 1):>9.2f} {av_y[q] / max(av_n[q], 1):>11.0%} {int(av_n[q]):>7d}")
