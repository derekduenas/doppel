"""Causal jump trigger shared by jumps.py, jumprace.py and jumptake.py.

A trigger fires at the first trade whose price is >= thr bp away from the last price 50 ms
earlier, provided that earlier price was within 1 bp of the price 550 ms earlier (quiet before
the move) and no trigger fired in the previous second. Everything uses prices at or before the
trigger trade, so time 0 is a moment at which the trigger could really have fired.
"""
import numpy as np

NS = 10**9; MS = 10**6


def last(t, v, at):
    i = np.searchsorted(t, at, side='right') - 1
    return np.where(i >= 0, v[np.clip(i, 0, None)], np.nan)


def triggers(t, lpx, thr, t_from, t_to):
    """t: sorted ns timestamps, lpx: log prices. Returns [(time_ns, sign)] with t_from <= time < t_to."""
    ref = last(t, lpx, t - 50 * MS)
    ref_q = last(t, lpx, t - 550 * MS)
    d = (lpx - ref) * 1e4
    ok = (np.abs(d) >= thr) & (np.abs(ref - ref_q) * 1e4 < 1.0) & (t >= t_from) & (t < t_to)
    out = []; prev = -10**18
    for i in np.nonzero(ok)[0]:
        if t[i] - prev >= NS:
            out.append((int(t[i]), int(np.sign(d[i])))); prev = int(t[i])
    return out
