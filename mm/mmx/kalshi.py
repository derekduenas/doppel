"""Kalshi KXBTC15M book and trades from the recorded WS tape (orderbook_snapshot/delta, trade).

Kalshi sends resting bids for YES and for NO; the YES ask is 100 minus the best NO bid.
Prices are kept in cents (the venue ticks in tenths of a cent near the ends). A row is written
whenever the best three levels on either side change. After a sequence gap the book is
treated as unknown until the next snapshot for that market.

Output per hour: book rows (tw receive ns, ts exchange ms, end = window end epoch s,
yes bid/ask price and size x3) and trades (tw, ts, end, yes price, size, taker bought YES).
"""

from __future__ import annotations

import heapq
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from .tape import iter_file

SERIES = "KXBTC15M"
DEPTH = 3
_MON = {m: i + 1 for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}  # fmt: skip
_NY = ZoneInfo("America/New_York")


def ticker_end(ticker: str) -> int:
    """Window end (epoch s) from e.g. KXBTC15M-26NOV261500-00 (close time, New York)."""
    d = ticker.split("-")[1]
    dt = datetime(2000 + int(d[0:2]), _MON[d[2:5]], int(d[5:7]), int(d[7:9]), int(d[9:11]), tzinfo=_NY)  # fmt: skip
    return int(dt.timestamp())


def _tenths(px: str) -> int:
    return round(float(px) * 1000)


class KBook:
    """One market's resting bids: price in tenths of a cent -> contracts."""

    def __init__(self) -> None:
        self.side: dict[str, dict[int, float]] = {"yes": {}, "no": {}}
        self.valid = False

    def snapshot(self, msg: dict) -> None:
        for s in ("yes", "no"):
            self.side[s] = {_tenths(p): float(q) for p, q in msg.get(f"{s}_dollars_fp", [])}
        self.valid = True

    def delta(self, msg: dict) -> None:
        book = self.side[msg["side"]]
        p = _tenths(msg["price_dollars"])
        q = book.get(p, 0.0) + float(msg["delta_fp"])
        if q > 1e-9:
            book[p] = q
        else:
            book.pop(p, None)

    def top(self) -> tuple[tuple[float, ...], ...]:
        """(yes bid px, yes bid qty, yes ask px, yes ask qty), best first, cents; 0 = empty."""
        yb = heapq.nlargest(DEPTH, self.side["yes"].items())
        nb = heapq.nlargest(DEPTH, self.side["no"].items())
        pad = [(0, 0.0)] * DEPTH
        yb, nb = (yb + pad)[:DEPTH], (nb + pad)[:DEPTH]
        return (
            tuple(p / 10.0 for p, _ in yb),
            tuple(q for _, q in yb),
            tuple((1000 - p) / 10.0 if q > 0 else 0.0 for p, q in nb),
            tuple(q for _, q in nb),
        )


def extract_kalshi(path: Path) -> dict[str, np.ndarray]:
    books: dict[str, KBook] = {}
    last: dict[str, tuple] = {}
    rows: list[tuple] = []
    trades: list[tuple] = []
    for r in iter_file(path):
        raw = r["raw"]
        if not raw:
            if r.get("meta", {}).get("ctl") == "seq_gap":
                for b in books.values():
                    b.valid = False
            continue
        if SERIES not in raw:
            continue
        j = json.loads(raw)
        t, msg = j.get("type"), j.get("msg")
        if not isinstance(msg, dict):
            continue
        tk = msg.get("market_ticker", "")
        if not tk.startswith(SERIES):
            continue
        if t == "trade":
            trades.append((r["tw"], msg["ts_ms"], ticker_end(tk), float(msg["yes_price_dollars"]) * 100,
                           float(msg["count_fp"]), msg["taker_side"] == "yes"))  # fmt: skip
            continue
        b = books.setdefault(tk, KBook())
        if t == "orderbook_snapshot":
            b.snapshot(msg)
            ts = j.get("sending_ts_ms", 0)
        elif t == "orderbook_delta":
            b.delta(msg)
            ts = msg.get("ts_ms", 0)
        else:
            continue
        if not b.valid:
            continue
        top = b.top()
        if last.get(tk) != top:
            last[tk] = top
            rows.append((r["tw"], ts, ticker_end(tk), *top[0], *top[1], *top[2], *top[3]))
    a = np.array(rows, dtype=np.float64).reshape(-1, 3 + 4 * DEPTH)
    tr = np.array(trades, dtype=np.float64).reshape(-1, 6)
    d = DEPTH
    return {
        "tw": np.array([x[0] for x in rows], dtype=np.int64),
        "ts": a[:, 1].astype(np.int64), "end": a[:, 2].astype(np.int64),
        "bid_px": a[:, 3:3 + d].astype(np.float32), "bid_qty": a[:, 3 + d:3 + 2 * d].astype(np.float32),
        "ask_px": a[:, 3 + 2 * d:3 + 3 * d].astype(np.float32), "ask_qty": a[:, 3 + 3 * d:].astype(np.float32),
        "t_tw": np.array([x[0] for x in trades], dtype=np.int64),
        "t_ts": tr[:, 1].astype(np.int64), "t_end": tr[:, 2].astype(np.int64),
        "t_px": tr[:, 3].astype(np.float32), "t_qty": tr[:, 4].astype(np.float32),
        "t_buy": tr[:, 5].astype(bool),
    }  # fmt: skip


def main() -> None:
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    out = extract_kalshi(src)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp.npz")
    np.savez(tmp, allow_pickle=False, **out)  # type: ignore[arg-type]
    tmp.rename(dst)
    print(f"ok {dst} book rows {len(out['tw'])} trades {len(out['t_tw'])}", flush=True)


if __name__ == "__main__":
    main()
