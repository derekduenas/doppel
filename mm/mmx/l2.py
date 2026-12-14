"""Rebuild top of book from recorded spot L2 diff streams (Coinbase Advanced Trade `l2_data`,
Gemini market data v2 `update`) and write the mid on every change, per hour, as a lead feed
(tw = receive time, te = venue time, px = mid). The book is carried across hour files and reset
on a reconnect or a fresh snapshot, so hours must be processed in order.

Sealed hours (see extract.SEALED) are refused unless a prereg path is given.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import orjson

from .extract import iso_ns, sealed
from .tape import iter_file


class Book:
    def __init__(self) -> None:
        self.bids: dict[float, float] = {}
        self.asks: dict[float, float] = {}
        self.bb = -1.0
        self.ba = float("inf")

    def reset(self) -> None:
        self.__init__()

    def set(self, side: str, px: float, q: float) -> None:
        if side in ("bid", "buy"):
            if q > 0:
                self.bids[px] = q
                self.bb = max(self.bb, px)
            else:
                self.bids.pop(px, None)
                if px == self.bb:
                    self.bb = max(self.bids) if self.bids else -1.0
        else:
            if q > 0:
                self.asks[px] = q
                self.ba = min(self.ba, px)
            else:
                self.asks.pop(px, None)
                if px == self.ba:
                    self.ba = min(self.asks) if self.asks else float("inf")

    def mid(self) -> float:
        if self.bb > 0 and self.ba < float("inf") and self.bb < self.ba:
            return 0.5 * (self.bb + self.ba)
        return float("nan")


def run_stream(tape: Path, cache: Path, stream: str, allow_sealed: bool) -> None:
    files = sorted((tape / stream).glob("*/*.dtape.zst"))
    book = Book()
    last = float("nan")
    for p in files:
        rel = f"{p.parent.name}/{p.name}"
        if sealed(rel) and not allow_sealed:
            book.reset()
            last = float("nan")
            continue
        tw_, te_, px_ = [], [], []
        for rec in iter_file(p):
            raw = rec["raw"]
            if not raw:
                ctl = (rec.get("meta") or {}).get("ctl")
                if ctl in ("connect", "disconnect", "reconnect", "seq_gap"):
                    book.reset()
                    last = float("nan")
                continue
            j = orjson.loads(raw)
            if stream == "spot_l2_coinbase":
                if j.get("channel") != "l2_data":
                    continue
                te = iso_ns(j["timestamp"])
                for ev in j.get("events", []):
                    if ev.get("product_id") != "BTC-USD":
                        continue
                    if ev.get("type") == "snapshot":
                        book.reset()
                    for u in ev.get("updates", []):
                        book.set(
                            u["side"], float(u["price_level"]), float(u["new_quantity"])
                        )
            else:
                if j.get("type") != "update":
                    continue
                te = int(j.get("timestampms", 0)) * 1_000_000
                evs = j.get("events", [])
                if evs and evs[0].get("reason") == "initial":
                    book.reset()
                for ev in evs:
                    if ev.get("type") == "change":
                        book.set(ev["side"], float(ev["price"]), float(ev["remaining"]))
            m = book.mid()
            if not math.isnan(m) and m != last:
                tw_.append(rec["tw"])
                te_.append(te)
                px_.append(m)
                last = m
        dst = cache / stream / rel.replace(".dtape.zst", ".npz")
        dst.parent.mkdir(parents=True, exist_ok=True)
        n = len(px_)
        np.savez(
            dst,
            allow_pickle=False,
            tw=np.array(tw_, dtype=np.int64),
            te=np.array(te_, dtype=np.int64),
            px=np.array(px_),
            sz=np.zeros(n),
            buy=np.zeros(n),
        )  # type: ignore[arg-type]
        print(f"ok {dst} {n}", flush=True)


def main(argv: list[str] | None = None) -> None:
    args = list(argv if argv is not None else sys.argv[1:])
    allow = False
    if "--holdout" in args:
        i = args.index("--holdout")
        if not Path(args[i + 1]).is_file():
            raise SystemExit("--holdout needs an existing prereg file")
        allow = True
        del args[i : i + 2]
    run_stream(Path(args[0]), Path(args[1]), args[2], allow)


if __name__ == "__main__":
    main()
