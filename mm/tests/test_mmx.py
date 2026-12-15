"""Offline tests for mmx: settlement rule, simulator fills, quoter bounds, causality."""

from __future__ import annotations

import numpy as np
from mmx.data import (
    Book,
    Trades,
    Window,
    settle_from_index,
    strike_from_index,
    window_bounds,
)
from mmx.extract import K, cents, iso_ns
from mmx.fair import FairParams, IndexKnowledge, SpotClock, fair_path
from mmx.quoter import FairTrack, QuoteParams, Quoter
from mmx.sim import BUY, SELL, MarketView, SimParams, run_window

NS = 1_000_000_000
S0 = 1_795_662_000


def mk_book(rows: list[tuple[float, int, float, int, float]]) -> Book:
    """rows: (t_s, best_bid, bid_qty, best_ask, ask_qty) -> one-level book."""
    n = len(rows)
    bp = np.zeros((n, K), np.int64)
    bq = np.zeros((n, K))
    ap = np.zeros((n, K), np.int64)
    aq = np.zeros((n, K))
    for i, (_, b, bqty, a, aqty) in enumerate(rows):
        bp[i, 0], bq[i, 0], ap[i, 0], aq[i, 0] = b, bqty, a, aqty
    tw = np.array([int(r[0] * NS) for r in rows], np.int64)
    return Book(tw, bp, bq, ap, aq, np.ones(n, bool))


def mk_trades(rows: list[tuple[float, int, float, bool]]) -> Trades:
    tw = np.array([int(r[0] * NS) for r in rows], np.int64)
    return Trades(
        tw,
        tw.copy(),
        np.array([r[1] for r in rows], np.int64),
        np.array([r[2] for r in rows], float),
        np.array([r[3] for r in rows], bool),
    )


class Fixed:
    """Strategy that always wants the same quotes."""

    def __init__(self, bid=None, ask=None):
        self.bid, self.ask = bid, ask
        self.seen: list[int] = []

    def decide(self, mv: MarketView):
        self.seen.append(mv.t)
        return self.bid, self.ask


def win(book: Book, trades: Trades) -> Window:
    return Window(
        "cpc-btc-updown-5m-2026-11-26-0300z", S0, S0 + 300, book, trades, None
    )


def run(book, trades, strat, lat=100.0, t_to=S0 + 20):
    return run_window(
        win(book, trades),
        strat,
        SimParams(latency_ms=lat, stale_ms=5000),
        100,
        S0 * NS,
        t_to * NS,
        100.0,
    )


def test_parsers() -> None:
    assert cents("0.5700") == 57
    assert iso_ns("2026-11-26T03:10:01.335242579Z") % NS == 335242579
    assert window_bounds("cpc-btc-updown-15m-2026-11-26-0300z") == (S0, S0 + 900)


def test_settlement_uses_60s_averages() -> None:
    br = {t: 100.0 for t in range(S0 - 60, S0)}
    br.update({t: 100.0 for t in range(S0 + 240, S0 + 300)})
    assert strike_from_index(br, S0) == 100.0
    assert settle_from_index(br, S0, S0 + 300) == 100  # tie settles Up
    br[S0 + 299] = 99.0
    assert settle_from_index(br, S0, S0 + 300) == 0
    br[S0 - 1] = (
        0.0  # a low last opening second must not flip it on its own if averages say so
    )
    assert settle_from_index(br, S0, S0 + 300) == 100
    del br[S0 + 250]
    assert settle_from_index(br, S0, S0 + 300) is None


def test_queue_then_print_at_fills_excess_only() -> None:
    book = mk_book([(S0 - 1, 40, 30.0, 45, 10.0), (S0 + 5, 40, 30.0, 45, 10.0)])
    trades = mk_trades([(S0 + 2, 40, 25.0, False), (S0 + 3, 40, 10.0, False)])
    r = run(book, trades, Fixed(bid=(40, 10.0)))
    # 30 ahead: first print eats 25 (5 left ahead), second 10 -> 5 to us
    assert [(f.qty, f.source) for f in r.fills] == [(5.0, "print_at")]
    assert r.inv == 5.0


def test_print_through_fills_all_and_buy_prints_do_not_hit_bids() -> None:
    book = mk_book([(S0 - 1, 40, 30.0, 45, 10.0)])
    trades = mk_trades([(S0 + 2, 39, 1.0, True), (S0 + 3, 39, 1.0, False)])
    r = run(book, trades, Fixed(bid=(40, 10.0)), t_to=S0 + 4)
    assert [(f.t, f.qty, f.source) for f in r.fills] == [
        ((S0 + 3) * NS, 10.0, "print_through")
    ]


