from dataclasses import replace
import hashlib

import orjson
import pytest

from doppel import evaluator_v2 as v2
from doppel.twin import evaluate as v1
from doppel.twin.cli import code_sha256
from doppel.twin.engine import run_windows as v1_windows
from test_shadow_scenarios import S, E, NS, _book, _Fair, _ref, _taker, _tape, SimConfig


def fixture(*, loss_per_day=1000, opening="published", start=S):
    genome = _taker()
    genome = replace(genome, risk=replace(genome.risk, max_open_windows=1, max_loss_per_day=loss_per_day))
    items = [(_tape([_book(-100, [(0.5, 25)], start=t)], start=t), _ref(t))
             for t in (start, start + 300)]
    return genome, items, SimConfig(opening=opening)


def features(genome, ref, cfg):
    return _Fair(genome, ref)


def zero_delay(items):
    return [(wt, ref, (v2.Boundary(wt.end * NS, ref.ptb, ref.settle),)) for wt, ref in items]


@pytest.mark.parametrize("start", [S, S // 86400 * 86400 + 86400 - 300])
@pytest.mark.parametrize("opening", ["published", "received_raw"])
def test_zero_delay_preserves_serialized_windows_and_result_digest(start, opening):
    genome, items, cfg = fixture(start=start, opening=opening)
    old = v1_windows(genome, items, cfg, features_factory=features)
    new = v2.run_windows(genome, zero_delay(items), cfg, features_factory=features)
    old_bytes, new_bytes = orjson.dumps(old), orjson.dumps(new.windows)
    assert old_bytes == new_bytes
    assert hashlib.sha256(old_bytes).digest() == hashlib.sha256(new_bytes).digest()
    assert [w["contracts"] for w in new.windows] == [10, 10]


@pytest.mark.parametrize("opening", ["published", "received_raw"])
def test_zero_delay_preserves_paper_vs_twin_fixture(tmp_path, opening):
    from test_paper import S as PAPER_S, Tape, maker, market, twin_records
    g = maker()
    tape = Tape(tmp_path / "tape", market(3))
    tape.until(10**20)
    tape.close()
    cfg = SimConfig(opening=opening)
    items, expected, _ = twin_records(tape.root, g, PAPER_S, PAPER_S + 900, cfg)
    assert any(row.get("n_fills") for row in expected)
    actual = v2.run_windows(g, zero_delay(items), cfg).windows
    assert orjson.dumps(actual) == orjson.dumps(expected)


def test_late_receipt_holds_slot_and_missing_receipt_blocks_run_statistics():
    genome, items, cfg = fixture()
    rows = zero_delay(items)
    old = v1_windows(genome, items, cfg, features_factory=features)
    rows[0] = (*items[0], (v2.Boundary((E + 10) * NS, 100, 101),))
    result = v2.run_windows(genome, rows, cfg, features_factory=features)
    assert [r["contracts"] for r in old] == [10, 10]
    assert [r["contracts"] for r in result.windows] == [10, 0]
    assert result.cash_events[0][1] == (E + 10) * NS
    rows[0] = (*items[0], ())
    missing = v2.run_windows(genome, rows, cfg, features_factory=features)
    assert [r["contracts"] for r in missing.windows] == [10, 0]
    assert missing.windows[0]["status"] == "UNMEASURED" and missing.windows[0]["net_usd"] is None
    assert missing.unresolved == [items[0][0].slug]


def test_revision_books_cash_when_received_without_rewriting_previous_result():
    g, items, cfg = fixture(loss_per_day=1)
    rows = zero_delay(items)
    rev = v2.Boundary((E + 10) * NS, 100, 101)
    rows[0] = (*items[0], (v2.Boundary(E * NS, 100, 99), rev))
    later = v2.run_windows(g, rows, cfg, features_factory=features)
    assert later.windows[0]["outcome"] == 0
    assert later.windows[1]["stood_down"]
    assert later.cash_events[1] == (items[0][0].slug, rev.receipt_ns, 10)
    immediate = v2.Boundary(E * NS, 100, 101)
    rows[0] = (*items[0], (immediate,))
    assert not v2.run_windows(g, rows, cfg, features_factory=features).windows[1]["stood_down"]


def test_distinct_evaluator_hash_and_protocol_binding():
    assert code_sha256() == "c2d01f506f6dcb32ab935df3632e500b798bab5444779c910a7a683e0f3d25e4"
    original = v1.protocol_binding(v1.RECEIVED_RAW_OPENING)
    upgraded = v2.protocol_binding()
    assert upgraded["name"] == original["name"]
    assert (upgraded["version"], original["version"]) == (2, 1)
    assert upgraded["code_sha256"] != original["code_sha256"]


def test_sealed_v2_entry_rejects_v1_binding_before_reading_tape(tmp_path):
    from doppel.strategy.genome import to_dict
    registration = {"genome": to_dict(_taker()), "eval_window": {"start_s": S, "end_s": E}}
    with pytest.raises(ValueError, match="not bound to the installed v2"):
        v2.replay_snapshot(tmp_path, None, registration, binding=v1.protocol_binding(v1.RECEIVED_RAW_OPENING))


def test_missing_receipt_propagates_to_evaluator_verdict(monkeypatch, tmp_path):
    pending = v2.Replay(unresolved=["unsettled-market"])
    monkeypatch.setattr(v2, "replay_snapshot", lambda *args, **kwargs: (pending, {"protocol": {"version": 2}}))
    result = v2.evaluate(tmp_path, None, {})
    assert result == {"decision": "UNMEASURED", "p_value": None, "evaluation": {"protocol": {"version": 2}}}


def test_post_close_markout_waits_for_settlement_receipt():
    genome, items, cfg = fixture()
    rows = zero_delay(items)
    rows[0] = (*items[0], (v2.Boundary((E + 10) * NS, 100, 101),))
    cfg = replace(cfg, markouts_s=(300, 320))
    result = v2.run_windows(genome, rows, cfg, features_factory=features)
    fill = result.windows[0]["fills"][0]
    assert fill["markout_c"]["300"] is None
    assert fill["markout_c"]["320"] == 50


def test_adapted_v2_executes_lot_grid_latency_full_depth_and_fee():
    from doppel.lab.pmus_adaptation import VenueTerms, adapt_genome
    from doppel.lab.xvenue import API_COEF, API_REBATE, PmusOrderFees
    from doppel.tape.universe import pmus_slug

    src = _taker(slip=5)
    src = replace(src, universe=replace(src.universe, venue="intl_sim"))
    terms = VenueTerms(.05, 2, 2, 520_000_001, "a" * 64, "b" * 64, "c" * 64)
    genome = adapt_genome(src, terms)
    tape = _tape([_book(-100, [(0.502, 20)]), _book(400, [(0.54, 3), (0.55, 5), (0.56, 20)])])
    tape = replace(tape, slug=pmus_slug("btc", "5m", S), stream="pmus_ws_5m")
    ref = _ref()
    rows = zero_delay([(tape, ref)])
    run = v2.run_windows(genome, rows, features_factory=features, scorer_offset_s=1)
    fills = run.windows[0]["fills"]
    assert [(row["px"], row["qty"]) for row in fills] == [(0.54, 2), (0.55, 4)]
    assert run.windows[0]["first_fill_ns"] == S * NS + terms.latency_upper_ns
    assert [row["t"] for row in fills] == [0.520, 0.520]
    fees = PmusOrderFees()
    assert [row["fee"] for row in fills] == [fees.charge(row["px"], row["qty"], coef=API_COEF, rebate=API_REBATE)
                                              for row in fills]
    assert [row.book_received_ns for row in run.observations] == [S * NS + 400_000_000]
    missing = v2.run_windows(genome, zero_delay([(replace(tape, slug="unknown"), ref)]),
                             features_factory=features, scorer_offset_s=1)
    assert missing.windows[0]["excluded"] == "no_mapped_pmus_contract"
    assert not missing.observations


def test_adapted_paper_and_replay_reach_the_same_eleventh_book_level(tmp_path):
    from doppel.lab.pmus_adaptation import VenueTerms, adapt_genome
    from doppel.paper.inputs import LiveWindow
    from doppel.paper.runtime import PaperRuntime, State
    from doppel.paper.shadow import ShadowSession
    from test_paper import _md

    src = _taker(slip=5)
    intl = replace(src, universe=replace(src.universe, venue="intl_sim"),
                   taker=(replace(src.taker[0], size=11),))
    terms = VenueTerms(.01, 1, 1, 810_000_001, "a" * 64, "b" * 64, "c" * 64)
    genome = adapt_genome(intl, terms)
    cfg = SimConfig()
    paper = PaperRuntime(genome, tmp_path / "tape", tmp_path / "journal", cfg=cfg)
    paper._shadow = ShadowSession("a" * 64, 10**20, "b" * 64, holdout_sha256="c" * 64)
    paper.st = State((S - 2) * NS, S, {}, {})
    window = LiveWindow("btc", "5m", S, genome, cfg, paper.st.ref, evaluator_v2=True)
    paper.st.windows[window.slug] = window
    doc = _md(window.slug, .48, .50, 0)
    doc["marketData"]["offers"] = [{"px": {"value": f"{.50 + i * .001:.3f}"}, "qty": "1"} for i in range(11)]
    paper._route("pmus_ws_5m", {"tw": S * NS - 100_000_000, "raw": orjson.dumps(doc)}, (S - 2) * NS)
    assert cfg.depth_levels == 10 and len(window.wt.books[0].asks) == 11
    assert window.sim.cfg.latency_ns == terms.latency_upper_ns
    window.sim.advance((S + 1) * NS)
    replay = v2.run_windows(genome, zero_delay([(window.wt, _ref())]), cfg, scorer_offset_s=1).windows[0]
    fill_keys = ("px", "qty", "fee")
    assert len(window.sim.fills) == len(replay["fills"]) == 11
    assert [[row[k] for k in fill_keys] for row in window.sim.fills] == [
        [row[k] for k in fill_keys] for row in replay["fills"]]
    expected_ns = S * NS + terms.latency_upper_ns
    assert {row["t_ns"] for row in window.sim.fills} == {expected_ns}
    assert replay["first_fill_ns"] == expected_ns


def test_adapted_v2_refuses_unclaimed_tape_read(monkeypatch, tmp_path):
    from doppel.lab.pmus_adaptation import VenueTerms, adapt_genome
    from doppel.strategy.genome import to_dict

    source = _taker()
    g = adapt_genome(replace(source, universe=replace(source.universe, venue="intl_sim")),
                     VenueTerms(.01, 1, 1, 1, "a" * 64, "b" * 64, "c" * 64))
    monkeypatch.setattr(v1, "evaluation_inputs", lambda *_: pytest.fail("opened market files before verification"))
    registration = {"genome": to_dict(g), "eval_window": {"start_s": S, "end_s": E}}
    with pytest.raises(ValueError, match="signed freeze and durable pre-read claim"):
        v2.replay_snapshot(tmp_path, None, registration, binding=v2.protocol_binding())


def test_adapted_edge_features_use_rounded_rebated_fee_without_mutating_public_inputs():
    from doppel.lab.pmus_adaptation import VenueTerms, adapt_genome
    from doppel.lab.pmus_execution import AdaptedExecution
    from doppel.lab.xvenue import API_COEF, API_REBATE, pmus_fee

    src = _taker()
    intl = replace(src, universe=replace(src.universe, venue="intl_sim"))
    policy = AdaptedExecution.for_genome(adapt_genome(
        intl, VenueTerms(.01, 1, 1, 500_000_000, "a" * 64, "b" * 64, "c" * 64),
    ))
    features = {"fair_up": 0.6, "edge_buy_up_c": -99.0}
    book = _book(-100, [(0.55, 30)])
    evaluated = policy.features(features, book, 25)
    assert features["edge_buy_up_c"] == -99.0
    fee = pmus_fee(.55, 25, coef=API_COEF, rebate=API_REBATE)
    assert evaluated["edge_buy_up_c"] == pytest.approx(100 * (.6 - .55 - fee / 25))
