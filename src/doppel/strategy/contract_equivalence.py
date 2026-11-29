"""Signed Contract-Equivalence Manifest Gate for Cross-Venue Arb & Brain Transfer.

Prevents catastrophic resolution-rule mismatches (different oracle source, tie-break rule,
or settlement averaging window) before admitting any S6 cross-venue arb or cross-market
brain-transfer genome (ETH/SOL 5m-15m, Kalshi macro/sports) to Shadow.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Mapping

import orjson

SCHEMA = "doppel.contract-equivalence/v1"
REQUIRED_KEYS = frozenset(
    (
        "schema",
        "market_family",
        "primary_venue",
        "hedge_venue",
        "oracle_source",
        "settlement_rule",
        "tie_break_rule",
        "settlement_window_s",
        "verified_by",
        "verified_at_ns",
    )
)


@dataclass(frozen=True)
class ContractEquivalenceManifest:
    sha256: str
    market_family: str
    primary_venue: str
    hedge_venue: str
    oracle_source: str
    settlement_rule: str
    tie_break_rule: str
    settlement_window_s: int
    verified_by: str
    verified_at_ns: int


def canonical_manifest_bytes(doc: Mapping[str, object]) -> tuple[bytes, str]:
    raw = orjson.dumps(dict(doc), option=orjson.OPT_SORT_KEYS) + b"\n"
    return raw, hashlib.sha256(raw).hexdigest()


def verify_contract_equivalence(
    raw: bytes,
    expected_sha256: str,
    *,
    required_family: str | None = None,
    required_venues: tuple[str, str] | None = None,
) -> ContractEquivalenceManifest:
    """Validate canonical bytes, SHA-256 integrity, and exact contract-equivalence fields."""
    digest = hashlib.sha256(raw).hexdigest()
    if digest != expected_sha256:
        raise ValueError("contract equivalence manifest SHA-256 mismatch")
    doc = orjson.loads(raw)
    if not isinstance(doc, dict) or set(doc) != REQUIRED_KEYS:
        raise ValueError("contract equivalence manifest missing or extra keys")
    canonical = orjson.dumps(doc, option=orjson.OPT_SORT_KEYS)
    if raw not in (canonical, canonical + b"\n"):
        raise ValueError("contract equivalence manifest is not canonical JSON")
    if doc["schema"] != SCHEMA:
        raise ValueError("unsupported contract equivalence manifest schema")

    str_fields = (
        "market_family",
        "primary_venue",
        "hedge_venue",
        "oracle_source",
        "settlement_rule",
        "tie_break_rule",
        "verified_by",
    )
    for k in str_fields:
        if not isinstance(doc[k], str) or not doc[k].strip():
            raise ValueError(f"invalid or empty string field: {k}")

    win_s = doc["settlement_window_s"]
    ts_ns = doc["verified_at_ns"]
    if type(win_s) is not int or win_s <= 0:
        raise ValueError("settlement_window_s must be a positive integer")
    if type(ts_ns) is not int or ts_ns <= 0:
        raise ValueError("verified_at_ns must be a positive integer")

    if required_family is not None and doc["market_family"] != required_family:
        raise ValueError(f"manifest family {doc['market_family']} != required {required_family}")
    if required_venues is not None and (doc["primary_venue"], doc["hedge_venue"]) != required_venues:
        raise ValueError("manifest venue pair does not match required venues")

    return ContractEquivalenceManifest(
        sha256=digest,
        market_family=doc["market_family"],
        primary_venue=doc["primary_venue"],
        hedge_venue=doc["hedge_venue"],
        oracle_source=doc["oracle_source"],
        settlement_rule=doc["settlement_rule"],
        tie_break_rule=doc["tie_break_rule"],
        settlement_window_s=win_s,
        verified_by=doc["verified_by"],
        verified_at_ns=ts_ns,
    )
