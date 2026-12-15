"""If we took the stale PM US quote after a sharp Binance perp move, what would speed be worth?

Same events as jumps.py. For an order that reaches PM US `A` ms after the trigger trade
(jumpdef.py; the trigger venue's clock), buy YES at the best ask after an up-jump (sell YES at the best bid
after a down-jump), up to CAP contracts, one level only.
  upper bound: fill at the book in effect at the venue at arrival (snapshot venue time <= arrival)
  lower bound: only what is still offered at that price or better in the next snapshot after arrival
P&L per contract = move to the mid 5 s later (and to settlement) minus the taker fee
(0.0695 p (1-p), shown at full fee and with the 70% rebate that ends 2026-12-31).
Design data only (DESIGN2); venue clocks are taken at face value.
"""
import sys, math
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
from jumpdef import triggers
from pathlib import Path
from datetime import datetime, UTC
from mmx.data import Cache, settle_from_index

NS = 10**9; MS = 10**6
C = Path('/tmp/claude-0/s/731705863877/scratchpad/mmcache')
ts = lambda *a: int(datetime(*a, tzinfo=UTC).timestamp())
T0, T1 = ts(2026, 11, 28, 3), ts(2026, 12, 3, 0)
THR = float(sys.argv[1]); TRIG = sys.argv[2] if len(sys.argv) > 2 else 'binance'; CAP = float(sys.argv[3]) if len(sys.argv) > 3 else 100.0
CLOCK = sys.argv[4] if len(sys.argv) > 4 else 'te'  # 'te' = the trigger venue's own clock; 'tw' = when we received it in New York
SRC = {'binance': ('lead', 'lead_binance_perp_trades'), 'coinbase': ('spot', 'spot_coinbase'), 'coinbase_l2': ('lead', 'spot_l2_coinbase')}
WHEN = 'on its own clock' if CLOCK == 'te' else 'from when we received it in New York (so it is our order latency)'
ARR = [0, 30, 65, 80, 95, 110, 135, 185, 250, 400] if (TRIG == 'binance' and CLOCK == 'te') else [0, 5, 10, 15, 20, 30, 40, 50, 65, 80, 110, 150, 250]


def last(t, v, at):
    i = np.searchsorted(t, at, side='right') - 1
    return np.where(i >= 0, v[np.clip(i, 0, None)], np.nan)

def srt(t, v):
    o = np.argsort(t, kind='stable'); return t[o], v[o]

