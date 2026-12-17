"""Who actually trades on PM US after a sharp Binance perp move, and when? DESIGN2.

Same events as jumps.py (>= THR bp in 50 ms). Public PM US prints by venue trade time relative
to the trigger trade (jumpdef.py), split into takers trading with the jump and against it.
Markout = move to the mid 5 s after the print, minus the full taker fee.
"""
import sys
sys.path.insert(0, '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/mm')
import numpy as np
sys.path.insert(0,'/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/evidence/2026-12-15-mm-speed')
from jumpdef import triggers
from pathlib import Path
from datetime import datetime, UTC
from mmx.data import Cache

NS = 10**9; MS = 10**6
C = Path('/tmp/claude-0/s/731705863877/scratchpad/mmcache')
ts = lambda *a: int(datetime(*a, tzinfo=UTC).timestamp())
T0, T1 = ts(2026, 11, 28, 3), ts(2026, 12, 3, 0)
THR = float(sys.argv[1]); CME = sys.argv[3]
TRIG = sys.argv[2]  # 'binance' (perp) or 'coinbase' (spot), each on its own clock
EDGES = [-1000, -500, -200, -100, -50, -20, 0, 20, 40, 65, 95, 135, 250, 1000]

def last(t, v, at):
    i = np.searchsorted(t, at, side='right') - 1
    return np.where(i >= 0, v[np.clip(i, 0, None)], np.nan)
def srt(t, v):
    o = np.argsort(t, kind='stable'); return t[o], v[o]


def cme_open(h):
    d = datetime.fromtimestamp(h, UTC); wd, hr = d.weekday(), d.hour
    if hr == 22: return False
    if wd == 5: return False
    if wd == 4 and hr >= 22: return False
    if wd == 6 and hr < 23: return False
    return True

acc = {(d, w): np.zeros((len(EDGES) - 1, 3)) for d in (300, 900) for w in (1, -1)}  # contracts, net pnl c, prints
n_ev = {300: 0, 900: 0}; hours = set()
h = T0
while h < T1:
    if cme_open(h) != (CME == 'open'):
        h += 3600; continue
    cache = Cache(C)
    bz = cache.lead('lead_binance_perp_trades', h - 5, h + 3605) if TRIG == 'binance' else cache.spot('spot_coinbase', h - 5, h + 3605)
    if len(bz['te']) < 1000:
        h += 3600; continue
    bte, bpx = srt(bz['te'], np.log(bz['px']))
    pm = []
    for slug in cache.slugs(h - 900, h + 4500):
        w = cache.window(slug); b = w.book
        if len(b.tw) < 100: continue
        lag = np.clip(-np.nan_to_num(b.tt_lag_ms), 0, 100)
        tv = np.maximum.accumulate(b.tw - (lag * MS).astype(np.int64))
        bid = b.bid_px[:, 0].astype(float); ask = b.ask_px[:, 0].astype(float)
        mid = np.where((bid <= 0) | (ask <= 0), np.nan, (bid + ask) / 2)
        tex = np.minimum(w.trades.tt, w.trades.tw); o = np.argsort(tex, kind='stable')
        pm.append((w, tv, mid, tex[o], w.trades.px[o].astype(float), w.trades.qty[o], w.trades.taker_buy[o]))
    if pm: hours.add(h)
    for on, sgn in triggers(bte, bpx, THR, h * NS + NS, (h + 3600) * NS - 2 * NS):
        for w, tv, mid, tex, px, qty, tb in pm:
            if not (w.start + 20 <= on / NS <= w.end - 40): continue
            m0 = last(tv, mid, np.array([on - 200 * MS]))[0]
            if not (m0 == m0 and 20 <= m0 <= 80): continue
            dur = w.end - w.start; n_ev[dur] += 1
            lo, hi = np.searchsorted(tex, [on + EDGES[0] * MS, on + EDGES[-1] * MS])
            for j in range(lo, hi):
                m5 = last(tv, mid, np.array([tex[j] + 5 * NS]))[0]
                if not m5 == m5: continue
                side = 1 if tb[j] else -1
                fee = 6.95 * (px[j] / 100) * (1 - px[j] / 100)
                bi = np.searchsorted(EDGES, (tex[j] - on) / MS, side='right') - 1
                a = acc[(dur, side * sgn)][bi]; a[0] += qty[j]; a[1] += qty[j] * (side * (m5 - px[j]) - fee); a[2] += 1
    h += 3600

H = len(hours)
print(f'CME {CME}. DESIGN2, {H} hours. Trigger: {TRIG} trade price jumps >= {THR:g} bp in 50 ms after 500 ms of quiet. Public PM US prints around each jump; time 0 = the {TRIG} trade at which the move reaches the threshold (when a trigger could really fire), on its own clock.')
print('Net = move to the mid 5 s after the print minus the full taker fee. $/day = all such takers together.')
for dur in (900, 300):
    print(f"\n{dur // 60}m windows, {n_ev[dur]} events ({n_ev[dur] / H * 24:.0f}/day).")
    print(f"{'ms after jump':>16s} | {'takers WITH the jump':^44s} | {'takers AGAINST the jump':^44s}")
    print(f"{'':>16s} | {'per event':>10s} {'per 10 ms':>10s} {'net/contract':>12s} {'$/day':>8s} | {'per event':>10s} {'per 10 ms':>10s} {'net/contract':>12s} {'$/day':>8s}")
    tot = [0.0, 0.0]
    for bi in range(len(EDGES) - 1):
        wd = (EDGES[bi + 1] - EDGES[bi]) / 10
        s = f"{EDGES[bi]:>7d}..{EDGES[bi + 1]:<6d} |"
        for k, wj in enumerate((1, -1)):
            a = acc[(dur, wj)][bi]
            s += f" {a[0] / n_ev[dur]:10.1f} {a[0] / n_ev[dur] / wd:10.2f} {(a[1] / a[0] if a[0] else 0):+11.2f}c {a[1] / 100 / H * 24:+8,.0f} |"
            if -100 <= EDGES[bi] < 135: tot[k] += a[1] / 100 / H * 24
        print(s)
    print(f"  from -100 to +135 ms: takers with the jump ${tot[0]:+,.0f}/day, against it ${tot[1]:+,.0f}/day")
