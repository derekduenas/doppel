"""Who moves first, as seen at the recorder (receive time), on a 100 ms grid.

For each feed: last trade price as of each grid point (by receive time tw), 100 ms log
changes. Cross-correlation with a target series at lags -2 s..+2 s; a peak at positive lag
means the feed moves first. Targets: Coinbase spot and the PM US BTC book mid (cents) of
the live 5m window.

Design data only: refuses periods that overlap sealed hours.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from .data import Cache, window_bounds
from .tape import NS

GRID = 100_000_000  # 100 ms
LAGS = list(range(-20, 21))  # grid steps
FEEDS = {
    "coinbase": ("spot", "spot_coinbase"),
    "kraken": ("spot", "spot_kraken"),
    "bitstamp": ("spot", "spot_bitstamp"),
    "binance_perp": ("lead", "lead_binance_perp_trades"),
    "hyperliquid": ("lead", "lead_hyperliquid_trades"),
    "coinbase_l2mid": ("lead", "spot_l2_coinbase"),
    "gemini_l2mid": ("lead", "spot_l2_gemini"),
}
SEALED_NS = [
    (1795723200 * NS, 1795834800 * NS),  # 2026-11-26 20:00 .. 2026-11-28 03:00
    (1796256000 * NS, 1796731200 * NS),  # 2026-12-03 00:00 .. 2026-12-08 12:00
]


def last_on_grid(tw: np.ndarray, px: np.ndarray, grid: np.ndarray) -> np.ndarray:
    i = np.searchsorted(tw, grid, side="right") - 1
    out = np.where(i >= 0, px[np.clip(i, 0, None)], np.nan)
    return out


def xcorr(a: np.ndarray, b: np.ndarray, lags: list[int]) -> list[float]:
    """corr(a[t - lag], b[t]) for each lag; a leads b when the peak is at lag > 0."""
    out = []
    n = len(a)
    for lag in lags:
        if lag >= 0:
            x, y = a[: n - lag], b[lag:]
        else:
            x, y = a[-lag:], b[: n + lag]
        m = np.isfinite(x) & np.isfinite(y)
        x, y = x[m], y[m]
        if len(x) < 100 or x.std() == 0 or y.std() == 0:
            out.append(float("nan"))
        else:
            out.append(float(np.corrcoef(x, y)[0, 1]))
    return out


def pm_mid_on_grid(cache: Cache, t0: int, t1: int, grid: np.ndarray) -> np.ndarray:
    """Mid (cents) of the live 5m BTC window at each grid point; NaN outside quoting.
    t0, t1 in seconds (Cache API); grid in ns."""
    mid = np.full(len(grid), np.nan)
    for slug in cache.slugs(t0, t1):
        if "-5m-" not in slug:
            continue
        s, e = window_bounds(slug)
        w = cache.window(slug)
        b = w.book
        if len(b.tw) == 0:
            continue
        ok = (b.bid_px[:, 0] > 0) & (b.ask_px[:, 0] > 0) & b.open_
        m = np.where(ok, (b.bid_px[:, 0] + b.ask_px[:, 0]) / 2.0, np.nan)
        sel = (grid >= s * NS + 10 * NS) & (grid < e * NS - 10 * NS)
        mid[sel] = last_on_grid(b.tw, m, grid[sel])
    return mid


def main(argv: list[str] | None = None) -> None:
    args = argv if argv is not None else sys.argv[1:]
    cache = Path(args[0])
    t0 = int(datetime.fromisoformat(args[1]).replace(tzinfo=UTC).timestamp()) * NS
    t1 = int(datetime.fromisoformat(args[2]).replace(tzinfo=UTC).timestamp()) * NS
    if any(t0 < b and a < t1 for a, b in SEALED_NS):
        raise SystemExit("period overlaps sealed hours")
    c = Cache(cache)
    acc: dict[str, list[np.ndarray]] = {}
    lagstat: dict[str, list[float]] = {}
    hour = 3600 * NS
    for h0 in range(t0, t1, hour):
        grid = np.arange(h0, h0 + hour, GRID, dtype=np.int64)
        rets: dict[str, np.ndarray] = {}
        for name, (kind, stream) in FEEDS.items():
            d = (
                c.spot(stream, (h0 - 60 * NS) // NS, (h0 + hour) // NS)
                if kind == "spot"
                else c.lead(stream, (h0 - 60 * NS) // NS, (h0 + hour) // NS)
            )
            if len(d["tw"]) < 100:
                continue
            p = last_on_grid(d["tw"], d["px"], grid)
            rets[name] = np.diff(np.log(p), prepend=np.nan)
            lag_ms = (d["tw"] - d["te"]) / 1e6
            lagstat.setdefault(name, []).extend(np.percentile(lag_ms, [50, 90]))
        mid = pm_mid_on_grid(c, h0 // NS - 900, (h0 + hour) // NS + 900, grid)
        rets["pm_mid"] = np.diff(mid, prepend=np.nan)
        if "coinbase" not in rets:
            continue
        for name, r in rets.items():
            for tgt in ("coinbase", "pm_mid"):
                if name == tgt or tgt not in rets:
                    continue
                acc.setdefault(f"{name}->{tgt}", []).append(
                    np.array(xcorr(r, rets[tgt], LAGS))
                )
    print("receive lag tw-te ms (mean of hourly p50, p90):")
    for name, v in lagstat.items():
        a = np.array(v).reshape(-1, 2)
        print(f"  {name:14s} p50 {a[:, 0].mean():7.1f}  p90 {a[:, 1].mean():7.1f}")
    print("\ncross-correlation of 100 ms changes, mean over hours; lag>0 = feed first")
    shown = [-5, -2, -1, 0, 1, 2, 3, 5, 10]
    print(f"{'pair':28s} hrs " + " ".join(f"{s * 100:>6d}" for s in shown) + "  peak")
    for k, v in sorted(acc.items()):
        m = np.nanmean(np.vstack(v), axis=0)
        peak = LAGS[int(np.nanargmax(m))] * 100
        cells = " ".join(f"{m[LAGS.index(s)]:6.3f}" for s in shown)
        print(f"{k:28s} {len(v):3d} {cells}  {peak:+d}ms")


if __name__ == "__main__":
    main()
