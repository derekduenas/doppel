"""Tests for Phase 1 Oracle-Relative Meta-Oracle, Boundary Quarantine & Mistake Pruning."""

from __future__ import annotations

import math

import numpy as np
import orjson

from doppel.lab.meta_oracle import (
    SCHEMA_META,
    OperatorModel,
    build_meta_oracle,
    export_shadow_probability_v2,
    oracle_relative_prob,
    prune_losing_regimes,
)
from doppel.strategy.genome import Genome, MakerRule, Source, Universe
from doppel.strategy.shadow_probability import SCHEMA_V2, parse_probability


def _sample_genome() -> Genome:
    return Genome(
        name="meta-oracle-test",
        universe=Universe(venue="pmus"),
        mode="maker",
        source=Source(kind="manual"),
        maker=MakerRule(),
    )


def test_oracle_relative_prob_quarantines_final_60s_basis_divergence() -> None:
    # Outside final 60s: residual is applied even if Chainlink vs BRTI diverges.
    p_outside, q_outside = oracle_relative_prob(
        0.50, 0.8, tte_s=90.0, chainlink_up_c=52.0, cf_brti_up_c=50.0
    )
    assert not q_outside
    assert p_outside > 0.65

    # Inside final 60s with >0.5c divergence: residual is quarantined, returning pure US CF-BRTI fair.
    p_inside, q_inside = oracle_relative_prob(
        0.50, 0.8, tte_s=45.0, chainlink_up_c=50.8, cf_brti_up_c=50.0
    )
    assert q_inside
    assert math.isclose(p_inside, 0.50, abs_tol=1e-9)

    # Inside final 60s with <=0.5c divergence: residual is allowed.
    p_tight, q_tight = oracle_relative_prob(
        0.50, 0.8, tte_s=45.0, chainlink_up_c=50.3, cf_brti_up_c=50.0
    )
    assert not q_tight
    assert p_tight > 0.65


def test_prune_losing_regimes_drops_negative_wallet_only_classes() -> None:
    trades = [
        {"regime": "late_whipsaw", "net_markout_c": -1.5} for _ in range(12)
    ] + [
        {"regime": "mid_trend", "net_markout_c": 2.1} for _ in range(12)
    ] + [
        {"regime": "tiny_sample", "net_markout_c": -5.0} for _ in range(3)
    ]
    res = prune_losing_regimes(trades, min_trades=10)
    assert res["pruned_regimes"] == ["late_whipsaw"]
    assert set(res["kept_regimes"]) == {"mid_trend", "tiny_sample"}


def test_build_meta_oracle_selects_orthogonal_positive_skill_and_exports_v2() -> None:
    rng = np.random.default_rng(7)
    n = 400
    base = np.full(n, 0.5)
    # Two orthogonal latent signals (s1 and s2) driving outcomes.
    s1 = rng.normal(0.0, 1.0, n)
    s2 = rng.normal(0.0, 1.0, n)
    true_p = 1.0 / (1.0 + np.exp(-(0.9 * s1 + 0.7 * s2)))
    y = (rng.uniform(0.0, 1.0, n) < true_p).astype(int).tolist()

    p_op1 = (1.0 / (1.0 + np.exp(-0.8 * s1))).tolist()
    p_op1_clone = (1.0 / (1.0 + np.exp(-0.35 * s1))).tolist()  # ~1.0 corr with op1, weaker -> must be rejected
    p_op2 = (1.0 / (1.0 + np.exp(-0.7 * s2))).tolist()  # orthogonal to op1 -> must be kept
    p_bad = (1.0 / (1.0 + np.exp(0.6 * s1))).tolist()  # anti-skill -> must be rejected

    meta = build_meta_oracle(
        [
            OperatorModel("op_1", 0.0, {"brti_move_5s": 0.4, "tau_s": -0.001}, p_op1, y, base.tolist()),
            OperatorModel("op_1_clone", 0.0, {"brti_move_5s": 0.35}, p_op1_clone, y, base.tolist()),
            OperatorModel("op_2", 0.05, {"spread_c": -0.2, "tte_s": 0.002}, p_op2, y, base.tolist()),
            OperatorModel("op_bad", 0.0, {"brti_move_5s": -0.3}, p_bad, y, base.tolist()),
        ],
        max_corr=0.30,
    )
    assert meta["schema"] == SCHEMA_META
    assert meta["status"] == "READY"
    selected_ids = [s["operator_id"] for s in meta["selected"]]
    assert set(selected_ids) == {"op_1", "op_2"}
    rejected_reasons = {r["operator_id"]: r["reason"] for r in meta["rejected"]}
    assert rejected_reasons["op_1_clone"] == "correlated_with_selected_operator"
    assert rejected_reasons["op_bad"] in ("non_positive_selection_half_skill", "non_positive_oos_logloss_skill")

    # Export to canonical shadow-probability/v2 and verify parse_probability accepts it.
    genome = _sample_genome()
    raw, digest = export_shadow_probability_v2(
        meta,
        genome_id=genome.id,
        fit_end_ns=1_700_000_000_000_000_000,
        fit_sha256="a" * 64,
        offset_s=120,
    )
    parsed = parse_probability(
        orjson.loads(raw), digest, genome, before_ns=1_700_000_100_000_000_000
    )
    assert parsed.schema == SCHEMA_V2
    assert parsed.offset_s == 120
    pred = parsed.predict_at(
        {"brti_move_5s": 1.0, "spread_c": 2.0}, tau_s=120.5, tte_s=179.5
    )
    assert pred is not None and 0.0 < pred < 1.0
