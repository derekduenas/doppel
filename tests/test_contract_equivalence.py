"""Tests for ContractEquivalenceManifest verification."""

from __future__ import annotations

import pytest

from doppel.strategy.contract_equivalence import (
    SCHEMA,
    canonical_manifest_bytes,
    verify_contract_equivalence,
)


def test_contract_equivalence_verifies_canonical_manifest_and_rejects_mismatch() -> None:
    doc = {
        "schema": SCHEMA,
        "market_family": "btc_5m_binary",
        "primary_venue": "pmus",
        "hedge_venue": "kalshi",
        "oracle_source": "CF Benchmarks BRTI 60s simple average [T-60s, T)",
        "settlement_rule": "Up resolves YES iff final_avg >= open_price",
        "tie_break_rule": "exact_tie_resolves_up",
        "settlement_window_s": 60,
        "verified_by": "owner_ed25519",
        "verified_at_ns": 1_795_974_400_000_000_000,
    }
    raw, digest = canonical_manifest_bytes(doc)
    manifest = verify_contract_equivalence(
        raw, digest, required_family="btc_5m_binary", required_venues=("pmus", "kalshi")
    )
    assert manifest.sha256 == digest
    assert manifest.settlement_window_s == 60

    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        verify_contract_equivalence(raw, "0" * 64)

    with pytest.raises(ValueError, match="family"):
        verify_contract_equivalence(raw, digest, required_family="eth_5m_binary")