rows = {(d, a, m): [] for d in (300, 900) for a in ARR for m in ('upper', 'lower')}  # (block, qty, pnl5_full, pnl5_reb, settle_full)
n_ev = {300: 0, 900: 0}; hours = set()
cache0 = Cache(C); brti = cache0.brti_raw(T0 - 3600, T1 + 3600)
h = T0
while h < T1:
    cache = Cache(C)
    bz = (cache.spot if SRC[TRIG][0] == 'spot' else cache.lead)(SRC[TRIG][1], h - 5, h + 3605)
    if len(bz['te']) < 1000:
        h += 3600; continue
    bte, bpx = srt(bz[CLOCK], np.log(bz['px']))
    pm = []
    for slug in cache.slugs(h - 900, h + 4500):
        w = cache.window(slug); b = w.book
        y = settle_from_index(brti, w.start, w.end)
        if len(b.tw) < 100 or y is None: continue
        lag = np.clip(-np.nan_to_num(b.tt_lag_ms), 0, 100)
        tv = np.maximum.accumulate(b.tw - (lag * MS).astype(np.int64))
        bid = b.bid_px[:, 0].astype(float); ask = b.ask_px[:, 0].astype(float)
        mid = np.where((bid <= 0) | (ask <= 0), np.nan, (bid + ask) / 2)
        pm.append((w, tv, mid, float(y)))
    if pm: hours.add(h)
    for on, sgn in triggers(bte, bpx, THR, h * NS + NS, (h + 3600) * NS - 2 * NS):
        for w, tv, mid, y in pm:
            if not (w.start + 20 <= on / NS <= w.end - 40): continue
            bk = w.book; dur = w.end - w.start
            m0 = last(tv, mid, np.array([on - 200 * MS]))[0]
            if not (m0 == m0 and 20 <= m0 <= 80): continue
            n_ev[dur] += 1
            j5 = np.searchsorted(tv, on + 5 * NS, side='right') - 1; m5 = mid[j5]
            if not m5 == m5: continue
            for A in ARR:
                j = np.searchsorted(tv, on + A * MS, side='right') - 1
                if j < 0 or j + 1 >= len(tv): continue
                px = int(bk.ask_px[j, 0] if sgn > 0 else bk.bid_px[j, 0]); q = float(bk.ask_qty[j, 0] if sgn > 0 else bk.bid_qty[j, 0])
                if px <= 0 or px >= 100: continue
                # next snapshot after arrival: size still offered at px or better
                if sgn > 0:
                    ok = (bk.ask_px[j + 1] > 0) & (bk.ask_px[j + 1] <= px); q2 = float(bk.ask_qty[j + 1][ok].sum())
                else:
                    ok = (bk.bid_px[j + 1] >= px); q2 = float(bk.bid_qty[j + 1][ok].sum())
                fee = 6.95 * (px / 100) * (1 - px / 100)
                for mode, qty in (('upper', min(q, CAP)), ('lower', min(q, q2, CAP))):
                    if qty <= 0: continue
                    g5 = sgn * (m5 - px); gs = sgn * (y - px)
                    rows[(dur, A, mode)].append((on // (900 * NS), qty, qty * (g5 - fee), qty * (g5 - 0.3 * fee), qty * (gs - fee)))
    h += 3600

def tstat(blocks, v, nb):
    s = {}
    for b, x in zip(blocks, v): s[b] = s.get(b, 0.0) + x
    x = np.array(list(s.values()) + [0.0] * max(nb - len(s), 0))
    return x.mean() / (x.std(ddof=1) / math.sqrt(len(x))) if len(x) > 1 and x.std() > 0 else 0.0

H = len(hours); nb = H * 4
print(f'DESIGN2, {H} hours with PM US books. Trigger: {TRIG} price jumps >= {THR:g} bp in 50 ms after 500 ms of quiet; "arrive after" counts from the {TRIG} trade at which the move reaches the threshold, {WHEN}; cap {CAP:g} contracts per event; window priced 20-80c.')
for dur in (900, 300):
    print(f"\n{dur // 60}m windows: {n_ev[dur]} events ({n_ev[dur] / H * 24:.0f}/day)")
    print(f"{'arrive after':>13s} {'bound':>6s} {'events':>7s} {'contracts':>10s} {'5 s full fee':>14s} {'t':>6s} {'$/day':>8s} {'5 s rebated':>12s} {'t':>6s} {'$/day':>8s} {'settle full':>12s} {'t':>6s}")
    for A in ARR:
        for mode in ('upper', 'lower'):
            r = rows[(dur, A, mode)]
            if not r: print(f'{A:>10d} ms {mode:>6s}       0'); continue
            blk = [x[0] for x in r]; q = sum(x[1] for x in r); f = [x[2] for x in r]; rb = [x[3] for x in r]; st = [x[4] for x in r]
            print(f"{A:>10d} ms {mode:>6s} {len(r):7d} {q:10,.0f} {sum(f) / q:+13.2f}c {tstat(blk, f, nb):+6.1f} {sum(f) / 100 / H * 24:+8,.0f} {sum(rb) / q:+11.2f}c {tstat(blk, rb, nb):+6.1f} {sum(rb) / 100 / H * 24:+8,.0f} {sum(st) / q:+11.2f}c {tstat(blk, st, nb):+6.1f}")

print('\nBy UTC day, 15m and 5m together, 5 s result at full fee ($):')
days = sorted({int(x[0]) * 900 // 86400 for r in rows.values() for x in r})
print(f"{'arrive after':>13s} {'bound':>6s} " + ' '.join(datetime.fromtimestamp(d * 86400, UTC).strftime('%m-%d').rjust(8) for d in days))
for A in (ARR[2], ARR[4], ARR[6]):
    for mode in ('upper', 'lower'):
        tot = {d: 0.0 for d in days}
        for dur in (900, 300):
            for x in rows[(dur, A, mode)]:
                tot[int(x[0]) * 900 // 86400] += x[2] / 100
        print(f"{A:>10d} ms {mode:>6s} " + ' '.join(f'{tot[d]:+8,.0f}' for d in days))