def test_cross_fill_and_post_only_reject() -> None:
    book = mk_book([(S0 - 1, 40, 30.0, 45, 10.0), (S0 + 2, 38, 5.0, 40, 7.0)])
    r = run(book, mk_trades([]), Fixed(bid=(40, 10.0)), t_to=S0 + 3)
    assert r.fills[0].source == "cross" and r.fills[0].qty == 10.0
    # a bid at 45 against an ask at 45 is rejected on arrival
    r2 = run(
        mk_book([(S0 - 1, 40, 30.0, 45, 10.0)]),
        mk_trades([]),
        Fixed(bid=(45, 10.0)),
        t_to=S0 + 1,
    )
    assert r2.fills == [] and r2.n_rejects >= 1


def test_latency_blocks_early_fills() -> None:
    book = mk_book([(S0 - 1, 40, 0.0, 45, 10.0)])
    trades = mk_trades([(S0 + 0.05, 39, 5.0, False), (S0 + 0.3, 39, 5.0, False)])
    r = run(book, trades, Fixed(bid=(40, 10.0)), lat=200.0, t_to=S0 + 1)
    assert len(r.fills) == 1 and r.fills[0].t == int((S0 + 0.3) * NS)


def test_settlement_pnl() -> None:
    book = mk_book([(S0 - 1, 40, 0.0, 45, 10.0)])
    trades = mk_trades([(S0 + 1, 40, 3.0, False)])
    r = run(book, trades, Fixed(bid=(40, 3.0)), t_to=S0 + 2)
    assert r.inv == 3.0 and abs(r.pnl_c - 3 * (100 - 40)) < 1e-9


def test_strategy_never_sees_future_ticks() -> None:
    book = mk_book([(S0 - 1, 40, 0.0, 45, 10.0)])
    s = Fixed()
    run(book, mk_trades([]), s, t_to=S0 + 2)
    assert s.seen == sorted(s.seen) and max(s.seen) < (S0 + 2) * NS


