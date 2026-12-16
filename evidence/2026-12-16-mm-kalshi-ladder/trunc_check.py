"""How much does the download window (strikes within 0.7% of the SETTLEMENT value) cut out of each snapshot's live ladder? Design set only."""
import sys, numpy as np
p = '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/evidence/2026-12-16-mm-kalshi-ladder/analyze2.py'
src = open(p).read().split("NAMES = ")[0]; sys.argv = ['x']; exec(src)
for tau in TAUS:
    n = miss = fav_miss = long_miss = nofit = ev = 0; svals = []; frac_evt = []
    for (e, c, x), q in quotes.items():
        ev += 1; t = c - tau * 60; f = ladder(q.get(t, []))
        if not f: nofit += 1; continue
        m, s, r, res = f; svals.append(s / x * 100)
        lo, hi = x * 0.993, x * 1.007
        ks = [k for k in range(int((m - 1.645 * s) // 100) * 100, int(m + 1.645 * s) + 100, 100) if m - 1.645 * s <= k <= m + 1.645 * s]
        out = [k for k in ks if not (lo < k <= hi)]
        n += len(ks); miss += len(out); fav_miss += sum(k < m for k in out); long_miss += sum(k > m for k in out); frac_evt.append(len(out) > 0)
    print(f'tau {tau:2d}: events {ev}, no ladder fit {nofit}; ladder std median {np.median(svals):.3f}% of price (90th pct {np.percentile(svals, 90):.3f}%); '
          f'live strikes expected {n}, outside the download window {miss} ({100 * miss / max(n, 1):.1f}%): below centre {fav_miss}, above centre {long_miss}; snapshots affected {100 * np.mean(frac_evt):.1f}%')
