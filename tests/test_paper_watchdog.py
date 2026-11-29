from __future__ import annotations

import hashlib
import math
import pickle
from copy import deepcopy
from dataclasses import replace

import numpy as np
import orjson
import pytest

import doppel.paper.runtime as runtime
from doppel.paper.epoch import ShadowEpochs
from doppel.paper.inputs import LiveWindow, RefLive
from doppel.paper.journal import Journal, JournalError, iter_records
from doppel.paper.probability_log import ProbabilityLog
from doppel.paper.shadow import ShadowSession
from doppel.paper.watchdog import (
    HEALTHY, KILL, MARKETS_PER_BLOCK, UNARMED, WARN, DecayBlocks, ShadowWatchdog, _adverse_markout, paper_marks,
)
from doppel.strategy.genome import Condition, Risk
from doppel.strategy.shadow_probability import ShadowProbability, load_probability
from doppel.tape.universe import pmus_slug
from doppel.twin.engine import P_LAND, Quote, SimConfig, TakerOrder
from doppel.twin.tape import Book, NS, Trade

from test_paper import MS, S, SET, Clock, Tape, _md, maker
from test_paper_review import drive
from test_twin import _taker


def model():
    # Logit(0.8) at 20c spread, logit(0.5) at 2c spread on the dev fixture.
    weight = math.log(4.0) / 18
    return ShadowProbability("a" * 64, 30, -2 * weight, (("spread_c", weight),))


def _model_bytes(g, **overrides):
    return orjson.dumps({"schema": "doppel.shadow-probability/v1", "genome_id": g.id,
                         "fit_end_ns": (S - 301) * NS, "fit_sha256": "1" * 64, "offset_s": 30,
                         "intercept": -1, "weights": {"spread_c": 0.05}, **overrides},
                        option=orjson.OPT_SORT_KEYS)


def test_model_requires_signed_digest_genome_and_pre_replay_calibration(tmp_path):
    g = _taker()
    path = tmp_path / "probability.json"
    good = _model_bytes(g)
    path.write_bytes(good)
    digest = hashlib.sha256(good).hexdigest()
    assert load_probability(path, digest, g, before_ns=S * NS).predict({"spread_c": 20.0}) == .5
    assert load_probability(path, digest, g, before_ns=S * NS).predict({}) is None
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        load_probability(path, "0" * 64, g, before_ns=S * NS)
    with pytest.raises(ValueError, match="prereplay"):
        load_probability(path, digest, g, before_ns=(S - 301) * NS)
    bad = _model_bytes(g, weights={"settlement_outcome": 1})
    path.write_bytes(bad)
    with pytest.raises(ValueError, match="public features"):
        load_probability(path, hashlib.sha256(bad).hexdigest(), g, before_ns=S * NS)


def _book(t, bid=.40, ask=.60):
    return Book(t, ((bid, 25.0),), ((ask, 30.0),))


