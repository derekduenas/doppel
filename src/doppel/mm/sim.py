"""Event-driven quoting on the frozen PM US maker fill model, and a window runner.

``MMWindowSim`` subclasses ``twin.engine.WindowSim`` and changes only when and where quotes are placed.
Fills, queue, latency, post-only rejects, adverse book-cross fills, fees and accounting are the parent's.
Decisions run on every whole second and on every received spot trade that changes the spot price. Each
decision uses only data received by its time: spot by receive time, BRTI by receive time, the book as of
that time.
"""

from __future__ import annotations

import bisect
import heapq
from pathlib import Path
from typing import Callable, Iterable

import numpy as np
import orjson

from ..strategy.genome import Costs, Exit, FairModel, Genome, KillRule, MakerRule, Risk, Source, Universe
from ..tape.segment import read_segment
from ..twin.engine import (EPS, MIN_QTY, NS, P_BOOK, P_DECIDE, P_GAP, P_TRADE, UNIDENTIFIED, Quote,
                           SimConfig, WindowSim, exclusion, floor2, window_head)
from ..twin.features import RefStore
from ..twin.tape import WindowTape, hour_path, iter_windows
from .nowcast import nowcast
from .quoter import QuoteParams, quotes


class Spot:
    """Spot trades by OUR receive time; ``at(t)`` is the last price received at or before t (ns)."""

    def __init__(self, tw: np.ndarray, px: np.ndarray):
        order = np.argsort(tw, kind="stable")
        self.tw, self.px = tw[order], px[order]

    def at(self, t: int) -> float | None:
        i = bisect.bisect_right(self.tw, t) - 1
        return float(self.px[i]) if i >= 0 else None

    def between(self, lo: int, hi: int) -> tuple[np.ndarray, np.ndarray]:
        a, b = bisect.bisect_left(self.tw, lo), bisect.bisect_left(self.tw, hi)
        return self.tw[a:b], self.px[a:b]


