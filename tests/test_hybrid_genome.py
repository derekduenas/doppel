"""End-to-end tests for DOPPEL v4 Genome v2, Evaluator v2, Replay Continuity & Meta-Oracle Wiring."""

from __future__ import annotations

import hashlib

import numpy as np
import orjson
import pytest

from doppel.strategy.genome import Condition, Source, TakerRule, Universe
from doppel.strategy.shadow_probability import SCHEMA_V2, ShadowProbability
from doppel.twin.cli import code_sha256 as code_sha256_v1
from doppel.twin.features import FeatureConfig, Features, WindowRef
from doppel.twin.tape import NS, Book, Trade, WindowTape
from doppel.hybrid import (
    PROTOCOL_NAME,
    PROTOCOL_VERSION,
    SCHEMA_VERSION_V2,
    FairModelV2,
    GenomeV2,
    MakerRuleV2,
    code_sha256_hybrid,
    evaluate_v2_decision,
    exclusion_v2,
    from_dict_v2,
    protocol_sketch,
    to_dict_v2,
    validate_v2,
)


def test_sketch_never_claims_the_preregistered_evaluator_name() -> None:
    assert code_sha256_v1() == "c2d01f506f6dcb32ab935df3632e500b798bab5444779c910a7a683e0f3d25e4"
    p = protocol_sketch()
    assert p["name"] == PROTOCOL_NAME == "hybrid-decision-sketch" and p["version"] == PROTOCOL_VERSION == 0
    assert "received-raw-opening" not in p["name"]
    assert p["code_sha256"] == code_sha256_hybrid() != code_sha256_v1()


def test_sketch_hash_covers_only_its_own_two_files() -> None:
    import doppel.hybrid.decision as d
    assert d._HASHED == ("decision.py", "genome_v2.py")


def test_hybrid_genome_rejected_on_incomplete_trade_feed_just_like_maker() -> None:
    wt = WindowTape(
        slug="btc-5m-100",
        asset="btc",
        horizon="5m",
        start=1000,
        end=1300,
        source="ws",
        stream="pmus_ws_5m",
        books=[],
        trades=[Trade(tw=1010 * NS, t_exch=1010 * NS, price=0.50, qty=10.0, aggressor="buy")],
        gaps=[],
        stats={"trade_coverage": 0.10, "venue_volume": 100.0},
    )
    ref = WindowRef(asset="btc", start=1000, end=1300, ptb=90000.0, settle=90100.0)

    g_maker = GenomeV2(
        name="m",
        universe=Universe(venue="pmus"),
        mode="maker",
        source=Source(kind="manual"),
        maker=MakerRuleV2(),
    )
    g_hybrid = GenomeV2(
        name="h",
        universe=Universe(venue="pmus"),
        mode="hybrid",
        source=Source(kind="manual"),
        taker=(TakerRule(side="up", when=(Condition("edge_buy_up_c", ">=", 2.0),), size=10.0),),
        maker=MakerRuleV2(),
    )
    assert exclusion_v2(g_maker, wt, ref) == "incomplete_trade_feed"
    assert exclusion_v2(g_hybrid, wt, ref) == "incomplete_trade_feed"


def test_meta_oracle_v2_drives_real_feature_pipeline_with_zero_silent_fallback() -> None:
    # Build a real ShadowProbability v2 model.
    raw = orjson.dumps(
        {
            "schema": SCHEMA_V2,
            "genome_id": "placeholder",
            "fit_end_ns": 100,
            "fit_sha256": "b" * 64,
            "intercept": 0.4,
            "weights": {"spread_c": 0.05, "tau_s": 0.001},
        },
        option=orjson.OPT_SORT_KEYS,
    ) + b"\n"
    digest = hashlib.sha256(raw).hexdigest()
    model = ShadowProbability(
        sha256=digest,
        offset_s=None,
        intercept=0.4,
        weights=(("spread_c", 0.05), ("tau_s", 0.001)),
        schema=SCHEMA_V2,
    )

    g = GenomeV2(
        name="v4-hybrid-meta-oracle",
        universe=Universe(venue="pmus"),
        mode="hybrid",
        source=Source(kind="compose", mechanism="meta_oracle_v2"),
        fair=FairModelV2(name="meta-oracle-v2", probability_sha256=digest),
        taker=(TakerRule(side="up", when=(Condition("edge_buy_up_c", ">=", 2.0),), size=25.0),),
        maker=MakerRuleV2(
            quote_ref="meta_oracle",
            half_spread_c=2.0,
            min_edge_vs_fair_c=2.0,
            size=25.0,
            liquidity_reward_optimize=True,
            cancel_on_toxic_lead_c=1.25,
        ),
        schema_version=SCHEMA_VERSION_V2,
    )
    assert validate_v2(g) == []
    assert from_dict_v2(to_dict_v2(g)).id == g.id

    # Build real Features.at(...) output (does NOT contain hand-injected meta_fair_up).
    raw_brti = np.full(600, 90000.0, dtype=float)
    raw_brti[-10:] = 90005.0
    ref = WindowRef(asset="btc", start=1000, end=1300, ptb=90000.0, settle=90005.0, raw_t0=650, raw=raw_brti)
    book = Book(tw=1060 * NS, bids=[(0.48, 100.0)], asks=[(0.50, 100.0)], open=True)
    base_x = Features(g, ref, FeatureConfig(opening="published")).at(1060, book, 0.0)  # type: ignore[arg-type]
    assert "meta_fair_up" not in base_x

    # Without the sealed model, must raise (never silently fall back to fair-v1!).
    with pytest.raises(ValueError, match="requires a loaded ShadowProbability"):
        evaluate_v2_decision(g, base_x, book, meta_model=None)

    # With the sealed model, drives both taker edge & maker quotes from model.predict_at(...).
    dec = evaluate_v2_decision(g, base_x, book, meta_model=model)
    assert dec.meta_fair_up is not None and dec.meta_fair_up > 0.60
    assert dec.taker_rules_fired == 1
    assert dec.maker_bid_c is not None and dec.maker_ask_c is not None
