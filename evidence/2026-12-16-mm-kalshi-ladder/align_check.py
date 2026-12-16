"""Alignment check: does the Binance bar stamped t end at t (no look-ahead)? Design set only."""
import sys, numpy as np
p = '/tmp/claude-0/s/731705863877/scratchpad/wt-fresh/evidence/2026-12-16-mm-kalshi-ladder/analyze2.py'
src = open(p).read().split("NAMES = ")[0]; sys.argv = ['x']; exec(src)
ts_ = sorted(t for t in M if (t - 60) in M and bars(t) is not None and bars(t) > 3)
dm = np.array([M[t] - M[t - 60] for t in ts_]); i = np.array([bars(t) for t in ts_])
ok = np.abs(dm) < 300
for lag in (-2, -1, 0, 1, 2):
    dp = bp[i + lag] - bp[i + lag - 1]
    print(f'lag {lag:+d} min: corr(ladder-centre change ending t, Binance bar stamped t{lag:+d}) = {np.corrcoef(dm[ok], dp[ok])[0, 1]:+.3f}   n {ok.sum()}')
