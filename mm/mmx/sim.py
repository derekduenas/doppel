"""Exchange simulator for one window: our post-only orders against the recorded book and prints.

Assumptions (all pessimistic unless stated):
* Our orders are tiny and do not change the recorded book or prints (no market impact).
* An order reaches the exchange `latency_ms` after the decision; a cancel takes effect the
  same latency later. Until then the order can still fill.
* Post-only: an order that would cross the latest book at arrival is rejected.
* Queue: we join behind everything displayed at our price on arrival. Queue ahead shrinks only
  by prints at our price, and is capped by the displayed size (people ahead must have left).
* Fills: a print at our price fills us with what exceeds the queue ahead; a print through our
  price (a seller below our bid, a buyer above our ask) fills all our remaining size; a book
  snapshot whose opposite best crosses our price fills all our remaining size (the book ran
  through us, printed or not).
* If the book feed is silent for `stale_ms`, we cancel everything (a standard kill on stale data).
* Settlement pays 100 cents per YES contract if Up. Maker fee per contract is a parameter.
All times are receive times (tw, ns) of the recorded feed; nothing reads ahead of the event time.

Venue-time mode (`SimParams.venue_time`): a book snapshot takes effect for matching at the
venue's own time for it (receive time minus its measured lag, capped), and the strategy sees it
later, either when we actually received it or `view_ms` after venue time (a hypothetical faster
feed). Without this mode a book change is matched when we receive it, about 50 ms after it
happened, which gives every cancel 50 ms it did not have.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

from .data import Window

NS = 1_000_000_000
BUY, SELL = 1, -1


@dataclass
class SimParams:
    latency_ms: float = 100.0
    stale_ms: float = 1500.0
    maker_fee_c: float = 0.0  # cents per contract
    max_inv: int = 200  # absolute contracts; orders that could exceed it are clipped
    queue_frac: float = 1.0  # share of the size shown at our price that is ahead of us when
    # we join: 1.0 = back of the queue (default), 0.0 = always first (upper bound, research only)
    venue_time: bool = False  # match book changes at venue time, not at our receive time
    view_ms: float | None = None  # venue_time only: None = seen when received; else seen this
    # long after venue time (hypothetical feed; research only)
    venue_lag_cap_ms: float = 100.0  # venue_time only: a snapshot is never matched earlier than
    # this before its receipt (a stale transactTime on an unchanged book is not a late message)
    cross_needs_print: bool = (
        False  # stress only: a cross fills us only if a hitting print at or
    )
    # through our price occurs within 1 s either side (reads 1 s ahead, so never a policy input)


@dataclass
class Order:
    oid: int
    side: int
    px: int
    size: float
    t_arrive: int
    remaining: float = 0.0
    queue: float = 0.0
    live: bool = False
    t_cancel: int | None = None  # cancel effective time
    dead: bool = False


@dataclass
class Fill:
    t: int
    side: int
    px: int
    qty: float
    source: str  # "print_at" | "print_through" | "cross"
    oid: int


@dataclass
class MarketView:
    """What the strategy sees at a decision time."""

    t: int
    best_bid: int  # 0 if empty
    best_ask: int  # 0 if empty (100 means none either)
    bid_qty: float
    ask_qty: float
    inv: float
    live_bid: int | None  # px of our first working bid (incl. pending), None if none
    live_ask: int | None
    live_bids: tuple[int, ...] = ()  # all working bid prices
    live_asks: tuple[int, ...] = ()
    book_t: int = 0  # receive time of the latest book snapshot


Quote = tuple[int, float] | list[tuple[int, float]] | None


class Strategy(Protocol):
    def decide(self, mv: MarketView) -> tuple[Quote, Quote]:
        """Desired bids and asks: each a (px, size), a list of them, or None for no quote.

        Working orders whose price is still wanted are kept (and keep their queue place); the
        rest are cancelled; wanted prices without an order get a new one."""
        ...


@dataclass
class WindowResult:
    slug: str
    fills: list[Fill] = field(default_factory=list)
    inv: float = 0.0
    cash_c: float = 0.0  # cents
    settle_c: int = 0
    n_orders: int = 0
    n_rejects: int = 0
    n_cancels: int = 0

    @property
    def pnl_c(self) -> float:
        return self.cash_c + self.inv * self.settle_c

    @property
    def volume(self) -> float:
        return sum(f.qty for f in self.fills)


def _level_qty(px_row: np.ndarray, qty_row: np.ndarray, px: int) -> float:
    hit = np.nonzero(px_row == px)[0]
    return float(qty_row[hit[0]]) if len(hit) else 0.0


def _printed(tr, t: int, side: int, px: int) -> bool:
    m = (tr.tw >= t - NS) & (tr.tw <= t + NS)
    if side == BUY:
        return bool(np.any(m & ~tr.taker_buy & (tr.px <= px)))
    return bool(np.any(m & tr.taker_buy & (tr.px >= px)))


def run_window(
    w: Window,
    strat: Strategy,
    p: SimParams,
    settle_c: int,
    t_from: int,
    t_to: int,
    decision_grid_ms: float = 100.0,
    extra_ticks: np.ndarray | None = None,
) -> WindowResult:
    """Simulate quoting from t_from to t_to (ns). Settlement value settle_c in {0, 100}."""
    res = WindowResult(w.slug, settle_c=settle_c)
    b, tr = w.book, w.trades
    lat = int(p.latency_ms * 1e6)
    # merged event stream: (t, kind, index); kind 0 = book takes effect, 1 = trade,
    # 2 = book seen by the strategy (venue-time mode only), 3 = decision tick
    tt_lag = b.tt_lag_ms
    split = p.venue_time and tt_lag is not None and len(b.tw) > 0
    if split and tt_lag is not None:
        lag_ms = np.clip(-np.nan_to_num(tt_lag, nan=0.0), 0.0, p.venue_lag_cap_ms)
        b_match = np.maximum.accumulate(b.tw - (lag_ms * 1e6).astype(np.int64))
        b_view = (
            b.tw
            if p.view_ms is None
            else np.maximum.accumulate(b_match + int(p.view_ms * 1e6))
        )
    else:
        b_match = b_view = b.tw
    bi = np.nonzero((b.tw >= t_from - 5 * NS) & (b.tw < t_to + 5 * NS))[0]
    # prints are placed at their execution time min(tradeTime, receive): PM US delivers some prints
    # seconds late (p99 > 100 s), and a late print must not fill a quote placed after the trade
    tex = np.minimum(tr.tt, tr.tw)
    ti = np.nonzero((tex >= t_from) & (tex < t_to + 5 * NS))[0]
    grid = np.arange(t_from, t_to, int(decision_grid_ms * 1e6))
    if (
        extra_ticks is not None
    ):  # e.g. lead-feed updates, so a strategy can react between grid ticks
        xt = extra_ticks[(extra_ticks >= t_from) & (extra_ticks < t_to)]
        grid = np.concatenate([grid, xt.astype(np.int64)])
    vi = bi if split else bi[:0]
    ev_t = np.concatenate([b_match[bi], tex[ti], b_view[vi], grid])
    ev_k = np.concatenate(
        [
            np.zeros(len(bi), int),
            np.ones(len(ti), int),
            np.full(len(vi), 2),
            np.full(len(grid), 3),
        ]
    )
    ev_i = np.concatenate([bi, ti, vi, np.zeros(len(grid), int)])
    order = np.lexsort((ev_k, ev_t))
    orders: list[Order] = []
    next_id = 0
    cur = -1  # index of the latest book snapshot in effect at the venue
    vcur = -1  # index of the latest book snapshot the strategy has seen
    last_book_t = -(10**18)
    inv = 0.0

    def fill(o: Order, q: float, t: int, src: str) -> None:
        nonlocal inv
        q = min(q, o.remaining)
        if q <= 1e-9:
            return
        o.remaining -= q
        inv += o.side * q
        res.cash_c -= o.side * q * o.px + q * p.maker_fee_c
        res.fills.append(Fill(t, o.side, o.px, q, src, o.oid))
        if o.remaining <= 1e-9:
            o.dead = True

    def activate(t: int) -> None:
        """Process arrivals and cancels with effective time <= t."""
        for o in orders:
            if o.dead:
                continue
            if o.t_cancel is not None and o.t_cancel <= t:
                o.dead = True
                continue
            if not o.live and o.t_arrive <= t:
                bb = int(b.bid_px[cur, 0]) if cur >= 0 else 0
                ba = int(b.ask_px[cur, 0]) if cur >= 0 else 0
                if (o.side == BUY and ba > 0 and o.px >= ba) or (
                    o.side == SELL and bb > 0 and o.px <= bb
                ):
                    o.dead = True
                    res.n_rejects += 1
                    continue
                o.live = True
                if cur >= 0:
                    o.queue = p.queue_frac * (
                        _level_qty(b.bid_px[cur], b.bid_qty[cur], o.px)
                        if o.side == BUY
                        else _level_qty(b.ask_px[cur], b.ask_qty[cur], o.px)
                    )

    def working_all(side: int) -> list[Order]:
        return [
            o for o in orders if not o.dead and o.side == side and o.t_cancel is None
        ]

    def working(side: int) -> Order | None:
        w_ = working_all(side)
        return w_[0] if w_ else None

    def cancel(o: Order, t: int) -> None:
        if o.t_cancel is None:
            o.t_cancel = t + lat
            res.n_cancels += 1

    for k in order:
        t = int(ev_t[k])
        kind = int(ev_k[k])
        activate(t)
        if kind == 0:
            cur = int(ev_i[k])
            if not split:
                vcur = cur
                last_book_t = t
            bb, ba = int(b.bid_px[cur, 0]), int(b.ask_px[cur, 0])
            for o in orders:
                if o.dead or not o.live:
                    continue
                if o.side == BUY:
                    if ba > 0 and ba <= o.px:
                        if p.cross_needs_print and not _printed(tr, t, BUY, o.px):
                            o.dead = True  # assume the order was never there to be hit
                            continue
                        fill(o, o.remaining, t, "cross")
                    else:
                        o.queue = min(
                            o.queue, _level_qty(b.bid_px[cur], b.bid_qty[cur], o.px)
                        )
                else:
                    if bb > 0 and bb >= o.px:
                        if p.cross_needs_print and not _printed(tr, t, SELL, o.px):
                            o.dead = True
                            continue
                        fill(o, o.remaining, t, "cross")
                    else:
                        o.queue = min(
                            o.queue, _level_qty(b.ask_px[cur], b.ask_qty[cur], o.px)
                        )
            continue
        if kind == 1:
            j = int(ev_i[k])
            px, q, tb = int(tr.px[j]), float(tr.qty[j]), bool(tr.taker_buy[j])
            for o in orders:
                if o.dead or not o.live:
                    continue
                if o.side == BUY and not tb:
                    if px < o.px:
                        fill(o, o.remaining, t, "print_through")
                    elif px == o.px:
                        take = q - o.queue
                        o.queue = max(0.0, o.queue - q)
                        if take > 0:
                            fill(o, take, t, "print_at")
                elif o.side == SELL and tb:
                    if px > o.px:
                        fill(o, o.remaining, t, "print_through")
                    elif px == o.px:
                        take = q - o.queue
                        o.queue = max(0.0, o.queue - q)
                        if take > 0:
                            fill(o, take, t, "print_at")
            continue
        if kind == 2:
            vcur = int(ev_i[k])
            last_book_t = t
            continue
        # decision tick
        if t >= t_to:
            continue
        stale = (t - last_book_t) > p.stale_ms * 1e6 or vcur < 0
        wbs, was = working_all(BUY), working_all(SELL)
        if stale:
            for o in wbs + was:
                cancel(o, t)
            continue
        mv = MarketView(
            t=t,
            best_bid=int(b.bid_px[vcur, 0]),
            best_ask=int(b.ask_px[vcur, 0]),
            bid_qty=float(b.bid_qty[vcur, 0]),
            ask_qty=float(b.ask_qty[vcur, 0]),
            inv=inv,
            live_bid=wbs[0].px if wbs else None,
            live_ask=was[0].px if was else None,
            live_bids=tuple(o.px for o in wbs),
            live_asks=tuple(o.px for o in was),
            book_t=last_book_t,
        )
        want_b, want_a = strat.decide(mv)
        for side, want, wos in ((BUY, want_b, wbs), (SELL, want_a, was)):
            wl = (
                []
                if want is None
                else ([want] if isinstance(want, tuple) else list(want))
            )
            wanted = {int(px): sz for px, sz in wl if 1 <= px <= 99}
            kept: list[Order] = []
            for o in wos:
                if o.px in wanted:
                    kept.append(o)
                else:
                    cancel(o, t)
            room = p.max_inv - side * inv - sum(o.remaining for o in kept)
            have = {o.px for o in kept}
            for px, sz in wanted.items():
                if px in have:
                    continue
                sz = math.floor(min(sz, max(0.0, room)))
                if sz <= 0:
                    continue
                room -= sz
                o = Order(next_id, side, px, float(sz), t + lat, remaining=float(sz))
                next_id += 1
                orders.append(o)
                res.n_orders += 1
        if len(orders) > 64:
            orders = [o for o in orders if not o.dead]
    res.inv = inv
    return res
