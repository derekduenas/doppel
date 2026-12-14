"""Quote prices from fair value, risk and inventory (all prices are Up/YES cents, 1 c ticks).

reservation r = 100 p - skew_c * inventory
half-spread h = max(h_min_c, k_vol * 100 * sigma_p * sqrt(horizon_s)),  sigma_p = dp/dS * sigma_S per second
bid = floor(r - h), ask = ceil(r + h), each pulled back one tick inside the opposite best so a post-only
order never crosses. With ``penny`` a quote never improves its own side's best by more than one tick: the
same queue priority for more edge. Near 50 c late in a window sigma_p is large, so the spread widens
where a stale quote is most expensive.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class QuoteParams:
    h_min_c: float = 2.0         # half-spread floor
    k_vol: float = 1.0           # multiple of the binary's price move over the horizon
    horizon_s: float = 2.0       # reaction horizon: latency plus the time to see and act on a move
    skew_c: float = 0.1          # reservation shift per contract of inventory
    size: float = 10.0           # contracts per side
    stop_tte_s: int = 60         # no quotes inside this many seconds of the close
    min_requote_ms: int = 100    # per-side throttle on replacements
    p_min: float = 0.03          # no quotes when fair is outside [p_min, 1 - p_min]
    penny: bool = False          # never improve our own side's best by more than one tick


def quotes(p: float, sigma_p: float, inventory: float, tte_s: float, best_bid: float | None,
           best_ask: float | None, prm: QuoteParams) -> tuple[int | None, int | None]:
    """(bid, ask) in integer cents, None for a side not quoted. best_* are dollars."""
    if tte_s < prm.stop_tte_s or not (prm.p_min <= p <= 1.0 - prm.p_min):
        return None, None
    r = 100.0 * p - prm.skew_c * inventory
    h = max(prm.h_min_c, prm.k_vol * 100.0 * sigma_p * math.sqrt(prm.horizon_s))
    bid: int | None = math.floor(r - h + 1e-9)
    ask: int | None = math.ceil(r + h - 1e-9)
    if prm.penny:
        if best_bid is not None and bid is not None:
            bid = min(bid, round(100 * best_bid) + 1)
        if best_ask is not None and ask is not None:
            ask = max(ask, round(100 * best_ask) - 1)
    if best_ask is not None and bid is not None:
        bid = min(bid, round(100 * best_ask) - 1)
    if best_bid is not None and ask is not None:
        ask = max(ask, round(100 * best_bid) + 1)
    if bid is not None and not 1 <= bid <= 99:
        bid = None
    if ask is not None and not 1 <= ask <= 99:
        ask = None
    if bid is not None and ask is not None and ask <= bid:
        return None, None
    return bid, ask
