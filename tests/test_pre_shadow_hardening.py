import copy

import numpy as np
import pytest

from doppel.lab import inversion, promotion, rulefit, shadow_replay_export, shadow_scenarios, xvenue
from doppel.paper.watchdog import ShadowWatchdog
from test_paper_watchdog import model
from test_shadow_admission import Bundle
from test_shadow_scenarios import S, E, NS, _ref, _taker, _book, _tape, _Fair, SimConfig


def test_development_is_invariant_to_holdout_perturbation():
    rows = inversion.scripted_rows("taker", 17, windows=20)
    first = inversion.invert(rows, venue="pmus", n_boot=3)
    altered = copy.deepcopy(rows)
    cut = round(20 * inversion.FIT_SHARE)
    development = [r for r in altered if int(r["window"][1:]) < cut]
    holdout = [r for r in altered if int(r["window"][1:]) >= cut]
    for i, row in enumerate(holdout):
        row["inv"] = 25000
        if row["action"] == "take":
            row["size"] = 500
        if i % 3 == 0:
            row.pop("lead")
    after = inversion.invert(development + holdout[::-1], venue="pmus", n_boot=3)
    for key in ("features", "coefficients", "sampling_intercept", "belief_bias_logit"):
        assert after[key] == first[key]
    for key in ("reference_size_for_passes", "observed_max_position", "development_sample_sha256"):
        assert after["sampling"][key] == first["sampling"][key]


@pytest.mark.parametrize("filename", ["genome.json", "probability.json"])
def test_missing_signed_executable_or_scorer(tmp_path, filename):
    b = Bundle(tmp_path)
    b.approval["files"].pop(filename, None)
    b.sign()
    b.reject("REJECT_UNMEASURED_GATE")


def test_layer5b_alone_cannot_measure_wallet_timing(tmp_path):
    b = Bundle(tmp_path, taker=True)
    b.approval["files"].pop("wallet-timing.json", None)
    b.sign()
    b.reject("REJECT_UNMEASURED_GATE")


@pytest.mark.parametrize("delay", [None, 85])
def test_exposure_survives_close_without_received_outcome(delay):
    cell = shadow_scenarios._Cell("api_live_rebated", 25)
    g = _taker()
    ref = _ref()
    wt = _tape([_book(-100, [(0.5, 25)])])
    receipt = None if delay is None else (E + delay) * NS
    cell.simulate(g, wt, ref, SimConfig(), _Fair(g, ref), None, outcomes=[] if receipt is None else [(receipt, 1)])
    assert cell.open_spans[0][1] == receipt
    assert cell.summaries[0]["settlement_ns"] == receipt
    assert (cell.summaries[0]["net_c"] is None) == (receipt is None)


def test_watchdog_warmup_is_explicitly_unarmed():
    monitor = ShadowWatchdog(model(), _taker().id)
    assert monitor.snapshot()["status"] == "UNARMED"


def test_cumulative_order_rounding_before_rebate():
    order = xvenue.PmusOrderFees()
    fills = [order.charge(.5, 1, coef=.0695, rebate=.70) for _ in range(3)]
    assert fills == [.006, .003, .006]
    assert xvenue.kalshi_fee(.5, 100, multiplier=.5) == .88


def test_verified_zero_trials_do_not_compete_in_pbo():
    a = np.random.default_rng(42).normal(size=(2, 48))
    _, expected, _ = promotion.canonical_trial_statistics(a)
    _, actual, stats = promotion.canonical_trial_statistics([*a, np.zeros(48)], abstentions={2})
    assert actual == expected
    assert stats[2]["trial_count"] == 3 and stats[2]["bootstrap_p"] == 1


def test_zero_return_with_entry_attempt_is_not_verified_no_entry():
    row = {"eligible": True, "decisions": 5, "n_fills": 0, "net_c": 0, "stood_down": False,
           "taker": dict.fromkeys(("attempts", "no_book", "risk_blocked", "empty_side"), 0),
           "maker": dict.fromkeys(("placed", "post_only_rejects", "no_book_rejects", "closed", "self_cross", "no_fair"), 0)}
    assert shadow_replay_export.verified_no_entry([row])
    row["taker"]["attempts"] = 1
    assert not shadow_replay_export.verified_no_entry([row])


def test_late_print_belongs_to_execution_cell():
    assert rulefit.taker_cell_second({"execution_ns": 109_900_000_000, "tw": 111 * NS}) == 100
    assert rulefit.taker_cell_second({"execution_ns": None, "tw": 111 * NS}) is None
    assert rulefit.taker_cell_second({"execution_ns": 112 * NS, "tw": 111 * NS}) is None


def test_later_boundary_revision_does_not_change_earlier_risk_decision():
    store = shadow_scenarios.RefStore(".")
    store._bounds["btc"] = {S - 1: ((S * NS, 100.),), E - 1: (((E + 1) * NS, 101.),)}
    initial = shadow_scenarios.boundary_outcomes(store, "btc", S, E)
    store._bounds["btc"][E - 1] += (((E + 90) * NS, 99.),)
    assert initial == [((E + 1) * NS, 1)]
    assert shadow_scenarios.boundary_outcomes(store, "btc", S, E) == [*initial, ((E + 90) * NS, 0)]


def test_wallet_timing_requires_bounded_actual_candidate_events(tmp_path):
    import orjson
    from test_shadow_admission import write
    b = Bundle(tmp_path, taker=True)
    p = b.bundle / "wallet-timing.json"
    doc = orjson.loads(p.read_bytes())
    doc["executions"][0]["earliest_ns"] = None
    b.approval["files"][p.name] = write(p, doc)
    b.sign()
    b.reject("REJECT_UNMEASURED_GATE")


