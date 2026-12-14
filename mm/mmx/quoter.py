"""Quoting policy: anchored fair, inventory skew, volatility-scaled half-spread, penny cap.

fair (cents) = book mid (or size-weighted microprice) + beta * (model - mid)
reservation  = fair - skew_c * inventory
half-spread  = max(h_min_c, k_vol * sigma_p), sigma_p = model's 1-sigma price move over
               horizon_s (cents), from dP/dD * index vol * sqrt(horizon)
bid = floor(reservation - half), ask = ceil(reservation + half), then
  never cross (bid <= best_ask - 1, ask >= best_bid + 1) and never improve the book by more
  than `improve` ticks (bid <= best_bid + improve, ask >= best_ask - improve).
No quotes when time to end < stop_s, fair outside [p_lo, p_hi], or within jump_hold_ms of a
spot move larger than jump_usd over the last second.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .sim import MarketView, Quote

NS = 1_000_000_000


@dataclass(frozen=True)
class QuoteParams:
    anchor: str = "mid"  # "mid" | "micro"
    beta: float = 0.0  # weight on model - anchor
    h_min_c: float = 1.0
    k_vol: float = 1.0
    horizon_s: float = 2.0
    skew_c: float = 0.05  # cents per contract of inventory
    size: float = 10.0
    stop_s: float = 30.0
    start_s: float = 0.0  # no quotes in the first start_s seconds of the window
    p_lo: float = 10.0
    p_hi: float = 90.0
    jump_usd: float = 1e9
    jump_hold_ms: float = 1000.0
    improve: int = 1  # max ticks inside the best: 1 = penny, 0 = join, -1 = one behind
    min_spread_c: int = 0  # only quote when the book spread is at least this wide


@dataclass
class FairTrack:
    """Precomputed model path on a grid, read causally (latest grid point <= t)."""

    grid_ns: np.ndarray
    p_up_c: np.ndarray
    dpdd_c: np.ndarray  # cents per $ of index move
    vol: np.ndarray  # $/sqrt(s)
    spot_jump: np.ndarray  # |spot change| over the last second, $

    def at(self, t: int) -> int:
        return int(np.searchsorted(self.grid_ns, t, side="right")) - 1


class Quoter:
    def __init__(self, q: QuoteParams, ft: FairTrack, start: int, end: int) -> None:
        self.q = q
        self.ft = ft
        self.start = start
        self.end = end
        self.hold_until = -1

    def decide(self, mv: MarketView) -> tuple[Quote, Quote]:
        q = self.q
        tte = self.end - mv.t / NS
        if tte < q.stop_s or mv.t / NS - self.start < q.start_s:
            return None, None
        if mv.best_bid <= 0 or mv.best_ask <= 0:
            return None, None
        if mv.best_ask - mv.best_bid < q.min_spread_c:
            return None, None
        g = self.ft.at(mv.t)
        if g < 0:
            return None, None
        if self.ft.spot_jump[g] > q.jump_usd:
            self.hold_until = mv.t + int(q.jump_hold_ms * 1e6)
        if mv.t < self.hold_until:
            return None, None
        mid = 0.5 * (mv.best_bid + mv.best_ask)
        if q.anchor == "micro" and mv.bid_qty + mv.ask_qty > 0:
            anchor = (mv.best_bid * mv.ask_qty + mv.best_ask * mv.bid_qty) / (
                mv.bid_qty + mv.ask_qty
            )
        else:
            anchor = mid
        fair = anchor + q.beta * (self.ft.p_up_c[g] - anchor)
        if not (q.p_lo <= fair <= q.p_hi):
            return None, None
        sig = self.ft.dpdd_c[g] * self.ft.vol[g] * math.sqrt(q.horizon_s)
        half = max(q.h_min_c, q.k_vol * sig)
        r = fair - q.skew_c * mv.inv
        bid = math.floor(r - half + 1e-9)
        ask = math.ceil(r + half - 1e-9)
        bid = min(bid, mv.best_ask - 1)
        ask = max(ask, mv.best_bid + 1)
        bid = min(bid, mv.best_bid + q.improve)
        ask = max(ask, mv.best_ask - q.improve)
        wb = (bid, q.size) if 1 <= bid <= 99 else None
        wa = (ask, q.size) if 1 <= ask <= 99 else None
        return wb, wa
