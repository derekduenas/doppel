"""Tables from speed.py output. t-scores are across 15-minute blocks."""
import sys, json, math
import numpy as np
d = json.load(open(sys.argv[1])); cfgs = [tuple(c) for c in d['cfgs']]; rows = d['rows']
blocks = sorted({r[2] for r in rows}); bi = {b: i for i, b in enumerate(blocks)}; nb = len(blocks); hours = nb * 0.25
def tstat(x): return x.mean() / (x.std(ddof=1) / math.sqrt(len(x))) if len(x) > 1 and x.std() > 0 else 0.0
print(f'DESIGN2 windows where Binance and Coinbase feeds are complete: {sum(r[1] == 900 for r in rows)} of 15m, {sum(r[1] == 300 for r in rows)} of 5m, {nb} fifteen-minute blocks ({hours:.1f} h).')
print('Maker rests 100 contracts at the best bid and best ask. Result = price received against the mid 5 s later (30 s, settlement), maker fee 0.')
print('Guard: pull the ask when the feed rose by theta cents of P(Up) within the last W ms, the bid when it fell. "+N ms" feeds are the recorded trades shifted to exchange time + N ms (hypothetical).')
for dur in (900, 300):
    print(f"\n=== {dur // 60}m windows ===")
    last_t = None
    for ci, (tname, fname, frac, theta, w_ms) in enumerate(cfgs):
        per = [np.zeros(nb) for _ in range(3)]; src = {}; Q = 0.0; n_ord = 0
        for slug, wd, blk, out in rows:
            if wd != dur: continue
            n, agg = out[str(ci)]; n_ord += n
            for s, a in agg.items():
                Q += a[0]; x = src.setdefault(s, [0.0, 0.0]); x[0] += a[0]; x[1] += a[1]
                for h in range(3): per[h][bi[blk]] += a[1 + h] / 100
        if tname != last_t:
            print(f"\n{tname}"); last_t = tname
        g = 'no guard' if fname == 'none' else f'guard: {fname}' + ('' if (theta, w_ms) == (0.5, 1000.0) else f' (theta {theta}c, W {w_ms:.0f} ms)')
        place = 'back of queue' if frac else 'always first'
        if Q <= 0:
            print(f"  {g:32s} {place:13s}: no fills"); continue
        srcs = ' | '.join(f"{name} {100 * src[k][0] / Q:.0f}% {src[k][1] / src[k][0]:+.2f}c" for k, name in (('print_at', 'queue'), ('print_through', 'trade-through'), ('cross', 'book-through')) if k in src)
        print(f"  {g:32s} {place:13s}: {Q / hours * 24:>10,.0f} contracts/day | 5 s {100 * per[0].sum() / Q:+.2f}c t {tstat(per[0]):+5.1f} ${per[0].sum() / hours * 24:+9,.0f}/day | 30 s {100 * per[1].sum() / Q:+.2f}c t {tstat(per[1]):+5.1f} | settle {100 * per[2].sum() / Q:+.2f}c t {tstat(per[2]):+5.1f} | {srcs}")