def load_coinbase_btc(root: Path, t_from: int, t_to: int) -> Spot:
    """BTC-USD trade prices from ``spot_coinbase`` for [t_from, t_to) plus one hour before."""
    tw: list[int] = []
    px: list[float] = []
    for hour in range((t_from - 3600) // 3600 * 3600, t_to, 3600):
        p = hour_path(Path(root), "spot_coinbase", hour)
        if not p.exists():
            continue
        for r in read_segment(p, verify=True):
            raw = r.get("raw") or ""
            if '"BTC-USD"' not in raw or '"match"' not in raw:
                continue
            m = orjson.loads(raw)
            if m.get("type") == "match" and m.get("product_id") == "BTC-USD":
                tw.append(int(r["tw"]))
                px.append(float(m["price"]))
    return Spot(np.array(tw, dtype=np.int64), np.array(px, dtype=float))


def genome_for(prm: QuoteParams, horizons: tuple[str, ...], max_inventory: float, max_notional: float,
               max_loss_per_day: float, max_open_windows: int) -> Genome:
    """The parent engine reads risk, costs and the fair window from a genome. The maker block is unused."""
    return Genome(name="mm-v1", universe=Universe(venue="pmus", assets=("btc",), horizons=horizons),
                  mode="maker", source=Source(kind="manual"), fair=FairModel(),
                  maker=MakerRule(size=prm.size), exit=Exit(hold_to_settlement=True, flatten_tte_s=None),
                  risk=Risk(max_inventory=max_inventory, max_notional_per_window=max_notional,
                            max_loss_per_day=max_loss_per_day, max_open_windows=max_open_windows),
                  costs=Costs(), kill=KillRule())


class MMWindowSim(WindowSim):
    def __init__(self, g: Genome, wt: WindowTape, ref, cfg: SimConfig, prm: QuoteParams, spot: Spot,
                 can_open: Callable[[int], bool] | None = None, stood_down: bool = False):
        super().__init__(g, wt, ref, cfg, can_open=can_open, stood_down=stood_down)
        self.prm, self.spot = prm, spot
        self.last_sched = {"bid": -10**19, "ask": -10**19}
        self.last_spot: float | None = None
        self.mm_stats = {"decisions": 0, "no_fair": 0, "spot_decisions": 0}

    def run(self) -> dict:
        data: list = []
        for t in self.wt.gaps:
            data.append((t, P_GAP, len(data), "gap", None))
        for b in self.wt.books:
            data.append((b.tw, P_BOOK, len(data), "book", b))
        for tr in self.wt.trades:
            if self.cfg.skip_unidentified and (tr.id or "").startswith(UNIDENTIFIED):
                continue
            te = tr.tw if tr.t_exch is None else min(tr.tw, tr.t_exch + self.cfg.latency_ns)
            data.append((te, P_TRADE, len(data), "trade", tr))
        stw, spx = self.spot.between(self.S * NS, self.E * NS)
        last = None
        for t, p in zip(stw.tolist(), spx.tolist()):
            if p != last:
                data.append((t, P_DECIDE, len(data), "spot", None))
                last = p
        data.sort(key=lambda e: (e[0], e[1], e[2]))
        for d in range(self.S, self.E):
            self._push(d * NS, P_DECIDE, "decide", d)
        i = 0
        while i < len(data) or self._heap:
            if self._heap and (i >= len(data) or self._heap[0][:2] < data[i][:2]):
                t, _, _, kind, payload = heapq.heappop(self._heap)
            else:
                t, _, _, kind, payload = data[i]
                i += 1
            if kind == "book":
                self._on_book(payload)
            elif kind == "gap":
                self.book_ok = False
            elif kind == "trade":
                self._on_trade(t, payload)
            elif kind == "decide":
                self.decisions += 1
                self._mm(t)
            elif kind == "spot":
                self.mm_stats["spot_decisions"] += 1
                self._mm(t)
            elif kind == "quote":
                self._on_quote_land(t, payload)
        for side in ("bid", "ask"):
            q = self.live[side]
            if q is not None and q.dead_ns is None:
                q.dead_ns = self.E_ns
        res = self._result()
        res["mm"] = dict(self.mm_stats)
        return res

    def fair_at(self, t: int):
        r = self.ref
        if r.raw is None or r.rcv is None:
            return None
        opening = self.feats.opening(t // NS)
        if opening is None:
            return None

        def spot_ref(s: int) -> float | None:
            return self.spot.at(min((s + 1) * NS, t))
        return nowcast(r.raw, r.rcv, r.raw_t0, opening, t / NS, r.end, self.spot.at(t), spot_ref,
                       self.cfg.fair_lag_s, self.g.fair.vol_window_s)

    def _mm(self, t: int) -> None:
        if self.stood_down or t >= self.E_ns:
            return
        self.mm_stats["decisions"] += 1
        book = self.valid_book(t)
        f = self.fair_at(t)
        want: tuple[int | None, int | None]
        if f is None:
            self.mm_stats["no_fair"] += 1
            want = (None, None)
        elif self.inv == 0 and not self.can_open(t):
            want = (None, None)
        elif book is None:
            want = (None, None)
        else:
            want = quotes(f.p, f.dp_dusd * f.sigma1_usd, self.inv, (self.E_ns - t) / NS,
                          book.best_bid, book.best_ask, self.prm)
        ref_c = 100.0 * f.p if f is not None else float("nan")
        throttle = self.prm.min_requote_ms * 1_000_000
        for side, w in (("bid", want[0]), ("ask", want[1])):
            working = self._working(side)
            if w is None:
                if working is not None:
                    self._schedule_quote(side, None, t)
                    self.last_sched[side] = t
                continue
            price = w / 100.0
            size = floor2(min(self.prm.size, self._room("buy" if side == "bid" else "sell", price, self.inv)))
            if size < MIN_QTY:
                if working is not None:
                    self._schedule_quote(side, None, t)
                    self.last_sched[side] = t
                continue
            if working is not None and abs(working.price - price) < EPS and abs(working.size - size) < EPS:
                continue
            if t - self.last_sched[side] < throttle:
                continue
            self._schedule_quote(side, Quote(side=side, price=price, size=size, decided_ns=t, ref_c=ref_c,
                                             inv_at=self.inv, remaining=size), t)
            self.last_sched[side] = t


def run_mm(root: Path, prm: QuoteParams, t_from: int, t_to: int, cfg: SimConfig = SimConfig(),
           horizons: tuple[str, ...] = ("5m", "15m"), max_inventory: float = 60.0, max_notional: float = 60.0,
           max_loss_per_day: float = 1e9, max_open_windows: int = 2, spot: Spot | None = None,
           windows: Iterable[WindowTape] | None = None) -> list[dict]:
    """Simulate every window in [t_from, t_to] in start order with the parent's cross-window risk rules."""
    g = genome_for(prm, horizons, max_inventory, max_notional, max_loss_per_day, max_open_windows)
    store = RefStore(root)
    store.load_boundaries("btc", t_from - 1, t_to)
    spot = spot or load_coinbase_btc(root, t_from, t_to)
    out: list[dict] = []
    settled: list[tuple[int, float]] = []
    spans: list[tuple[int, int]] = []
    wins = windows if windows is not None else iter_windows(root, ("btc",), horizons, t_from, t_to, cfg.depth_levels)
    for wt in wins:
        ref = store.window_ref("btc", wt.start, wt.end, g.fair.vol_window_s)
        why = exclusion(g, wt, ref, cfg.min_trade_coverage, cfg.max_inferred_share, cfg.max_unidentified_share)
        if why is not None:
            out.append({**window_head(wt, ref, cfg.fair_lag_s, cfg.opening), "eligible": False, "excluded": why})
            continue
        day = wt.start // 86400
        settled = [(e, n) for e, n in settled if (e - 1) // 86400 >= day]
        spans = [(a, b) for a, b in spans if b > wt.start * NS]
        realized = sum(n for e, n in settled if e <= wt.start and (e - 1) // 86400 == day)
        stood_down = realized <= -max_loss_per_day + 1e-12

        def can_open(t: int, sp=tuple(spans)) -> bool:
            return sum(1 for a, b in sp if a <= t < b) < max_open_windows

        res = MMWindowSim(g, wt, ref, cfg, prm, spot, can_open=can_open, stood_down=stood_down).run()
        out.append(res)
        settled.append((wt.end, res["net_usd"]))
        if res["first_fill_ns"] is not None:
            spans.append((res["first_fill_ns"], wt.end * NS))
    return out
