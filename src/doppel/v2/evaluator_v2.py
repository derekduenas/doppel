"""DOPPEL v4 Evaluator v2: Protocol v2, Hybrid Trade-Coverage Gate & Sealed Meta-Oracle Wiring.

Registered under `PROTOCOL_NAME_V2 = "received-raw-opening-v2"` (`PROTOCOL_VERSION_V2 = 2`)
with its own `code_sha256_v2()` so v1 preregistered genomes retain uninterrupted replay
under `code_sha256() == c2d01f50...`.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from pathlib import Path

from ..strategy.genome import fee_c
from ..strategy.shadow_probability import ShadowProbability
from ..twin.cli import code_sha256 as code_sha256_v1
from ..twin.engine import MIN_TRADE_COVERAGE
from ..twin.features import WindowRef
from ..twin.tape import NS, Book, WindowTape
from .genome_v2 import GenomeV2

PROTOCOL_NAME_V2 = "received-raw-opening-v2"
PROTOCOL_VERSION_V2 = 2
_V2_DIR = Path(__file__).resolve().parent


def code_sha256_v2() -> str:
    """Deterministic SHA-256 over Evaluator v2 + Genome v2 + frozen v1 base digest."""
    h = hashlib.sha256()
    h.update(b"v1:" + code_sha256_v1().encode("ascii") + b"\0")
    for path in sorted(_V2_DIR.glob("*.py")):
        h.update(path.name.encode("utf-8") + b"\0" + path.read_bytes())
    return h.hexdigest()


def protocol_v2() -> dict:
    """Canonical protocol descriptor for v2 registry bindings."""
    return {
        "name": PROTOCOL_NAME_V2,
        "version": PROTOCOL_VERSION_V2,
        "code_sha256": code_sha256_v2(),
        "opening_rule": "received_raw",
    }


def exclusion_v2(
    g: GenomeV2,
    wt: WindowTape,
    ref: WindowRef,
    min_cov: float = MIN_TRADE_COVERAGE,
    max_inferred: float = 0.4,
    max_unidentified: float = 0.15,
) -> str | None:
    """Window exclusion gate for Evaluator v2.

    Applies strict maker trade-coverage, gap, overshoot, and inferred-share gates
    whenever a maker leg is active (`mode in ("maker", "hybrid")`), preventing
    hybrid genomes from scoring maker fills on incomplete trade feeds.
    """
    if wt.source == "rest":
        return "stale_rest_diagnostic"
    if wt.source != "ws":
        return "no_ws_coverage"
    if ref.outcome is None:
        return "unsettled"
    if wt.stats.get("rtds_missing"):
        return "no_rtds"
    if g.mode in ("maker", "hybrid"):
        if not wt.has_trade_feed:
            return "no_trade_feed"
        if any(wt.start * NS <= t < wt.end * NS for t in wt.gaps) or (wt.stats.get("trade_gap_events") or 0) > 0:
            return "feed_gap"
        if wt.stats.get("volume_reset"):
            return "volume_reset"
        if (wt.stats.get("trade_coverage") or 0.0) > 1.02:
            return "volume_overshoot"
        if (wt.stats.get("unidentified_share") or 0.0) > max_unidentified:
            return "unidentified_volume_high"
        cov = wt.stats.get("trade_coverage_with_inferred", wt.stats.get("trade_coverage"))
        if (wt.stats.get("inferred_share") or 0.0) > max_inferred:
            return "unprinted_volume_high"
        if cov is None and (wt.stats.get("venue_volume") or 0) > 0:
            return "unknown_trade_coverage"
        if cov is not None and cov < min_cov:
            return "incomplete_trade_feed"
    return None


@dataclass(frozen=True)
class V2Decision:
    meta_fair_up: float | None
    taker_rules_fired: int
    maker_bid_c: float | None
    maker_ask_c: float | None


def evaluate_v2_decision(
    g: GenomeV2,
    base_features: dict[str, float],
    book: Book | None,
    *,
    meta_model: ShadowProbability | None = None,
) -> V2Decision:
    """Evaluate a real feature vector from `Features.at(...)` through GenomeV2 + Meta-Oracle v2.

    When `g.requires_meta_oracle()` is True, strictly loads and runs `meta_model.predict_at(...)`
    on the live feature vector (recomputing taker edge features against `meta_fair_up`) with
    zero silent fallback to `fair-v1`.
    """
    x = dict(base_features)
    meta_p: float | None = None

    if g.requires_meta_oracle():
        if meta_model is None:
            raise ValueError("GenomeV2 requires a loaded ShadowProbability v2 model")
        if g.fair.probability_sha256 is None or meta_model.sha256 != g.fair.probability_sha256:
            raise ValueError("ShadowProbability SHA-256 mismatch with genome.fair.probability_sha256")
        tau_s, tte_s = x.get("tau_s"), x.get("tte_s")
        if tau_s is None or tte_s is None:
            return V2Decision(None, 0, None, None)
        meta_p = meta_model.predict_at(x, float(tau_s), float(tte_s))
        if meta_p is None or not math.isfinite(meta_p):
            return V2Decision(None, 0, None, None)
        # Recompute taker edge features from the sealed Meta-Oracle probability.
        if book is not None and book.open:
            if book.best_ask is not None:
                x["edge_buy_up_c"] = 100.0 * (meta_p - book.best_ask) - fee_c(
                    book.best_ask, g.costs.taker_fee_coef
                )
            if book.best_bid is not None:
                down_ask = 1.0 - book.best_bid
                x["edge_buy_down_c"] = 100.0 * ((1.0 - meta_p) - down_ask) - fee_c(
                    down_ask, g.costs.taker_fee_coef
                )

    taker_fired = len(g.taker_actions(x))
    bid_c, ask_c = (
        g.maker_quotes(x, meta_model=meta_model) if g.mode in ("maker", "hybrid") else (None, None)
    )
    return V2Decision(
        meta_fair_up=meta_p,
        taker_rules_fired=taker_fired,
        maker_bid_c=bid_c,
        maker_ask_c=ask_c,
    )
