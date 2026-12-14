import math

import numpy as np

from doppel.lab.fair import fair_up_raw
from doppel.mm.nowcast import nowcast
from doppel.mm.quoter import QuoteParams, quotes
from doppel.mm.sim import MMWindowSim, Spot, genome_for
from doppel.tape.universe import pmus_slug
from doppel.twin.engine import SimConfig
from doppel.twin.features import WindowRef
from doppel.twin.tape import NS, Book, Trade, WindowTape

S = 1795046400 + 3600
E = S + 300
T0 = S - 420                                 # vol window 300 + padding


def _raw(seed=1, drift=0.0):
    rng = np.random.default_rng(seed)
    n = E - T0 + 1
    raw = 60000 + np.cumsum(rng.normal(drift, 3.0, n))
    rcv = np.arange(T0, E + 1, dtype=float) + 0.7   # every second received 0.7 s after it prints
    return raw, rcv


def _no_spot(s):
    return None


# ---------------------------------------------------------------- nowcast
def test_nowcast_equals_fair_v1_without_spot():
    raw, rcv = _raw()
    ptb = float(raw[S - 1 - T0])
    for d in (S + 30, S + 200, S + 250, S + 290):
        f = nowcast(raw, rcv, T0, ptb, d + 0.8, E, None, _no_spot)   # second d is received at d + 0.7
        want = fair_up_raw(raw, T0, ptb, d, E)
        assert f is not None and want is not None
        assert abs(f.p - want) < 1e-12
        assert f.brti_s == d


def test_nowcast_ignores_brti_received_later():
    raw, rcv = _raw()
    ptb = float(raw[S - 1 - T0])
    d = S + 200
    late = rcv.copy()
    late[d - 5 - T0:] = np.inf                       # the last five seconds have not arrived yet
    f = nowcast(raw, late, T0, ptb, d + 0.8, E, None, _no_spot)
    assert f is not None and f.brti_s == d - 6
    changed = raw.copy()
    changed[d - 5 - T0:] += 500.0                    # values we have not received cannot matter
    g = nowcast(changed, late, T0, ptb, d + 0.8, E, None, _no_spot)
    assert g is not None and g.p == f.p


def test_spot_move_moves_fair_in_its_direction():
    raw, rcv = _raw()
    ptb = float(raw[S - 1 - T0])
    t = S + 150 + 0.8
    flat = nowcast(raw, rcv, T0, ptb, t, E, 60000.0, lambda s: 60000.0)
    up = nowcast(raw, rcv, T0, ptb, t, E, 60030.0, lambda s: 60000.0)
    down = nowcast(raw, rcv, T0, ptb, t, E, 59970.0, lambda s: 60000.0)
    assert flat is not None and up is not None and down is not None
    assert down.p < flat.p < up.p
    assert flat.dp_dusd > 0


# ---------------------------------------------------------------- quoter
P = QuoteParams(h_min_c=2.0, k_vol=1.0, horizon_s=2.0, skew_c=0.5, stop_tte_s=60)


def test_quotes_symmetric_and_skewed():
    assert quotes(0.50, 0.0, 0.0, 200, None, None, P) == (48, 52)
    bid, ask = quotes(0.50, 0.0, 10.0, 200, None, None, P)   # long 10: reservation 5 c lower
    assert (bid, ask) == (43, 47)


def test_quotes_widen_with_price_volatility():
    tight = quotes(0.50, 0.001, 0.0, 200, None, None, P)
    wide = quotes(0.50, 0.05, 0.0, 200, None, None, P)
    assert tight == (48, 52)
    assert wide[0] < 48 and wide[1] > 52


def test_quotes_never_cross_the_book_and_stop_near_close():
    bid, ask = quotes(0.50, 0.0, 0.0, 200, 0.40, 0.45, P)
    assert bid is not None and ask is not None and bid <= 44 and ask >= 52
    bid, ask = quotes(0.50, 0.0, 0.0, 200, 0.55, 0.60, P)
    assert bid is not None and ask is not None and bid <= 48 and ask >= 56
    assert quotes(0.50, 0.0, 0.0, 59, None, None, P) == (None, None)
    assert quotes(0.01, 0.0, 0.0, 200, None, None, P) == (None, None)


def test_penny_keeps_edge_when_model_quote_is_far_inside():
    pp = QuoteParams(h_min_c=2.0, k_vol=0.0, skew_c=0.0, stop_tte_s=60, penny=True)
    assert quotes(0.50, 0.0, 0.0, 200, 0.40, 0.60, pp) == (41, 59)
    assert quotes(0.50, 0.0, 0.0, 200, 0.47, 0.53, pp) == (48, 52)   # model quote already behind the touch


# ---------------------------------------------------------------- simulator
def _ref(raw, rcv, up=True):
    ptb = float(raw[S - 1 - T0])
    return WindowRef(asset="btc", start=S, end=E, ptb=ptb, settle=ptb + (5 if up else -5), raw=raw, raw_t0=T0,
                     rcv=rcv, ptb_history=((S * NS, ptb),))


def test_sim_fills_a_print_through_its_bid_and_uses_no_future_spot():
    raw, rcv = _raw(seed=3)
    raw[:] = raw[S - 1 - T0]                          # flat index: fair 0.5
    raw[: S - T0 - 1] += np.random.default_rng(0).normal(0, 2.0, S - T0 - 1)   # some trailing variance
    ref = _ref(raw, rcv)
    books = [Book(tw=(S - 1) * NS, bids=((0.40, 100.0),), asks=((0.60, 100.0),), shares_traded=0.0)]
    trades = [Trade(tw=(S + 100) * NS, t_exch=None, price=0.30, qty=50.0, aggressor="sell", id="t1")]
    wt = WindowTape(slug=pmus_slug("btc", "5m", S), asset="btc", horizon="5m", start=S, end=E, source="ws",
                    books=books, trades=trades, gaps=[])
    prm = QuoteParams(h_min_c=2.0, k_vol=0.0, skew_c=0.0, size=10.0, stop_tte_s=60, p_min=0.03)
    g = genome_for(prm, ("5m",), 60, 60, 1e9, 2)
    spot = Spot(np.array([(S - 10) * NS, (S + 150) * NS], dtype=np.int64), np.array([60000.0, 90000.0]))
    res = MMWindowSim(g, wt, ref, SimConfig(), prm, spot).run()
    buys = [f for f in res["fills"] if f["side"] == "buy"]
    assert buys and buys[0]["px"] == 0.48 and buys[0]["qty"] == 10.0   # bid at fair - 2 c, filled by the print
    assert math.isclose(buys[0]["t"], 100.0)
