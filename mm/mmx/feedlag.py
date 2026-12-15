"""How old is each feed when it reaches the recorder?

Arrival delay = our receive time minus the venue's own timestamp, in ms, per stream:
floor (0.1st percentile), median, 75th, 90th and 99th percentile. The floor is the best the
path can do; the gap between floor and median is batching or queueing on the way. Venue clocks
are taken at face value, so a constant offset in a venue's clock shifts its whole row.

For the PM US book the timestamp is each snapshot's transactTime; the table also shows the
time between snapshots, because a change can wait that long before it is published at all.

Design data only: refuses periods that overlap hours that are sealed or reserved.

    python -m mmx.feedlag <cache> 2026-11-28T03 2026-12-03T00
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from .data import Cache

NS = 1_000_000_000
PCTS = (0.1, 50.0, 75.0, 90.0, 99.0)
STREAMS = {
    "Coinbase book (level 2)": ("lead", "spot_l2_coinbase"),
    "Coinbase trades": ("spot", "spot_coinbase"),
    "Gemini book (level 2)": ("lead", "spot_l2_gemini"),
    "Kraken trades": ("spot", "spot_kraken"),
    "Bitstamp trades": ("spot", "spot_bitstamp"),
    "Binance perp trades": ("lead", "lead_binance_perp_trades"),
    "Hyperliquid trades": ("lead", "lead_hyperliquid_trades"),
}
# sealed (K-TEST, SEALED-A rest, TEST2b) and spent-but-reserved (TEST2a) hours, UTC seconds
CLOSED = [
    (1795741200, 1795834800),  # 2026-11-27 01:00 .. 2026-11-28 03:00
    (1796256000, 1796731200),  # 2026-12-03 00:00 .. 2026-12-08 12:00
]


def pcts(lag_ms: np.ndarray) -> list[float] | None:
    """[floor, p50, p75, p90, p99] of the finite values, or None if there are too few."""
    x = lag_ms[np.isfinite(lag_ms)]
    if len(x) < 100:
        return None
    return [float(v) for v in np.percentile(x, PCTS)]


def collect(cache: Cache, t0: int, t1: int) -> dict[str, np.ndarray]:
    """Arrival delays in ms per feed for [t0, t1) (UTC seconds)."""
    out: dict[str, np.ndarray] = {}
    for name, (kind, stream) in STREAMS.items():
        d = (cache.spot if kind == "spot" else cache.lead)(stream, t0, t1)
        if len(d["tw"]):
            m = (d["tw"] >= t0 * NS) & (d["tw"] < t1 * NS)
            out[name] = (d["tw"][m] - d["te"][m]) / 1e6
    kz = cache.concat("kalshi_ws", t0, t1, ("tw", "ts"))
    if len(kz["tw"]):
        ok = kz["ts"] > 0  # ts is Kalshi's ts_ms (milliseconds); snapshots carry none
        out["Kalshi book"] = kz["tw"][ok] / 1e6 - kz["ts"][ok]
    book: list[np.ndarray] = []
    gap: list[np.ndarray] = []
    prints: list[np.ndarray] = []
    for slug in cache.slugs(t0, t1):
        w = cache.window(slug)
        if w.book.tt_lag_ms is not None and len(w.book.tw) > 1:
            book.append(-w.book.tt_lag_ms)
            gap.append(np.diff(w.book.tw) / 1e6)
        if len(w.trades.tw):
            prints.append((w.trades.tw - w.trades.tt) / 1e6)
    if book:
        out["PM US book snapshot"] = np.concatenate(book)
        out["PM US time between snapshots"] = np.concatenate(gap)
    if prints:
        out["PM US trade print"] = np.concatenate(prints)
    return out


def main(argv: list[str] | None = None) -> None:
    args = argv if argv is not None else sys.argv[1:]
    t0 = int(datetime.fromisoformat(args[1]).replace(tzinfo=UTC).timestamp())
    t1 = int(datetime.fromisoformat(args[2]).replace(tzinfo=UTC).timestamp())
    if any(t0 < b and a < t1 for a, b in CLOSED):
        raise SystemExit("period overlaps sealed or reserved hours")
    lags = collect(Cache(Path(args[0])), t0, t1)
    print(f"Arrival delay at the recorder, ms, {args[1]} to {args[2]} UTC")
    print(
        f"{'feed':30s} {'messages':>11s} {'floor':>8s} {'median':>8s} {'p75':>8s} {'p90':>8s} {'p99':>8s}"
    )
    for name, x in lags.items():
        p = pcts(x)
        if p is not None:
            print(f"{name:30s} {len(x):11,d} " + " ".join(f"{v:8.1f}" for v in p))


if __name__ == "__main__":
    main()
