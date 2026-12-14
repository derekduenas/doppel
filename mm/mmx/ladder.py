"""Depth ladder: rest a few ticks behind the mid, keep queue place, catch sweeps.

Motivation (DEV, mmx.pie): makers filled 1.25-4.25 c from the mid earned +1 to +3 c/contract at
30 s and at settlement; makers at the touch on a 1-tick book earned ~0 or less.

reservation r = mid - skew_c * inventory (+ beta * (model - mid))
distance    d = max(d_near, k_vol * sigma_p)  (sigma_p: model 1-sigma price move over horizon_s)
targets     bids floor(r - d - k*step), asks ceil(r + d + k*step), k = 0..n_levels-1
A working order is kept (queue place preserved) while its distance from r stays inside
[d - tol_in, d + (n_levels-1)*step + tol_out]; otherwise it is cancelled and a target re-placed.
Never at or through the opposite best. No quotes near the end, outside [p_lo, p_hi], or with a
one-sided book.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .quoter import FairTrack
from .sim import MarketView, Quote

NS = 1_000_000_000


@dataclass(frozen=True)
class LadderParams:
    d_near: float = 2.0
    n_levels: int = 2
    step: int = 1
    tol_in: float = 0.5
    tol_out: float = 1.0
    k_vol: float = 0.0
    horizon_s: float = 2.0
    beta: float = 0.0
    skew_c: float = 0.1
    size: float = 10.0
    stop_s: float = 30.0
    p_lo: float = 10.0
    p_hi: float = 90.0


class Ladder:
    def __init__(self, q: LadderParams, ft: FairTrack, start: int, end: int) -> None:
        self.q, self.ft, self.start, self.end = q, ft, start, end

    def decide(self, mv: MarketView) -> tuple[Quote, Quote]:
        q = self.q
        if self.end - mv.t / NS < q.stop_s or mv.best_bid <= 0 or mv.best_ask <= 0:
            return None, None
        g = self.ft.at(mv.t)
        if g < 0:
            return None, None
        mid = 0.5 * (mv.best_bid + mv.best_ask)
        fair = mid + q.beta * (self.ft.p_up_c[g] - mid)
        if not (q.p_lo <= fair <= q.p_hi):
            return None, None
        sig = self.ft.dpdd_c[g] * self.ft.vol[g] * math.sqrt(q.horizon_s)
        d = max(q.d_near, q.k_vol * sig)
        r = fair - q.skew_c * mv.inv
        lo, hi = d - q.tol_in, d + (q.n_levels - 1) * q.step + q.tol_out
        bids = self._side(+1, r, d, lo, hi, mv.live_bids, mv.best_ask)
        asks = self._side(-1, r, d, lo, hi, mv.live_asks, mv.best_bid)
        return bids, asks

    def _side(
        self,
        side: int,
        r: float,
        d: float,
        lo: float,
        hi: float,
        live: tuple[int, ...],
        opp: int,
    ):
        q = self.q
        ok = lambda px: (px <= opp - 1) if side > 0 else (px >= opp + 1)
        keep = [
            px
            for px in live
            if lo <= side * (r - px) <= hi and ok(px) and 1 <= px <= 99
        ]
        out = sorted(set(keep), key=lambda px: side * (r - px))[: q.n_levels]
        k = 0
        while len(out) < q.n_levels and k < q.n_levels + 4:
            raw = r - side * (d + k * q.step)
            px = math.floor(raw + 1e-9) if side > 0 else math.ceil(raw - 1e-9)
            px = min(px, opp - 1) if side > 0 else max(px, opp + 1)
            if 1 <= px <= 99 and px not in out and lo - 1 <= side * (r - px):
                out.append(px)
            k += 1
        return [(px, q.size) for px in out]
