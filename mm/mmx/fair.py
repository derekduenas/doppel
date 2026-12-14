"""Fair value of a BTC Up/Down window from the settlement math.

Settlement (verified on 160/160 DEV windows): Up iff mean index over [E-60, E-1] >= mean
index over [S-60, S-1]. So D = C - K is a weighted sum of index seconds with weight +1/60 on
the close set and -1/60 on the strike set. At decision time t:

* seconds already delivered by the live index feed are known exactly;
* every other second is the current index nowcast plus future Brownian increments.

Nowcast X(t) = last delivered index value + (Coinbase move since that second). Its error is
common to every estimated second, so it enters with the net weight of estimated seconds,
which is ~0 when both averages are still unknown (basis cancels) and ~1 near expiry.

P(Up) = Phi(E[D] / sd(D)), with
  Var(D) = sigma^2 * integral over future time of (tail weight)^2 + s_n^2 * (net estimated weight)^2.
Everything uses only data received by t.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

NS = 1_000_000_000


@dataclass(frozen=True)
class FairParams:
    vol_halflife_s: float = 600.0  # EWMA of squared 5-s spot changes
    vol_floor: float = 1.0  # $/sqrt(s)
    nowcast_sd: float = 6.0  # $: error of index nowcast when the feed is fresh
    stale_after_s: float = 30.0  # beyond this age, fall back to long-run basis
    stale_sd: float = 11.0  # $: nowcast error with no fresh index value
    basis_halflife_s: float = 1800.0
    max_spot_delay_s: float = 1.0  # drop spot trades received this late (replays)
    tail_scale: float = 1.0  # multiplies sd (calibration knob, fitted on DEV only)
    index_feed: str = "received"  # "received": raw seconds at recorder receive time; "live": 5 s poller


class SpotClock:
    """Causal last-trade price of a spot venue, ignoring late-delivered trades."""

    def __init__(
        self, tw: np.ndarray, te: np.ndarray, px: np.ndarray, max_delay_s: float
    ) -> None:
        ok = (tw - te) < max_delay_s * NS
        self.tw = tw[ok]
        self.px = px[ok]

    def at(self, q_ns: np.ndarray | int) -> np.ndarray:
        i = np.searchsorted(self.tw, q_ns, side="right") - 1
        return np.where(i >= 0, self.px[np.maximum(i, 0)], np.nan)


class IndexKnowledge:
    """What the live index feed has delivered by a given receive time."""

    def __init__(self, tw: np.ndarray, sec: np.ndarray, v: np.ndarray) -> None:
        o = np.argsort(tw, kind="stable")
        self.tw, self.sec, self.v = tw[o], sec[o], v[o]
        self.latest = np.maximum.accumulate(self.sec) if len(self.sec) else self.sec

    def first_seen(self) -> dict[int, tuple[int, float]]:
        """sec -> (receive tw when first delivered, value)."""
        out: dict[int, tuple[int, float]] = {}
        for t, s, x in zip(
            self.tw.tolist(), self.sec.tolist(), self.v.tolist(), strict=True
        ):
            if s not in out:
                out[s] = (t, x)
        return out


def ewma_vol(
    spot: SpotClock, grid_ns: np.ndarray, p: FairParams, warm_s: int = 1800
) -> np.ndarray:
    """Per-second index vol ($/sqrt s) at each grid time, from 5-s spot changes, causal."""
    t_first = int(grid_ns[0]) // NS - warm_s
    t_last = int(grid_ns[-1]) // NS
    secs = np.arange(t_first - t_first % 5, t_last + 5, 5)
    px = spot.at(secs * NS)
    r2 = np.diff(px) ** 2 / 5.0  # variance per second, sample ending at secs[1:]
    r2 = np.where(np.isfinite(r2), r2, np.nan)
    a = 1 - math.exp(-5.0 * math.log(2) / p.vol_halflife_s)
    v = np.empty_like(r2)
    acc = np.nan
    for i, x in enumerate(r2):
        if np.isfinite(x):
            acc = x if not np.isfinite(acc) else acc + a * (x - acc)
        v[i] = acc
    j = np.searchsorted(secs[1:], grid_ns // NS, side="right") - 1
    out = np.sqrt(np.where(j >= 0, v[np.maximum(j, 0)], np.nan))
    return np.maximum(np.nan_to_num(out, nan=p.vol_floor), p.vol_floor)


def norm_cdf(x: np.ndarray) -> np.ndarray:
    from math import erf

    return 0.5 * (1.0 + np.vectorize(erf)(x / math.sqrt(2.0)))


@dataclass
class FairPath:
    grid_ns: np.ndarray
    p_up: np.ndarray  # in [0, 1]
    mean_d: np.ndarray  # $
    sd_d: np.ndarray  # $
    vol: np.ndarray
    nowcast_age_s: np.ndarray


def fair_path(
    start: int,
    end: int,
    grid_ns: np.ndarray,
    spot: SpotClock,
    index: IndexKnowledge,
    p: FairParams,
) -> FairPath:
    """Fair P(Up) at each grid time (ns, ascending). Uses only data received by each grid time."""
    seen = index.first_seen()
    strike_secs = np.arange(start - 60, start)
    close_secs = np.arange(end - 60, end)
    secs = np.concatenate([strike_secs, close_secs])
    w = np.concatenate([np.full(60, -1 / 60), np.full(60, 1 / 60)])
    seen_tw = np.array(
        [seen.get(int(s), (np.iinfo(np.int64).max, np.nan))[0] for s in secs],
        dtype=np.int64,
    )
    seen_v = np.array([seen.get(int(s), (0, np.nan))[1] for s in secs])

    vol = ewma_vol(spot, grid_ns, p)
    # long-run basis (spot - index) from delivered seconds, causal, for stale fallback
    kn_s = index.sec
    kn_spot = spot.at(kn_s * NS)
    kn_b = kn_spot - index.v
    n = len(grid_ns)
    p_up = np.empty(n)
    mean_d = np.empty(n)
    sd_d = np.empty(n)
    age = np.empty(n)
    a_b = 1 - math.exp(-math.log(2) / p.basis_halflife_s)
    b_long = np.empty(len(kn_b))
    acc = 0.0
    for i, x in enumerate(kn_b):
        if np.isfinite(x):
            acc = x if i == 0 else acc + a_b * (x - acc)
        b_long[i] = acc
    spot_now = spot.at(grid_ns)
    for g in range(n):
        t = int(grid_ns[g])
        j = int(np.searchsorted(index.tw, t, side="right")) - 1
        if j >= 0:
            s_k = int(index.latest[j])
            ag = t / NS - (s_k + 1)
        else:
            s_k, ag = -1, 1e9
        age[g] = ag
        if ag <= p.stale_after_s and s_k in seen:
            x_now = seen[s_k][1] + (spot_now[g] - spot.at(s_k * NS))
            n_sd = p.nowcast_sd
        else:
            x_now = spot_now[g] - (b_long[j] if j >= 0 else 0.0)
            n_sd = p.stale_sd
        known = seen_tw <= t
        est = ~known
        # past-but-unknown seconds: estimate from spot at that second minus the same offset
        past = est & (secs < t / NS - 1)
        x = np.where(known, seen_v, x_now)
        if past.any():
            off = x_now - spot_now[g]
            x = np.where(past, spot.at(secs * NS) + off, x)
        m = float(np.dot(w, np.nan_to_num(x, nan=x_now)))
        # future Brownian part: integral of (tail weight)^2 over time
        fut = secs >= t / NS
        if fut.any():
            fs = secs[fut]
            fw = w[fut]
            tail = np.cumsum(fw[::-1])[::-1]
            dt = np.diff(np.concatenate([[t / NS], fs.astype(float)]))
            var_f = float(np.sum(tail**2 * dt)) * vol[g] ** 2
        else:
            var_f = 0.0
        w_est = float(np.sum(w[est]))
        var = var_f + (n_sd * w_est) ** 2 + 1e-6
        sd = math.sqrt(var) * p.tail_scale
        mean_d[g] = m
        sd_d[g] = sd
        p_up[g] = 0.5 * (1.0 + math.erf(m / sd / math.sqrt(2.0)))
    return FairPath(grid_ns, p_up, mean_d, sd_d, vol, age)
