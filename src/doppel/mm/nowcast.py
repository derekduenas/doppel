"""Fair value of a PM US BTC Up/Down window at any instant, from data received by that instant.

Settlement is the mean of the 60 raw BRTI seconds [end-60-lag, end-1-lag] against the opening (E15, E18, E19).
Raw BRTI arrives 0.6-10 s late (E29), so the last second we hold is stale. Spot (a BRTI constituent) is
received continuously. The nowcast index level is the last received BRTI value times the spot move since
that second. Window seconds between that BRTI second and now are set to the nowcast level; later seconds
follow a zero-drift walk from it with the trailing per-second BRTI variance. This is fair-v1
(``lab.fair.fair_up_raw``) with the start of the walk moved from the last BRTI second to now.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

MAX_STALE_S = 30        # no fair value when the newest received BRTI second is older than this
MIN_VOL_COVERAGE = 0.8  # share of the trailing variance window that must be known


def phi(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def pdf(z: float) -> float:
    return math.exp(-0.5 * z * z) / math.sqrt(2.0 * math.pi)


@dataclass(frozen=True)
class Fair:
    p: float              # P(Up)
    dp_dusd: float        # sensitivity of p to the nowcast index level, per USD
    sigma1_usd: float     # BRTI per-second standard deviation (USD)
    level: float          # nowcast index level (USD)
    brti_s: int           # newest received BRTI second used


def future_weight_sq(t_floor: int, lo: int, hi: int) -> float:
    """sum over future seconds k in (t_floor, hi] of w_k^2, w_k = share of the 60 samples at or after k."""
    total = 0.0
    for k in range(t_floor + 1, hi + 1):
        w = (hi - max(k, lo) + 1) / 60.0
        total += w * w
    return total


def nowcast(raw: np.ndarray, rcv: np.ndarray, t0: int, opening: float, t_s: float, end: int,
            spot_now: float | None, spot_ref, lag: int = 0, vol_window: int = 300) -> Fair | None:
    """Fair value at ``t_s`` (unix seconds, float). ``raw``/``rcv`` are BRTI by second from ``t0`` and
    our receive time of each (NaN unknown). ``spot_ref(s)`` returns the spot price received by the end of
    second ``s`` (or None); ``spot_now`` is the latest spot price received by ``t_s``."""
    t_floor = int(math.floor(t_s))
    hi_i = min(t_floor, t0 + len(raw) - 1) - t0
    if hi_i < 0:
        return None
    lo_scan = max(0, hi_i - MAX_STALE_S)
    seg_known = rcv[lo_scan:hi_i + 1] <= t_s          # NaN compares False: unknown
    idx = np.flatnonzero(seg_known & ~np.isnan(raw[lo_scan:hi_i + 1]))
    if idx.size == 0:
        return None
    s_i = lo_scan + int(idx[-1])
    s_star = t0 + s_i
    b_star = float(raw[s_i])
    v_lo = s_i - vol_window
    if v_lo < 0:
        return None
    hist = np.where(rcv[v_lo:s_i + 1] <= t_s, raw[v_lo:s_i + 1], np.nan)
    diffs = np.diff(hist)
    diffs = diffs[~np.isnan(diffs)]
    if diffs.size < MIN_VOL_COVERAGE * vol_window:
        return None
    sig2 = float(np.mean(diffs ** 2))
    level = b_star
    if spot_now is not None:
        ref = spot_ref(s_star)
        if ref is not None and ref > 0:
            level = b_star * spot_now / ref
    lo_s, hi_s = end - 60 - lag, end - 1 - lag
    total, moving = 0.0, 0
    for k in range(lo_s, hi_s + 1):
        i = k - t0
        if k <= s_star and 0 <= i < len(raw) and rcv[i] <= t_s and not math.isnan(raw[i]):
            total += float(raw[i])
        elif k <= s_star:
            return None                                   # a settled window second we never received
        else:
            total += level
            moving += 1
    mean = total / 60.0
    var = sig2 * future_weight_sq(t_floor, lo_s, hi_s)
    if var <= 0:
        p = 1.0 if mean >= opening else 0.0
        return Fair(p, 0.0, math.sqrt(sig2), level, s_star)
    sd = math.sqrt(var)
    z = (mean - opening) / sd
    return Fair(phi(z), pdf(z) * (moving / 60.0) / sd, math.sqrt(sig2), level, s_star)