def test_quoter_never_crosses_and_respects_improve() -> None:
    g = np.arange(S0 * NS, (S0 + 300) * NS, NS // 10)
    ft = FairTrack(
        g,
        np.full(len(g), 80.0),
        np.full(len(g), 1.0),
        np.full(len(g), 1.0),
        np.zeros(len(g)),
    )
    q = Quoter(
        QuoteParams(beta=1.0, h_min_c=1.0, k_vol=0.0, improve=1, p_hi=95),
        ft,
        S0,
        S0 + 300,
    )
    mv = MarketView(S0 * NS + 10 * NS, 40, 45, 10.0, 10.0, 0.0, None, None)
    b, a = q.decide(mv)
    assert b is not None and a is not None
    assert (
        b[0] <= 44 and b[0] <= 41 and a[0] >= 41
    )  # never through the ask, at most a penny
    q0 = Quoter(QuoteParams(improve=0, h_min_c=0.5, k_vol=0.0), ft, S0, S0 + 300)
    b0, a0 = q0.decide(mv)
    assert b0[0] <= 40 and a0[0] >= 45


def test_fair_is_causal_and_sane() -> None:
    # flat spot at 100; index delivered with 4 s delay; strike 100 -> fair ~ 50
    secs = np.arange(S0 - 3600, S0 + 300)
    tw = (secs + 4) * NS
    idx = IndexKnowledge(tw, secs, np.full(len(secs), 100.0))
    st = np.arange((S0 - 3600) * NS, (S0 + 300) * NS, NS // 2)
    spot = SpotClock(st, st, 100.0 + 0.01 * np.sin(np.arange(len(st))), 1.0)
    g = np.array([(S0 + 10) * NS, (S0 + 200) * NS])
    fp = fair_path(S0, S0 + 300, g, spot, idx, FairParams())
    assert np.all(np.abs(fp.p_up - 0.5) < 0.05)
    # appending future index data must not change past fair values
    idx2 = IndexKnowledge(
        np.append(tw, (S0 + 400) * NS),
        np.append(secs, S0 + 250),
        np.append(np.full(len(secs), 100.0), 500.0),
    )
    fp2 = fair_path(S0, S0 + 300, g, spot, idx2, FairParams())
    assert np.allclose(fp.p_up, fp2.p_up)


def test_side_constants() -> None:
    assert BUY == 1 and SELL == -1


def test_cross_needs_print_stress() -> None:
    book = mk_book([(S0 - 1, 40, 30.0, 45, 10.0), (S0 + 2, 38, 5.0, 40, 7.0)])
    w = win(book, mk_trades([]))
    sp = SimParams(latency_ms=100.0, stale_ms=5000, cross_needs_print=True)
    r = run_window(w, Fixed(bid=(40, 10.0)), sp, 100, S0 * NS, (S0 + 3) * NS, 100.0)
    assert r.fills == []
    w2 = win(book, mk_trades([(S0 + 2.5, 40, 1.0, False)]))
    r2 = run_window(w2, Fixed(bid=(40, 10.0)), sp, 100, S0 * NS, (S0 + 3) * NS, 100.0)
    assert r2.fills and r2.fills[0].source == "cross"


def test_late_print_fills_by_execution_time() -> None:
    # print executed at S0+0.05 (before our order arrives at S0+0.1) but received at S0+3:
    # it must not fill us; the same print executed after arrival does
    book = mk_book([(S0 - 1, 40, 0.0, 45, 10.0)])
    late = Trades(
        np.array([(S0 + 3) * NS]),
        np.array([int((S0 + 0.05) * NS)]),
        np.array([39]),
        np.array([5.0]),
        np.array([False]),
    )
    r = run(book, late, Fixed(bid=(40, 10.0)), t_to=S0 + 4)
    assert r.fills == []
    ok = Trades(
        np.array([(S0 + 3) * NS]),
        np.array([int((S0 + 0.5) * NS)]),
        np.array([39]),
        np.array([5.0]),
        np.array([False]),
    )
    r2 = run(book, ok, Fixed(bid=(40, 10.0)), t_to=S0 + 4)
    assert len(r2.fills) == 1 and r2.fills[0].t == int((S0 + 0.5) * NS)


def test_ladder_keeps_queue_place_and_never_crosses() -> None:
    from mmx.ladder import Ladder, LadderParams

    g = np.arange(S0 * NS, (S0 + 300) * NS, NS // 10)
    ft = FairTrack(
        g,
        np.full(len(g), 50.0),
        np.zeros(len(g)),
        np.full(len(g), 1.0),
        np.zeros(len(g)),
    )
    lad = Ladder(
        LadderParams(d_near=2.0, n_levels=2, tol_in=0.5, tol_out=1.0), ft, S0, S0 + 300
    )
    mv = MarketView(S0 * NS + 10 * NS, 49, 51, 10.0, 10.0, 0.0, None, None)
    bids, asks = lad.decide(mv)
    assert [p for p, _ in bids] == [48, 47] and [p for p, _ in asks] == [52, 53]
    # mid moves up one tick: the 48 bid (now 2.5 from mid) is kept, not re-placed
    mv2 = MarketView(
        S0 * NS + 11 * NS, 50, 52, 10.0, 10.0, 0.0, 48, 52, (48, 47), (52, 53)
    )
    bids2, asks2 = lad.decide(mv2)
    assert 48 in [p for p, _ in bids2] and all(p >= 53 for p, _ in asks2)


def test_extract_refuses_sealed_hours():
    from mmx.extract import sealed

    assert sealed("20261203/00.dtape.zst")
    assert sealed("20261208/11.dtape.zst")
    assert sealed("20261127/05.dtape.zst")
    assert not sealed("20261202/23.dtape.zst")
    assert not sealed("20261128/03.dtape.zst")
    assert not sealed("20261126/19.dtape.zst")


def test_sentinel_pulls_only_the_side_at_risk_and_reads_lead_causally():
    from mmx.sentinel import LeadFeed, Sentinel, SentinelParams

    start, end = 1000, 1300
    grid = np.arange(start * NS, end * NS, 100_000_000)
    ft = FairTrack(
        grid,
        np.full(len(grid), 50.0),
        np.full(len(grid), 0.5),
        np.ones(len(grid)),
        np.zeros(len(grid)),
    )
    t = (start + 60) * NS
    # lead: flat at 100 until t - 50 ms, then +20 $ (and a future print that must be ignored)
    flat = np.arange(start * NS, t - 50_000_000, 100_000_000, dtype=np.int64)
    lead = LeadFeed(
        np.concatenate([flat, np.array([t - 50_000_000, t + 1], dtype=np.int64)]),
        np.concatenate([np.full(len(flat), 100.0), np.array([120.0, 500.0])]),
    )
    assert len(lead.tw) == 3  # flat prints collapse to one price change
    q = SentinelParams(
        h_c=2, lead_beta=1.0, guard_usd=10, guard_ms=300, skew_c=0, improve=5
    )
    s = Sentinel(q, ft, lead, start, end)

    def mv(tt, book_t):
        return MarketView(tt, 48, 52, 10, 10, 0.0, None, None, book_t=book_t)

    wb, wa = s.decide(mv(t, t - 200_000_000))
    assert wa is None  # up-move: asks pulled
    assert wb is not None and wb[0] == min(
        51, 48 + 5, 50 + 10 - 2
    )  # fair = 50 + 0.5*20 = 60
    # before the jump arrived nothing is pulled and fair is the mid
    s2 = Sentinel(q, ft, lead, start, end)
    wb2, wa2 = s2.decide(mv(t - 60_000_000, t - 200_000_000))
    assert wb2 == (48, 10.0) and wa2 == (52, 10.0)


def test_verified_take_counts_only_liquidity_proven_after_arrival():
    from mmx.takerule import verified_take

    ms = 1_000_000
    t = 1000 * NS

    def book(ask_rows):
        n = len(ask_rows)
        ap = np.zeros((n, K), dtype=np.int64)
        aq = np.zeros((n, K))
        for r, levels in enumerate(ask_rows):
            for c, (px, q) in enumerate(levels):
                ap[r, c], aq[r, c] = px, q
        z = np.zeros((n, K), dtype=np.int64)
        return Book(
            tw=np.array([t - 50 * ms, t + 100 * ms][:n], dtype=np.int64),
            bid_px=z, bid_qty=np.zeros((n, K)), ask_px=ap, ask_qty=aq,
            open_=np.ones(n, bool), tt_lag_ms=np.full(n, -40.0),
        )  # fmt: skip

    # decision at t on ask 50 x 100; next snapshot (venue time t+60ms): 50 is gone, 51 x 30 shown
    b = book([[(50, 100.0)], [(51, 30.0)]])
    arrive = t + 10 * ms
    tex = np.array([t + 5 * ms, t + 20 * ms, t + 30 * ms, t + 80 * ms], dtype=np.int64)
    tpx = np.array([50, 50, 50, 50])
    tq = np.array([25.0, 40.0, 7.0, 99.0])
    tb = np.array([True, True, False, True])  # third is a taker sell: not our side

    def take(**kw):
        a = {
            "jn": 1,
            "s": 1,
            "px0": 50,
            "levels": 0,
            "cap": 1000.0,
            "arrive": arrive,
            "margin_ms": 0,
            "t": t,
        }
        a.update(kw)
        return verified_take(b, tex, tpx, tq, tb, **a)

    # before arrival (25) and after the snapshot's venue time (99) do not count; 40 does
    assert take()[0] == 40.0
    assert take(cap=15.0)[0] == 15.0
    assert take(margin_ms=15)[0] == 0.0  # print at +20 ms is inside arrival + margin
    q, cost, _ = take(levels=1)
    assert q == 70.0 and cost == 40 * 50 + 30 * 51  # plus what is still shown at 51
    assert take(jn=2)[0] == 0.0  # no snapshot after arrival: nothing proven


def test_kalshi_book_top_and_ticker_end():
    from mmx.kalshi import KBook, ticker_end

    # 15:15 New York on 2026-11-26 (EST) is 20:15 UTC
    assert ticker_end("KXBTC15M-26NOV261515-15") == 1795724100
    b = KBook()
    b.snapshot({"yes_dollars_fp": [["0.4800", "10"], ["0.5000", "5"]],
                "no_dollars_fp": [["0.4700", "7"], ["0.4900", "3"]]})  # fmt: skip
    bid_px, bid_q, ask_px, ask_q = b.top()
    assert bid_px[:2] == (50.0, 48.0) and bid_q[:2] == (5.0, 10.0)
    assert ask_px[:2] == (51.0, 53.0) and ask_q[:2] == (3.0, 7.0)  # YES ask = 100 - NO bid
    b.delta({"side": "yes", "price_dollars": "0.5000", "delta_fp": "-5"})
    b.delta({"side": "no", "price_dollars": "0.4950", "delta_fp": "2"})
    bid_px, _, ask_px, ask_q = b.top()
    assert bid_px[0] == 48.0 and ask_px[0] == 50.5 and ask_q[0] == 2.0


def test_queue_frac_moves_our_place_in_the_queue() -> None:
    book = mk_book([(S0 - 1, 40, 30.0, 45, 10.0), (S0 + 5, 40, 30.0, 45, 10.0)])
    trades = mk_trades([(S0 + 2, 40, 25.0, False)])
    w = win(book, trades)

    def filled(frac: float) -> float:
        sp = SimParams(latency_ms=100.0, stale_ms=5000, queue_frac=frac)
        r = run_window(w, Fixed(bid=(40, 10.0)), sp, 100, S0 * NS, (S0 + 20) * NS, 100.0)
        return sum(f.qty for f in r.fills)

    assert filled(1.0) == 0.0  # 30 ahead, 25 traded
    assert filled(0.5) == 10.0  # 15 ahead, 25 traded -> our 10 fill
    assert filled(0.0) == 10.0


def test_queue_position_split_of_a_print():
    from mmx.queuepos import FRAC_NAMES, frac_split

    r = {
        "rank": np.array([0, 0, -1]),
        "q0": np.array([100.0, 100.0, 0.0]),
        "ahead": np.array([5.0, 90.0, 0.0]),
        "q": np.array([20.0, 30.0, 7.0]),
    }
    s = frac_split(r)
    assert FRAC_NAMES[0] == "first 10%" and FRAC_NAMES[-1] == "not shown"
    assert list(s[0]) == [5.0, 15.0, 0.0, 0.0, 0.0, 0.0]  # contracts 5-25 of 100 shown
    assert list(s[1]) == [0.0, 0.0, 0.0, 0.0, 10.0, 20.0]  # 10 inside the level, 20 beyond it
    assert list(s[2]) == [0.0, 0.0, 0.0, 0.0, 0.0, 7.0]  # price not in the book before the burst


def test_venue_time_matches_a_cross_when_it_happened_not_when_we_saw_it() -> None:
    class Until:
        """Bid 44 until `stop_s`, then nothing; records the best ask it is shown."""

        def __init__(self, stop_s: float) -> None:
            self.stop = int(stop_s * NS)
            self.asks: dict[int, int] = {}

        def decide(self, mv: MarketView):
            self.asks[mv.t] = mv.best_ask
            return ((44, 10.0) if mv.t < self.stop else None), None

    # the ask drops through our 44 bid at the venue at +4.91 s; we receive that at +5.00 s
    book = mk_book([(S0 - 1, 40, 30.0, 45, 10.0), (S0 + 5, 30, 30.0, 40, 10.0)])
    book.tt_lag_ms = np.array([-50.0, -90.0])
    w = win(book, mk_trades([]))

    def go(**kw) -> tuple[float, Until]:
        st = Until(S0 + 4.9)  # cancel decided at +4.90 s, effective +4.92 s at 20 ms latency
        sp = SimParams(latency_ms=20.0, stale_ms=10_000, **kw)
        r = run_window(w, st, sp, 100, S0 * NS, (S0 + 20) * NS, 100.0)
        return sum(f.qty for f in r.fills), st

    assert go()[0] == 0.0  # receive-time matching lets the cancel win a race it had lost
    assert go(venue_time=True)[0] == 10.0
    assert go(venue_time=True, venue_lag_cap_ms=50.0)[0] == 0.0  # matched at +4.95 s, after the cancel

    # what the strategy is shown: as received (+5.00 s) or 2 ms after venue time (+4.912 s)
    book2 = mk_book([(S0 - 1, 40, 30.0, 45, 10.0), (S0 + 5.05, 30, 30.0, 40, 10.0)])
    book2.tt_lag_ms = np.array([-50.0, -90.0])
    w2 = win(book2, mk_trades([]))
    tick = int((S0 + 5.0) * NS)
    for view, want in ((None, 45), (2.0, 40)):
        st = Until(S0 - 1)
        sp = SimParams(latency_ms=20.0, stale_ms=10_000, venue_time=True, view_ms=view)
        run_window(w2, st, sp, 100, S0 * NS, (S0 + 20) * NS, 100.0)
        assert st.asks[tick] == want


def test_feedlag_percentiles_and_sealed_guard():
    import pytest
    from mmx import feedlag

    x = np.r_[np.full(900, 80.0), np.full(100, 200.0), np.nan]
    floor, p50, p75, p90, p99 = feedlag.pcts(x)
    assert floor == 80.0 and p50 == 80.0 and p75 == 80.0 and p99 == 200.0
    assert 80.0 <= p90 <= 200.0
    assert feedlag.pcts(np.ones(5)) is None  # too few messages to describe
    with pytest.raises(SystemExit):
        feedlag.main(["/nonexistent", "2026-12-05T00", "2026-12-06T12"])
    with pytest.raises(SystemExit):
        feedlag.main(["/nonexistent", "2026-11-26T22", "2026-11-27T02"])
