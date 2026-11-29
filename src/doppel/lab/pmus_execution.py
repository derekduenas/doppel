"""Execution-side application of the frozen PM US adaptation terms."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_FLOOR
import math
import sys

from ..strategy.genome import Genome
from ..tape.universe import HORIZONS, pmus_slug
from ..twin.engine import SimConfig
from ..twin.tape import Book, WindowTape
from .pmus_adaptation import FIT_SCHEMA, STREAMS, VenueTerms
from .xvenue import API_COEF, API_REBATE, pmus_fee

ADAPTED_L2_DEPTH = sys.maxsize


def settlement_boundaries(open_history: Iterable[tuple[int, float | None]],
                          close_history: Iterable[tuple[int, float | None]],
                          close_ns: int) -> tuple[tuple[int, float, float], ...]:
    """First resolving receipt and subsequent distinct valid pairs in receive order."""
    updates: dict[int, dict[int, float | None]] = {}
    for side, history in enumerate((open_history, close_history)):
        for received, value in history:
            updates.setdefault(received, {})[side] = value
    known: dict[int, float | None] = {}
    out: list[tuple[int, float, float]] = []
    for received, update in sorted(updates.items()):
        known.update(update)
        opening, closing = known.get(0), known.get(1)
        if opening is None or closing is None or received < close_ns:
            continue
        if not out or (opening, closing) != out[-1][1:]:
            out.append((received, opening, closing))
    return tuple(out)


@dataclass(frozen=True)
class AdaptedExecution:
    terms: VenueTerms

    @classmethod
    def for_genome(cls, genome: Genome) -> AdaptedExecution | None:
        if "pmus_adaptation" not in genome.evidence:
            return None
        evidence = genome.evidence["pmus_adaptation"]
        if (not isinstance(evidence, dict) or evidence.get("action_policy") != FIT_SCHEMA
                or genome.universe.venue != "pmus" or genome.universe.assets != ("btc",)
                or not set(genome.universe.horizons) <= STREAMS.keys()):
            raise ValueError("unsupported or incomplete PM US adaptation")
        return cls(VenueTerms(**evidence["terms"]))

    def matches(self, tape: WindowTape) -> bool:
        """A real executable window has a mapped PM US WebSocket contract."""
        return (tape.asset == "btc" and tape.horizon in STREAMS and tape.source == "ws"
                and tape.stream == STREAMS[tape.horizon] and tape.end == tape.start + HORIZONS[tape.horizon]
                and tape.slug == pmus_slug(tape.asset, tape.horizon, tape.start))

    @property
    def latency_ms(self) -> float:
        value = self.terms.latency_upper_ns / 1e6
        if round(value * 1e6) != self.terms.latency_upper_ns:
            raise ValueError("signed Layer 5b latency cannot be represented exactly in the simulator")
        return value

    def assumptions(self) -> dict[str, str | int]:
        """Portable evidence for the exact execution settings derived from the signed genome."""
        return {"book_depth": "full_l2", "latency_upper_ns": round(self.latency_ms * 1e6)}

    def cfg(self, cfg: SimConfig) -> SimConfig:
        return replace(cfg, latency_ms=self.latency_ms, depth_levels=ADAPTED_L2_DEPTH)

    def price(self, side: str, dollars: float) -> float | None:
        if not math.isfinite(dollars):
            return None
        try:
            return self.terms.price(side, dollars)
        except ValueError:
            return None

    def quantity(self, qty: float, *, enforce_minimum: bool = True) -> float:
        if not enforce_minimum:
            lot = Decimal(str(self.terms.lot))
            return float((Decimal(str(max(0.0, qty))) / lot).to_integral_value(rounding=ROUND_FLOOR) * lot)
        try:
            return self.terms.size(qty)
        except ValueError:
            return 0.0

    def features(self, x: dict, book: Book | None, quantity: float) -> dict:
        """Keep the declared rule but convert its executable-edge features to PM US fees."""
        fair = x.get("fair_up", math.nan)
        converted = {**x, "edge_buy_up_c": math.nan, "edge_buy_down_c": math.nan}
        if book is None or quantity <= 0 or not math.isfinite(fair):
            return converted
        sides = (("edge_buy_up_c", fair, book.best_ask),
                 ("edge_buy_down_c", 1 - fair, 1 - book.best_bid if book.best_bid is not None else None))
        for key, probability, price in sides:
            if price is not None and 0 < price < 1:
                fee = pmus_fee(price, quantity, coef=API_COEF, rebate=API_REBATE)
                converted[key] = 100 * (probability - price - fee / quantity)
        return converted

    def quotes(self, genome: Genome, features: dict) -> tuple[float | None, float | None]:
        """Return the unconstrained buy and sell limits in dollars, before venue rounding."""
        maker = genome.maker
        fair = features.get("fair_up")
        if maker is None or genome.maker_paused(features) or fair is None or not math.isfinite(fair):
            return None, None
        ref = 100 * fair if maker.quote_ref == "fair" else features.get("mid_up_c")
        if ref is None or not math.isfinite(ref):
            return None, None
        spread = maker.half_spread_c
        if maker.spread_mode == "logit":
            p = min(max(ref / 100, 0.01), 0.99)
            spread *= 4 * p * (1 - p)
        skew = maker.skew_c_per_contract * features.get("inventory_up", 0.0)
        bid = min(ref - spread - skew, 100 * fair - maker.min_edge_vs_fair_c) / 100
        ask = max(ref + spread - skew, 100 * fair + maker.min_edge_vs_fair_c) / 100
        return (bid if maker.sides in ("both", "bid_only") else None,
                ask if maker.sides in ("both", "ask_only") else None)
