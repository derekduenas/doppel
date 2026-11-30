"""Tests for DOPPEL v4 Predatory Leaderboard Genome Pack."""

from __future__ import annotations

import pytest

from doppel.hybrid.genome_v2 import from_dict_v2, to_dict_v2, validate_v2
from doppel.hybrid.sweep_pack import (
    PMUS_REBATED_TAKER_FEE_COEF,
    TRIAGE_WALLETS,
    build_sweep_genome_pack,
)


def test_sweep_genome_pack_validates_roundtrips_and_fires_signals() -> None:
    meta_sha = "a" * 64
    pack = build_sweep_genome_pack(meta_sha)
    assert len(pack) == 3

    by_name = {g.name: g for g in pack}
    assert set(by_name) == {
        "hyp-sweep-reload-meta",
        "hyp-endgame-brti-3x",
        "hyp-flow-fade-ratchet",
    }

    for g in pack:
        assert validate_v2(g) == []
        rt = from_dict_v2(to_dict_v2(g))
        assert rt.id == g.id
        assert g.costs.taker_fee_coef == pytest.approx(PMUS_REBATED_TAKER_FEE_COEF)
        assert g.source.wallets == TRIAGE_WALLETS

    # Sweep-and-Reload + Donor Ratchet are hybrid Meta-Oracle genomes with LR optimization.
    for name in ("hyp-sweep-reload-meta", "hyp-flow-fade-ratchet"):
        g = by_name[name]
        assert g.mode == "hybrid"
        assert g.requires_meta_oracle() is True
        assert g.maker is not None
        assert g.maker.liquidity_reward_optimize is True
        assert g.maker.cancel_on_toxic_lead_c is not None

    # Endgame BRTI Lock fires 3x size (75 contracts) only inside final 40s.
    endgame = by_name["hyp-endgame-brti-3x"]
    assert endgame.mode == "taker"
    assert endgame.requires_meta_oracle() is False
    late_x = {"tau_s": 275.0, "tte_s": 25.0, "edge_buy_up_c": 2.1, "edge_buy_down_c": -3.0, "fair_up": 0.82}
    actions = endgame.taker_actions(late_x)
    assert len(actions) == 1
    assert actions[0].side == "up"
    assert actions[0].size == 75.0

    early_x = {**late_x, "tau_s": 180.0, "tte_s": 120.0}
    assert endgame.taker_actions(early_x) == []


def test_sweep_genome_pack_rejects_invalid_meta_sha() -> None:
    with pytest.raises(ValueError, match="probability_sha256"):
        build_sweep_genome_pack("not-a-valid-sha256")


def test_every_pack_genome_is_marked_hypothesis_only() -> None:
    assert all(g.evidence.get("hypothesis_only") is True for g in build_sweep_genome_pack("ab" * 32))