def test_one_cent_rounding_is_identical_for_shadow_and_epoch():
    from doppel.paper.inputs import LiveWindow, RefLive
    from doppel.paper.epoch import ShadowEpochs
    from doppel.paper.watchdog import realized_promo_net
    from test_paper_watchdog import _book as book
    g = _taker()
    w = LiveWindow("btc", "5m", S, g, SimConfig(), RefLive())
    w.wt.source = "ws"
    w.wt.books = [book(t) for t in range(S * NS - NS, E * NS, NS)]
    w.sim.fills = [{"role": "taker", "t_ns": S * NS, "qty": 1, "px": .5,
                    "markout_c": {"2": 0, "10": 0}} for _ in range(3)]
    w.sim.fill_order_ids = ["one"] * 3
    w.sim.cash, w.sim.inv = -1.5, 3
    actual = realized_promo_net(w, 1)
    assert actual == 1.485
    assert ShadowEpochs.start(g, S, 3).settle(w, {"outcome": 1, "net_c": 999}, inactive=False)["epoch_net_c"] == 100 * actual


def test_export_real_no_entry_and_fixed_control_remain_distinct(tmp_path, monkeypatch):
    import orjson
    from test_shadow_replay_export import RunFixture
    run = RunFixture(tmp_path, monkeypatch, zero_activity=True)
    original = shadow_replay_export.replay_snapshot
    def replay(data, lab, registered, **kwargs):
        rows, evaluation = original(data, lab, registered, **kwargs)
        if registered["genome_id"] != run.bundle.genome.id:
            rows = [{**r, "net_c": 0., "decisions": 300, "n_fills": 0, "stood_down": False,
                     "taker": dict.fromkeys(("attempts", "no_book", "risk_blocked", "empty_side"), 0),
                     "maker": dict.fromkeys(("placed", "post_only_rejects", "no_book_rejects", "closed",
                                             "self_cross", "no_fair"), 0)} for r in rows]
        return rows, evaluation
    monkeypatch.setattr(shadow_replay_export, "replay_snapshot", replay)
    run.run()
    ledger = orjson.loads((run.out / "trials.json").read_bytes())
    indices = promotion.verified_abstentions(ledger, run.input_sha, plan=orjson.loads(run.plan_file.read_bytes()))
    assert indices == {1, 2}
    real, fixed = ledger["trials"][1:]
    assert len(real["abstention"]["panel"]) == len(ledger["windows"])
    assert real["registry_result_sha256"] and fixed["abstention"]["policy_sha256"]


def test_post_execution_book_does_not_relabel_taker_cell():
    from test_rulefit import taker_world
    table = taker_world(lambda mid, fair, frac, rng: [("BUY", int(mid > 50))] if frac > .2 else [])
    for t in table["takes"]:
        second = t["tw"] // NS
        t["execution_ns"] = (second - second % 10 + 9) * NS
        t["tw"] = t["execution_ns"] + NS // 10
    baseline = rulefit.fit_taker(table)
    for t in table["takes"]:
        t["tw"] += NS  # next cell already has a new public book
    assert baseline["takes_in_known_cells"] == len(table["takes"])
    assert rulefit.fit_taker(table) == baseline


def test_unsettled_position_blocks_next_windows_entry_until_receipt():
    from dataclasses import replace
    g = _taker()
    g = replace(g, risk=replace(g.risk, max_open_windows=1))
    for receipt, allowed in ((None, False), (E * NS + 10 * NS, False), (E * NS, True)):
        cell = shadow_scenarios._Cell("api_live_rebated", 25)
        for start in (S, E):
            ref = _ref(start)
            events = [] if receipt is None else [(receipt, 1)]
            wt = _tape([_book(-100, [(0.5, 25)], start=start)], start=start)
            cell.simulate(g, wt, ref, SimConfig(), _Fair(g, ref), None,
                          outcomes=events if start == S else [((start + 300) * NS, 1)])
        assert (cell.summaries[-1]["executed_contracts"] == 25) == allowed


def test_wallet_timing_must_use_the_pinned_plan(tmp_path):
    import orjson
    from test_shadow_admission import write
    b = Bundle(tmp_path, taker=True)
    p = b.bundle / "wallet-timing.json"
    doc = orjson.loads(p.read_bytes())
    doc["plan_sha256"] = "a" * 64
    b.approval["files"][p.name] = write(p, doc)
    b.sign()
    b.reject("REJECT_UNMEASURED_GATE")


def test_single_fill_fee_grid_across_replay_markout_and_shadow():
    from doppel.lab.markout import TIERS, tier_fee_usd
    from doppel.paper.inputs import LiveWindow, RefLive
    from doppel.paper.watchdog import realized_promo_net
    from test_shadow_scenarios import _simulate
    g = _taker()
    for px in (.01, .50, .99):
        for qty in (1, 25, 100, 500):
            tape = _tape([_book(-100, [(px, qty)], bids=((max(.005, px - .01), 1000),))])
            for tier, (coef, rebate) in TIERS.items():
                fee = xvenue.pmus_fee(px, qty, coef=coef, rebate=rebate)
                assert tier_fee_usd(tier, px, qty) == fee
                if tier in shadow_scenarios.FEE_GRID:
                    _, result = _simulate(g, tape, tier=tier, size=qty)
                    assert result["contracts"] == qty and result["fees_usd"] == fee
                if tier == "api_live_rebated":
                    w = LiveWindow("btc", "5m", S, g, SimConfig(), RefLive())
                    w.sim.fills = [{"role": "taker", "px": px, "qty": qty}]
                    w.sim.cash, w.sim.inv = -px * qty, qty
                    assert realized_promo_net(w, 1) == pytest.approx((1 - px) * qty - fee)