def test_strict_pre_cutoff_probability_and_real_markout_horizons():
    g = _taker()
    w = LiveWindow("btc", "5m", S, g, SimConfig(), RefLive())
    t = (S + 30) * NS
    w.wt.source = "ws"
    w.wt.books = [_book(t - 1), _book(t, .25, .75), _book(t + 1, .01, .99)]
    first = ShadowWatchdog(model(), g.id).forecast(w, t, t + 3 * NS, active=True)
    w.wt.books[-2:] = [_book(t, .10, .20), _book(t + 1, .70, .72)]
    second = ShadowWatchdog(model(), g.id).forecast(w, t, t + 3 * NS, active=True)
    assert first == second
    assert first["p_hat"] == pytest.approx(.8)
    assert first["p_mkt_mid"] == .5 and first["book_tw_ns"] == t - 1
    assert ShadowWatchdog(model(), g.id).forecast(w, t, w.end * NS, active=True)["p_hat"] is None

    w.sim.fills = [{"t_ns": t, "qty": 10., "px": .50, "side": "buy", "role": "taker"}]
    w.wt.books = [_book(t + ns - 1, p - .01, p + .01) for ns, p in (
        (NS // 2, .51), (2 * NS, .53), (10 * NS, .57), (60 * NS, .59))]
    assert paper_marks(w) == {"markout_500ms": 1., "markout_2s": 3., "markout_10s": 7., "markout_60s": 9.}
    w.wt.gaps = [t + NS]
    w.wt.books.pop(1)
    assert paper_marks(w)["markout_2s"] is None
    w.sim.fills[0]["t_ns"] = (w.end - 60) * NS
    assert paper_marks(w)["markout_60s"] is None  # close is not a market quote


def fixture_market():
    for i in range(61):
        start = S + i * 300
        close = orjson.dumps({"series": [{"candles": [{"timestamp": start - 1, "close": 90_000 + i}]}]}).decode()
        yield "ref_prices", start * NS, close, {"asset": "crypto:btc", "status": 200}
        if i == 60:
            break
        market = pmus_slug("btc", "5m", start)
        width = (.10 + .01 * (i % 2)) if i < 30 else .01
        for t in range(start - 1, start + 300):
            bid, ask = .5 - width, .5 + width
            body = orjson.dumps(_md(market, bid, ask, 0.)).decode()
            yield "pmus_ws_5m", t * NS + MS, body, None


def _rows(path):
    return [orjson.loads(line) for line in path.read_bytes().splitlines()]


def test_sixty_market_shadow_stream_seals_resumes_and_stays_in_warmup(tmp_path, monkeypatch):
    g = _taker(when=(Condition("mid_up_c", ">", 100),), risk=Risk(max_loss_per_day=200))
    session = ShadowSession("1" * 64, (S + 61 * 300) * NS, "2" * 64, model())
    monkeypatch.setattr(runtime, "authorize", lambda *_: session)
    monkeypatch.setattr(ShadowSession, "stop_reason", lambda *_: None)
    tape = Tape(tmp_path / "tape", sorted(fixture_market(), key=lambda r: r[1]))
    clock = Clock(S * NS)
    tape.until(clock.t)
    settings = replace(SET, checkpoint_s=900, heartbeat_s=60, max_step_s=600)
    folder = tmp_path / "journal"
    args = g, tape.root, folder, SimConfig(), settings
    kwargs = {"clock": clock, "shadow_bundle": tmp_path / "bundle"}
    rt = runtime.PaperRuntime(*args, **kwargs)
    rt.start(S)
    drive(rt, tape, clock, clock.t, (S + 40) * NS, 10 * NS)
    stream = folder / "shadow_probs.jsonl"
    first = _rows(stream)
    assert len(first) == 1 and first[0]["stage"] == "forecast" and first[0]["realized_y"] is None
    assert first[0]["status"] == "SEALED" and first[0]["p_hat"] == pytest.approx(.8)
    assert first[0]["observation_ns"] < first[0]["window_end_ns"]
    sealed = next(r for r in iter_records(folder) if "forecast_fsynced_ns" in r)
    assert first[0]["observation_ns"] <= sealed["forecast_fsynced_ns"] < first[0]["window_end_ns"]
    # Exclude restarting from a future state. Repair an interrupted append from the same journal.
    exact = stream.read_bytes()
    stream.write_bytes(exact[:-19])
    resumed = runtime.PaperRuntime(*args, **kwargs)
    resumed.start(None)
    assert stream.read_bytes() == exact
    drive(resumed, tape, clock, clock.t, (S + 60 * 300 + 10) * NS, 25 * NS)
    tape.close()
    assert not resumed.finished
    scores = _rows(stream)
    forecasts = {row["window_id"]: row for row in scores if row["stage"] == "forecast"}
    settlements = [row for row in scores if row["stage"] == "settlement"]
    assert settlements[11]["e_value_running"] == 1.
    assert all(row["net_return_02085"] == 0. for row in settlements)
    for row in settlements:
        pred = forecasts[row["window_id"]]
        assert pred["record_sha256"] == row["forecast_sha256"]
        assert pred["ts_ns"] < pred["window_end_ns"] <= row["ts_ns"]
        assert row["realized_y"] == 1 and row["p_hat"] == pred["p_hat"]
    assert len(settlements) == 60
    assert not any(row["stage"] == "watchdog" for row in scores)
    settled_journal = [r for r in iter_records(folder) if r["k"] == "settle"]
    assert all(r["shadow_monitor"]["decay_watchdog"]["status"] == UNARMED for r in settled_journal)
    assert not settled_journal[-1]["shadow_monitor"]["decay_watchdog"]["log_loss_measured"]


def test_paper_kill_persists_outside_journal_and_stops_runtime(tmp_path, monkeypatch):
    g = _taker(when=(Condition("mid_up_c", ">", 100),), risk=Risk(max_loss_per_day=200))
    demotion = tmp_path / ".shadow-demotions" / f"{g.id}.json"
    demotion.parent.mkdir()
    active = ShadowSession("1" * 64, (S + 600) * NS, "2" * 64, model(), demotion)
    monkeypatch.setattr(runtime, "authorize", lambda *_: active)
    monkeypatch.setattr(ShadowSession, "stop_reason", lambda *_: None)

    def with_measurement_history(*args):
        wd = ShadowWatchdog(*args)
        metric = wd.detectors["delta_log_loss"]
        for score in [.4] * 20 + [0.] * 19:
            assert metric.observe(score)[1] is False
        wd.block_rows = 99
        wd.block_values["delta_log_loss"] = [0.] * 99
        return wd

    monkeypatch.setattr(runtime, "ShadowWatchdog", with_measurement_history)
    tape = Tape(tmp_path / "tape", sorted(fixture_market(), key=lambda r: r[1]))
    clock = Clock(S * NS)
    tape.until(clock.t)
    folder = tmp_path / g.id
    rt = runtime.PaperRuntime(g, tape.root, folder, SimConfig(), SET, clock=clock,
                              shadow_bundle=tmp_path / "bundle")
    rt.start(S)
    drive(rt, tape, clock, clock.t, (S + 615) * NS, 5 * NS)
    tape.close()
    rows = _rows(folder / "shadow_probs.jsonl")
    assert [row["state"] for row in rows if row.get("event") == "transition"] == [WARN, KILL]
    assert rt.finished
    assert orjson.loads(demotion.read_bytes())["receipt_sha256"] == active.receipt_sha256


@pytest.mark.parametrize("truth,mid", [(.55, .5), (.6, .5), (.7, .5), (.8, .6)])
def test_noisy_steady_edge_has_zero_false_demotions_in_500_seeds(truth, mid):
    n = MARKETS_PER_BLOCK
    for seed in range(90500, 91000):
        up = np.random.default_rng(seed).binomial(n, truth, 150)
        means = (up * math.log(truth / mid) + (n - up) * math.log((1 - truth) / (1 - mid))) / n
        sensor = DecayBlocks(.01)
        assert not any(sensor.observe(float(score))[1] for score in means), (truth, mid, seed)


def test_weak_baseline_false_kill_regression_stays_unarmed():
    n, p, mid = MARKETS_PER_BLOCK, .55, .5
    up = np.random.default_rng(55059).binomial(n, p, 150)
    means = (up * math.log(p / mid) + (n - up) * math.log((1 - p) / (1 - mid))) / n
    sensor = DecayBlocks(.01)
    assert not any(sensor.observe(float(score))[1] for score in means)
    assert not sensor.armed


def _noisy_probability_blocks(seed, loss_block):
    n = MARKETS_PER_BLOCK
    r = np.random.default_rng(seed)
    logits = r.normal(0, 1.5, 150 * n)
    q = 1 / (1 + np.exp(-logits))
    outcomes = r.random(len(q)) < q
    mid = 1 / (1 + np.exp(-(logits + r.normal(0, .8, len(q)))))
    p = q.copy()
    if loss_block is not None:
        index = loss_block * n
        p[index:] = 1 / (1 + np.exp(-(logits[index:] + r.normal(0, .8, len(q) - index))))
    return np.where(outcomes, np.log(p / mid), np.log((1 - p) / (1 - mid))).reshape(-1, n).mean(axis=1)


@pytest.mark.parametrize("metric", ["delta_log_loss", "markout_2s", "markout_10s"])
def test_noisy_steady_and_lost_edge_on_independent_block_sequences(metric):
    loss = 60
    hit = 0
    for seed in range(92000, 92200):
        if metric == "delta_log_loss":
            steady = _noisy_probability_blocks(seed, None)
            changed = _noisy_probability_blocks(seed + 1000, loss)
            floor = .01
        else:
            salt = 2000 if metric == "markout_2s" else 3000
            rng = np.random.default_rng(seed + salt)
            steady = rng.normal(0, 2., (150, MARKETS_PER_BLOCK)).mean(axis=1) + .4
            changed = rng.normal(0, 2., (150, MARKETS_PER_BLOCK)).mean(axis=1)
            changed[:loss] += .4
            floor = .10
        sensor = DecayBlocks(floor)
        assert not any(sensor.observe(float(score))[1] for score in steady), (metric, seed)
        sensor = DecayBlocks(floor)
        alarm = next((i for i, score in enumerate(changed) if sensor.observe(float(score))[1]), None)
        assert alarm is None or alarm >= loss, (metric, seed, alarm)
        hit += alarm is not None and alarm - loss + 1 <= 38
    print(f"{metric}: 0/200 steady demotions, {hit}/200 demotions within 38 blocks of loss")
    assert hit >= 180


def _monitor_row(**changes):
    return {"monitor_eligible": True, "p_hat": .8, "p_mkt_mid": .5, "realized_y": 1,
            "markout_2s": .4, "markout_10s": .4, "window_id": "fixture", **changes}


def _block(wd, observed=100, *, missing_row=None, **changes):
    row = _monitor_row(**changes)
    events = []
    for idx in range(MARKETS_PER_BLOCK):
        part = row if idx < observed else row | (missing_row or {"monitor_eligible": False})
        events += wd.consume(part)
        if idx + 1 < MARKETS_PER_BLOCK:
            assert not events
    return events


def _armed_watchdog():
    wd = ShadowWatchdog(model(), "fixture")
    for _ in range(20):
        _block(wd, 95)
    assert wd.state == HEALTHY
    return wd


@pytest.mark.parametrize("observed", [95, 99, 100])
def test_sufficient_blocks_update_all_detectors_and_use_observed_calibration(observed):
    wd = _armed_watchdog()
    event, = _block(wd, observed)
    assert event["state"] == HEALTHY
    assert set(event["coverage"].values()) == {observed}
    assert set(event["missing"].values()) == {100 - observed}
    assert set(event["insufficient_streak"].values()) == {0}
    assert all(metric.completed == 21 for metric in wd.detectors.values())
    for name in ("markout_2s", "markout_10s"):
        assert wd.detectors[name].mean == pytest.approx(.4)
        assert event["observed_means"][name] == pytest.approx(.4)
        assert event["adverse_means"][name] == pytest.approx((observed * .4 - (100 - observed) * 100.) / 100)
    assert wd.detectors["delta_log_loss"].sigma == .01
    assert wd.detectors["markout_2s"].sigma == .10


def test_insufficient_blocks_preserve_affected_detector_history_and_recover():
    wd = _armed_watchdog()
    _block(wd)
    prior = deepcopy(wd.detectors["markout_2s"])
    for streak in (1, 2):
        event, = _block(wd, 94, missing_row={"markout_2s": float("nan")})
        assert event["state"] == UNARMED
        assert event["coverage"] == {"delta_log_loss": 100, "markout_2s": 94, "markout_10s": 100}
        assert event["missing"]["markout_2s"] == 6
        assert event["insufficient_streak"]["markout_2s"] == streak
        assert event["observed_means"]["markout_2s"] is None
        assert wd.detectors["markout_2s"] == prior
    event, = _block(wd, 95, missing_row={"markout_2s": None})
    assert event["state"] == HEALTHY
    assert event["insufficient_streak"]["markout_2s"] == 0
    assert wd.detectors["markout_2s"].completed == prior.completed + 1
    assert wd.detectors["markout_10s"].completed == prior.completed + 3


def test_adverse_missing_marks_can_kill_while_the_observed_stream_stays_healthy():
    wd = _armed_watchdog()
    for _ in range(19):
        event, = _block(wd, 95, missing_row={"markout_2s": None}, adverse_markout_c=-50.)
        assert event["event"] == "block" and event["state"] == HEALTHY
    event, = _block(wd, 95, missing_row={"markout_2s": None}, adverse_markout_c=-50.)
    assert event["event"] == "transition" and event["state"] == KILL
    assert event["metrics"] == ["markout_2s"]
    assert event["observed_means"]["markout_2s"] == pytest.approx(.4)
    assert event["adverse_means"]["markout_2s"] == pytest.approx(-2.12)
    assert wd.consume(_monitor_row(monitor_eligible=False)) == []
    assert wd.state == KILL


def test_insufficient_data_cannot_downgrade_warn():
    wd = _armed_watchdog()
    for _ in range(20):
        event, = _block(wd, markout_2s=.02)
    assert event["event"] == "transition" and event["state"] == WARN
    event, = _block(wd, 94)
    assert event["event"] == "block" and event["state"] == WARN


def test_adverse_values_use_fill_side_and_opposite_forecast_outcome():
    w = LiveWindow("btc", "5m", S, _taker(), SimConfig(), RefLive())
    assert _adverse_markout(w) == -100.
    w.sim.fills = [{"px": .20, "side": "buy", "qty": 2.}, {"px": .65, "side": "sell", "qty": 3.}]
    assert _adverse_markout(w) == -29.
    wd = _armed_watchdog()
    event, = _block(wd, 95, p_hat=.2, p_mkt_mid=.5, realized_y=0, missing_row={"realized_y": None})
    assert event["observed_means"]["delta_log_loss"] == pytest.approx(math.log(.8 / .5))
    assert event["adverse_means"]["delta_log_loss"] == pytest.approx(
        (95 * math.log(.8 / .5) + 5 * math.log(.2 / .5)) / 100)


def test_late_fsync_aborts_forecast_batch_and_projection_refuses_tampering(tmp_path):
    j = Journal(tmp_path)
    j.open()
    j.append([{"k": "run"}], t_ns=0)
    rec = {"k": "shadow_probability", "row": {"p_hat": 0.6}}

    def after_close():
        raise JournalError("too late")

    with pytest.raises(JournalError, match="too late"):
        j.append([rec, {"k": "cycle"}], 1, forecast_wall=after_close)
    j.open()
    assert [r["k"] for r in iter_records(tmp_path)] == ["run", "recovery"]
    log = ProbabilityLog(tmp_path)
    log.append([rec])
    with pytest.raises(JournalError, match="diverges"):
        log.recover([{**rec, "row": {"p_hat": 0.5}}])


def test_throttle_halves_new_quotes_and_taker_entries_preserving_flatten():
    def emitted(g):
        records = []
        w = LiveWindow("btc", "5m", S, g, SimConfig(), RefLive(), emit=records.append)
        w.sim.throttle(S * NS)
        return w.sim, records

    sim, records = emitted(_taker())
    for rule in (0, -1):
        sim._push(S * NS + sim.L, P_LAND, "ioc", TakerOrder(rule, "buy", 10., .5, S * NS))
    assert [r["qty"] for r in records if r["k"] == "intent"] == [5., 10.]
    sim, records = emitted(maker())
    quote = Quote(side="bid", price=.5, size=10., decided_ns=S * NS, ref_c=50., inv_at=0.)
    sim._schedule_quote("bid", quote, S * NS)
    assert records[-1]["size"] == 5.
    assert sim.pending["bid"][1].remaining == 5.


def test_admitted_v2_paper_execution_shares_price_lot_latency_and_fee_logic():
    from doppel.lab.pmus_adaptation import VenueTerms, adapt_genome
    from doppel.lab.xvenue import API_COEF, API_REBATE, PmusOrderFees
    from doppel.paper.sim import AdaptedPaperSim
    from doppel.twin.features import WindowRef
    from doppel.twin.tape import WindowTape

    base = _taker()
    intl = replace(base, universe=replace(base.universe, venue="intl_sim"),
                   taker=(replace(base.taker[0], size=9.9, when=(Condition("tau_s", ">=", 0),),
                                  limit_slippage_c=0.0),))
    g = adapt_genome(intl, VenueTerms(0.01, 2, 2, 800_000_000, "a" * 64, "b" * 64, "c" * 64))
    t, land = S * NS, S * NS + 800_000_000
    wt = WindowTape(pmus_slug("btc", "5m", S), "btc", "5m", S, S + 300, source="ws", stream="pmus_ws_5m")
    records = []
    paper = AdaptedPaperSim(g, wt, WindowRef("btc", S, S + 300, 100_000., 100_001.), emit=records.append)
    paper.throttle(t)
    decision_book = Book(t, ((0.40, 5.0),), ((0.501, 20.0),))
    paper._on_book(decision_book)
    paper._taker(S, t, {"tau_s": 0.0, "tte_s": 300.0}, decision_book)
    intent, = [row for row in records if row["k"] == "intent"]
    assert (intent["qty"], intent["limit"], intent["land"]) == (4, 0.5, land)
    paper._on_book(Book(land, ((0.40, 5.0),), ((0.49, 2.0), (0.50, 4.0))))
    paper.advance(land)
    fills = [row for row in records if row["k"] == "fill"]
    assert [(row["px"], row["qty"], row["oid"]) for row in fills] == [(0.49, 2, intent["oid"]),
                                                                    (0.50, 2, intent["oid"])]
    fees = PmusOrderFees()
    assert [row["fee"] for row in fills] == [fees.charge(row["px"], row["qty"], coef=API_COEF, rebate=API_REBATE)
                                            for row in fills]


def test_v2_slot_uses_first_resolution_as_of_the_new_decision():
    w = LiveWindow("btc", "5m", S, _taker(), SimConfig(), RefLive())
    close = w.end * NS
    ref = RefLive()
    ref.bounds["btc"] = {S - 1: {S * NS: 50., close + 5: 51.}, w.end - 1: {close + 10: 52., close + 20: None}}
    assert w.first_resolution(ref, close + 9) is None
    assert w.first_resolution(ref, close + 10) == close + 10
    assert w.first_resolution(ref, close + 21) == close + 10


def test_maker_live_e_value_requires_exact_volume_receipts():
    g = maker()
    w = LiveWindow("btc", "5m", S, g, SimConfig(), RefLive())
    start, end = S * NS, (S + 300) * NS
    w.wt.source = "ws"
    w.wt.books = [_book(t) for t in range(start - NS, end, NS)]
    w.vbooks = [replace(_book(start - 1), shares_traded=10), replace(_book(end + 1), shares_traded=15)]
    w.wt.trades = [Trade(start + NS, start + NS, .5, 5., "sell", "actual")]
    w.sim.cash = 0.25
    measured = ShadowEpochs.start(g, S, 3).settle(w, {"outcome": 1, "net_c": 25.}, inactive=False)
    assert measured["e_value"]["n_windows"] == 1
    assert measured["epoch_net_c"] == 25.
    for trades in ([], [replace(w.wt.trades[0], id="inferred:fixture")]):
        w.wt.trades = trades
        blocked = ShadowEpochs.start(g, S, 3).settle(w, {"outcome": 1, "net_c": 25.}, inactive=False)
        assert blocked["e_value"]["n_windows"] == 0
        assert blocked["e_value"]["reason"] == "maker_trade_coverage_unmeasured"
    w.wt.trades = [Trade(start + NS, start + NS, .5, 5., "sell", "actual")]
    w.wt.stats["trade_gap_events"] = 1
    assert ShadowEpochs.start(g, S, 3).settle(w, {"outcome": 1, "net_c": 25.}, inactive=False)["epoch_net_c"] is None


def test_positive_markouts_decline_to_zero_and_independently_trip_watchdog():
    monitor = ShadowWatchdog(model(), _taker().id)
    events = []
    for i in range(60 * MARKETS_PER_BLOCK):
        block = i // MARKETS_PER_BLOCK
        value = (2.0 + block % 2) if block < 30 else 0.0
        events.extend(monitor.consume({"window_id": str(i + 1), "monitor_eligible": True,
                                       "p_hat": None, "p_mkt_mid": None, "realized_y": None,
                                       "markout_2s": value, "markout_10s": value}))
    events = [event for event in events if event["event"] == "transition"]
    assert [r["state"] for r in events] == [WARN, KILL]
    assert all(int(r["window_id"]) % MARKETS_PER_BLOCK == 0 for r in events)
    assert 30 < int(events[-1]["window_id"]) // MARKETS_PER_BLOCK <= 60
    assert all(r["metrics"] == ["markout_2s", "markout_10s"] for r in events)


def _v2_runtime(tmp_path):
    from doppel.lab.pmus_adaptation import VenueTerms, adapt_genome

    base = _taker()
    base = replace(base, risk=replace(base.risk, max_open_windows=1))
    intl = replace(base, universe=replace(base.universe, venue="intl_sim"))
    genome = adapt_genome(intl, VenueTerms(0.01, 1, 1, 800_000_000, "a" * 64, "b" * 64, "c" * 64))
    rt = runtime.PaperRuntime(genome, tmp_path / "data", tmp_path / "journal")
    rt._shadow = ShadowSession("1" * 64, 2**62, "2" * 64, probability=model(), holdout_sha256="3" * 64)
    rt.st = rt._fresh_state(S)
    rt.st.hub.rt = rt
    rt._capture = []
    return rt


def _v2_window(rt, start, *, inv=0.0):
    st = rt.st
    w = LiveWindow("btc", "5m", start, rt.g, rt.cfg, st.ref, evaluator_v2=True)
    w.sim._heap.clear()
    w.sim.inv = inv
    if inv:
        w.sim.cash = -0.4 * inv
        w.sim.first_fill_ns = (start + 1) * NS
    st.windows[w.slug] = w
    t = (start + st.shadow_watchdog.model.offset_s) * NS
    st.shadow_watchdog.forecast(w, t, t, active=True)
    return w


def _price_receipt(rt, second, stamp, value):
    rt._route("ref_prices", {"tw": stamp, "meta": {"asset": "crypto:btc", "status": 200},
                             "raw": orjson.dumps({"series": [{"candles": [
                                 {"timestamp": second, "close": value}]}]})}, 0)


def test_v2_missing_settlement_consumes_queue_once_without_releasing_risk(tmp_path):
    rt = _v2_runtime(tmp_path)
    w = _v2_window(rt, S, inv=2.0)
    # Use a nonadjacent next market so its opening does not itself resolve w.
    next_w = _v2_window(rt, S + 600)
    _price_receipt(rt, w.start - 1, w.start * NS, 50)
    _price_receipt(rt, next_w.start - 1, next_w.start * NS, 50)
    _price_receipt(rt, next_w.end - 1, next_w.hi + NS, 52)
    rt._settle(next_w.hi + NS)
    monitor = rt.st.shadow_watchdog
    assert next_w.slug in monitor.ready and monitor.block_rows == 0

    deadline = w.hi + runtime.UNSETTLED_AFTER_S * NS
    rt._settle(deadline)
    assert w.slug in rt.st.windows
    assert w.first_resolution(rt.st.ref, deadline) is None and rt._v2_open_value(w, deadline, S // 86400) == -0.8
    assert rt.st.cash_events == [(next_w.hi + NS, (next_w.hi + NS) // (86400 * NS), 0.0)]
    assert not rt._can_open((S + 1200, 300, "btc"), deadline)
    assert not monitor.ready and not monitor.pending and monitor.block_rows == 2
    missing, = [row["row"] for row in rt._capture
                if row["k"] == "shadow_probability" and row["row"]["stage"] == "missing_settlement"]
    assert (missing["window_id"], missing["ts_ns"], missing["realized_y"]) == (w.slug, deadline, None)
    assert rt.st.shadow_epochs.snapshot()["reason"] == "unsettled_market"

    _price_receipt(rt, w.end - 1, deadline + NS, 52)
    rt._settle(deadline + NS)
    assert w.slug not in rt.st.windows and monitor.block_rows == 2
    assert rt._can_open((S + 1200, 300, "btc"), deadline + NS)
    assert rt.st.cash_events[-1] == (deadline + NS, (deadline + NS) // (86400 * NS), 1.2)
    assert [r["row"]["stage"] for r in rt._capture if r["k"] == "shadow_probability"].count("settlement") == 1


def test_v2_cash_revision_keeps_first_outcome_and_survives_reference_pruning(tmp_path):
    results = []
    for split in (False, True):
        rt = _v2_runtime(tmp_path / str(split))
        w = _v2_window(rt, S, inv=2.0)
        first, correction = w.hi + NS, w.hi + 2 * NS
        _price_receipt(rt, w.start - 1, w.start * NS, 50)
        _price_receipt(rt, w.end - 1, first, 52)
        if split:
            rt._settle(first)
            rt.st.ref.prune(w.end + 1)
            rt.st = pickle.loads(pickle.dumps(rt.st))
            rt.st.hub.rt = rt
        _price_receipt(rt, w.end - 1, correction, 48)
        rt._reconcile_revisions()
        rt._settle(correction)
        # An identical repeated receipt and repeated settlement pass are idempotent.
        _price_receipt(rt, w.end - 1, correction, 48)
        rt._reconcile_revisions()
        rt._settle(correction)
        settle, = [row for row in rt._capture if row["k"] == "settle"]
        revision, = [row for row in rt._capture if row["k"] == "settlement_revision"]
        observed, = [row["row"] for row in rt._capture if row["k"] == "shadow_probability"]
        assert (settle["t"], settle["outcome"], settle["net_usd"], observed["realized_y"]) == (first, 1, 1.2, 1)
        assert (revision["t"], revision["previous_outcome"], revision["outcome"], revision["cash_delta_usd"]) == (
            correction, 1, 0, -2.)
        results.append((rt.st.cash_events, settle, revision, observed))
    assert results[0] == results[1]


def test_v2_paper_route_uses_full_adapted_depth(tmp_path, monkeypatch):
    from doppel.lab.pmus_execution import ADAPTED_L2_DEPTH
    rt = _v2_runtime(tmp_path)
    called = []
    monkeypatch.setattr(runtime, "route_ws", lambda stream, row, windows, cursor, depth: called.append(depth))
    rt._route("pmus_ws_5m", {}, 0)
    rt._shadow = None
    rt._route("pmus_ws_5m", {}, 0)
    assert called == [ADAPTED_L2_DEPTH, rt.cfg.depth_levels]


def test_v2_late_outcome_cannot_backfill_a_missing_observation_in_same_cycle(tmp_path):
    observations = []
    for split in (False, True):
        rt = _v2_runtime(tmp_path / str(split))
        w = _v2_window(rt, S, inv=2.0)
        deadline = w.hi + runtime.UNSETTLED_AFTER_S * NS
        _price_receipt(rt, w.start - 1, w.start * NS, 50)
        if split:
            rt._settle(deadline)
        _price_receipt(rt, w.end - 1, deadline + NS, 52)
        rt._settle(deadline + NS)
        observations.append(rt._capture)
    assert observations[0] == observations[1]
    assert [r["row"]["stage"] for r in observations[0] if r["k"] == "shadow_probability"] == ["missing_settlement"]
