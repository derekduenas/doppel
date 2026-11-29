"""Tests for DOPPEL v4 Genome v2 (hybrid + meta-oracle-v2) and Evaluator v2 fixes."""

from __future__ import annotations

from doppel.strategy.genome import (
    SCHEMA_VERSION_V2,
    Condition,
    FairModel,
    Genome,
    MakerRule,
    Source,
    TakerRule,
    Universe,
    from_dict,
    to_dict,
    validate,
)


def test_genome_v2_hybrid_roundtrip_validation_and_actions() -> None:
    g = Genome(
        name="v4-hybrid-meta-oracle",
        universe=Universe(venue="pmus"),
        mode="hybrid",
        source=Source(kind="compose", mechanism="meta_oracle_v2"),
        fair=FairModel(name="meta-oracle-v2", probability_sha256="a" * 64),
        taker=(
            TakerRule(
                side="up",
                when=(Condition("edge_buy_up_c", ">=", 2.0),),
                size=25.0,
            ),
        ),
        maker=MakerRule(
            quote_ref="meta_oracle",
            half_spread_c=2.0,
            min_edge_vs_fair_c=2.0,
            size=25.0,
            liquidity_reward_optimize=True,
            cancel_on_toxic_lead_c=1.25,
        ),
        schema_version=SCHEMA_VERSION_V2,
    )
    assert validate(g) == []
    restored = from_dict(to_dict(g))
    assert restored.id == g.id
    assert restored.mode == "hybrid"
    assert restored.fair.name == "meta-oracle-v2"

    x = {
        "tau_s": 60.0,
        "tte_s": 240.0,
        "fair_up": 0.50,
        "meta_fair_up": 0.54,
        "edge_buy_up_c": 3.0,
        "inventory_up": 0.0,
    }
    assert len(restored.taker_actions(x)) == 1
    bid, ask = restored.maker_quotes(x)
    assert bid is not None and ask is not None
    # Ref is meta_fair_up (54c) +/- 2c -> bid=52c, ask=56c; min_edge vs fair_up (50c) clamps bid<=48c.
    assert bid == 48
    assert ask == 56
