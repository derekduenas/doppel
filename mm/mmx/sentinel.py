"""Sentinel: a book-anchored maker that watches a faster feed.

Fair = book mid + lead_beta * dP/dD * (lead move since the latest PM book snapshot), where
dP/dD (cents per $ of index) comes from the model track and the lead feed is the Binance BTC
perp as received at the recorder. Only lead *changes* are used (its level carries a basis).

Guard: if the lead moved more than guard_usd over the last guard_ms, the side that would be
picked off is pulled for hold_ms (up-move: asks; down-move: bids). Quotes sit h_c from fair,
never through the opposite best, at most `improve` ticks inside the own best, skewed by
inventory. No quotes near the end of the window, outside [p_lo, p_hi], or with a stale lead.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .quoter import FairTrack
from .sim import MarketView, Quote
from .tape import NS


@dataclass(frozen=True)
class SentinelParams:
    h_c: float = 2.0
    lead_beta: float = 1.0
    guard_usd: float = 1e9
    guard_ms: float = 300.0
    hold_ms: float = 500.0
    skew_c: float = 0.1
    size: float = 10.0
    stop_s: float = 30.0
    start_s: float = 0.0
    p_lo: float = 10.0
    p_hi: float = 90.0
    improve: int = 0
    min_spread_c: int = 0
    lead_stale_ms: float = 2000.0


class LeadFeed:
    """Last lead price known at time t (by receive time).

    Price lookups and decision ticks use price changes only; staleness uses every print, so a
    feed trading at a flat price is not mistaken for a dead one."""

    def __init__(self, tw: np.ndarray, px: np.ndarray) -> None:
        o = np.argsort(tw, kind="stable")
        tw, px = tw[o].astype(np.int64), px[o]
        keep = np.ones(len(px), bool)
        keep[1:] = px[1:] != px[:-1]
        self.tw = tw[keep]
        self.px = px[keep]
        self.tw_all = tw

    def at(self, t: int) -> tuple[float, int]:
        """(price, receive time of the latest print) as of t; (nan, -1) if none."""
        i = int(np.searchsorted(self.tw, t, side="right")) - 1
        if i < 0:
            return math.nan, -1
        j = int(np.searchsorted(self.tw_all, t, side="right")) - 1
        return float(self.px[i]), int(self.tw_all[j])

    def ticks(self, t0: int, t1: int) -> np.ndarray:
        a, b = np.searchsorted(self.tw, [t0, t1])
        return self.tw[a:b]


class Sentinel:
    def __init__(
        self, q: SentinelParams, ft: FairTrack, lead: LeadFeed, start: int, end: int
    ) -> None:
        self.q, self.ft, self.lead = q, ft, lead
        self.start, self.end = start, end
        self.pull_bid_until = -1
        self.pull_ask_until = -1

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
        lp, ltw = self.lead.at(mv.t)
        if ltw < 0 or mv.t - ltw > q.lead_stale_ms * 1e6:
            return None, None
        lb, _ = self.lead.at(mv.book_t)
        lg, _ = self.lead.at(mv.t - int(q.guard_ms * 1e6))
        move = lp - lg if math.isfinite(lg) else 0.0
        if move > q.guard_usd:
            self.pull_ask_until = mv.t + int(q.hold_ms * 1e6)
        elif move < -q.guard_usd:
            self.pull_bid_until = mv.t + int(q.hold_ms * 1e6)
        mid = 0.5 * (mv.best_bid + mv.best_ask)
        shift = (lp - lb) if math.isfinite(lb) else 0.0
        fair = mid + q.lead_beta * self.ft.dpdd_c[g] * shift
        if not (q.p_lo <= fair <= q.p_hi):
            return None, None
        r = fair - q.skew_c * mv.inv
        bid = math.floor(r - q.h_c + 1e-9)
        ask = math.ceil(r + q.h_c - 1e-9)
        bid = min(bid, mv.best_ask - 1, mv.best_bid + q.improve)
        ask = max(ask, mv.best_bid + 1, mv.best_ask - q.improve)
        wb = (bid, q.size) if 1 <= bid <= 99 and mv.t >= self.pull_bid_until else None
        wa = (ask, q.size) if 1 <= ask <= 99 and mv.t >= self.pull_ask_until else None
        return wb, wa
