"""Load cached arrays for windows, spot and index."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from .extract import K
from .tape import NS

SLUG_RE = re.compile(r"-btc-updown-(5m|15m)-(\d{4})-(\d{2})-(\d{2})-(\d{2})(\d{2})z$")


def window_bounds(slug: str) -> tuple[int, int]:
    """(start, end) in whole seconds UTC. The slug names the start."""
    m = SLUG_RE.search(slug)
    if not m:
        raise ValueError(slug)
    dur = 300 if m.group(1) == "5m" else 900
    y, mo, d, h, mi = (int(x) for x in m.groups()[1:])
    s = int(datetime(y, mo, d, h, mi, tzinfo=UTC).timestamp())
    return s, s + dur


def _hours(t0: int, t1: int) -> list[str]:
    out, h = [], t0 - t0 % 3600
    while h < t1:
        out.append(datetime.fromtimestamp(h, UTC).strftime("%Y%m%d/%H"))
        h += 3600
    return out


@dataclass
class Book:
    tw: np.ndarray  # int64 ns
    bid_px: np.ndarray  # (n, K) int cents, 0 = empty
    bid_qty: np.ndarray
    ask_px: np.ndarray
    ask_qty: np.ndarray
    open_: np.ndarray  # bool
    tt_lag_ms: np.ndarray | None = (
        None  # venue transactTime minus receive time, ms (negative)
    )


@dataclass
class Trades:
    tw: np.ndarray
    tt: np.ndarray  # venue trade time ns
    px: np.ndarray  # int cents
    qty: np.ndarray
    taker_buy: np.ndarray  # bool: taker bought YES


@dataclass
class Window:
    slug: str
    start: int
    end: int
    book: Book
    trades: Trades
    settle_c: int | None  # venue settlementPx in cents (100 = Up, 0 = Down)


class Cache:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._mem: dict[tuple[str, str], dict[str, np.ndarray] | None] = {}

    def _npz(self, stream: str, hour: str) -> dict[str, np.ndarray] | None:
        key = (stream, hour)
        if key not in self._mem:
            p = self.root / stream / f"{hour}.npz"
            if not p.exists():
                self._mem[key] = None
            else:
                with np.load(p) as z:
                    self._mem[key] = {k: z[k] for k in z.files}
        return self._mem[key]

    def slugs(self, t0: int, t1: int) -> list[str]:
        """BTC window slugs whose window lies fully inside [t0, t1)."""
        found: set[str] = set()
        for stream in ("pmus_ws_5m", "pmus_ws_15m"):
            for h in _hours(t0 - 900, t1 + 900):
                z = self._npz(stream, h)
                if z:
                    found.update(k.split("|")[0] for k in z if k.endswith("|book_tw"))
        out = []
        for s in found:
            a, b = window_bounds(s)
            if t0 <= a and b <= t1:
                out.append(s)
        return sorted(out, key=lambda s: (window_bounds(s), s))

    def window(self, slug: str) -> Window:
        s, e = window_bounds(slug)
        stream = "pmus_ws_5m" if "-5m-" in slug else "pmus_ws_15m"
        btw, bk, ttw, ttt, tr, settle = [], [], [], [], [], None
        for h in _hours(s - 900, e + 600):
            z = self._npz(stream, h)
            if not z:
                continue
            if f"{slug}|book_tw" in z:
                btw.append(z[f"{slug}|book_tw"])
                bk.append(z[f"{slug}|book"])
            if f"{slug}|tr_tw" in z:
                ttw.append(z[f"{slug}|tr_tw"])
                ttt.append(z[f"{slug}|tr_tt"])
                tr.append(z[f"{slug}|tr"])
            if f"{slug}|settle" in z:
                settle = int(z[f"{slug}|settle"][0])
        b = np.concatenate(bk) if bk else np.zeros((0, 4 * K + 2))
        book = Book(
            tw=np.concatenate(btw) if btw else np.zeros(0, np.int64),
            bid_px=b[:, :K].astype(np.int64),
            bid_qty=b[:, K : 2 * K],
            ask_px=b[:, 2 * K : 3 * K].astype(np.int64),
            ask_qty=b[:, 3 * K : 4 * K],
            open_=b[:, 4 * K] > 0.5,
            tt_lag_ms=b[:, 4 * K + 1],
        )
        t = np.concatenate(tr) if tr else np.zeros((0, 3))
        trades = Trades(
            tw=np.concatenate(ttw) if ttw else np.zeros(0, np.int64),
            tt=np.concatenate(ttt) if ttt else np.zeros(0, np.int64),
            px=t[:, 0].astype(np.int64),
            qty=t[:, 1],
            taker_buy=t[:, 2] > 0.5,
        )
        return Window(slug, s, e, book, trades, settle)

    def concat(
        self, stream: str, t0: int, t1: int, keys: tuple[str, ...]
    ) -> dict[str, np.ndarray]:
        parts: dict[str, list[np.ndarray]] = {k: [] for k in keys}
        for h in _hours(t0, t1):
            z = self._npz(stream, h)
            if z:
                for k in keys:
                    parts[k].append(z[k])
        return {k: (np.concatenate(v) if v else np.zeros(0)) for k, v in parts.items()}

    def spot(self, stream: str, t0: int, t1: int) -> dict[str, np.ndarray]:
        d = self.concat(stream, t0, t1, ("tw", "te", "px", "sz"))
        o = np.argsort(d["tw"], kind="stable")
        return {k: v[o] for k, v in d.items()}

    def lead(self, stream: str, t0: int, t1: int) -> dict[str, np.ndarray]:
        d = self.concat(stream, t0, t1, ("tw", "te", "px", "sz", "buy"))
        o = np.argsort(d["tw"], kind="stable")
        return {k: v[o] for k, v in d.items()}

    def brti_raw(self, t0: int, t1: int) -> dict[int, float]:
        d = self.concat("ref_brti_raw", t0, t1, ("sec", "v"))
        return {int(a): float(b) for a, b in zip(d["sec"], d["v"], strict=True)}

    def brti_received(self, t0: int, t1: int) -> dict[str, np.ndarray]:
        """Raw index seconds as a causal feed: tw = recorder receive time (drops unknown rcv)."""
        d = self.concat("ref_brti_raw", t0, t1, ("sec", "v", "rcv"))
        ok = d["rcv"] > 0
        o = np.argsort(d["rcv"][ok], kind="stable")
        return {"tw": d["rcv"][ok][o], "sec": d["sec"][ok][o], "v": d["v"][ok][o]}

    def brti_live(self, t0: int, t1: int) -> dict[str, np.ndarray]:
        d = self.concat("ref_brti_live", t0, t1, ("tw", "sec", "v"))
        o = np.argsort(d["tw"], kind="stable")
        return {k: v[o] for k, v in d.items()}


def strike_from_index(brti: dict[int, float], start: int) -> float | None:
    """Strike = mean index over seconds [start-60, start-1]. Verified on 160/160 DEV windows."""
    xs = [brti.get(t) for t in range(start - 60, start)]
    return None if any(x is None for x in xs) else sum(xs) / 60.0  # type: ignore[arg-type]


def settle_from_index(brti: dict[int, float], start: int, end: int) -> int | None:
    """100 (Up) if mean index over [end-60, end-1] >= strike, else 0; None if a second is missing.

    The single-second opening price A(start-1) disagrees with the venue on 7 of 160 DEV windows;
    the 60-second opening average agrees on all 160 (docs in mm/README.md).
    """
    k = strike_from_index(brti, start)
    c = strike_from_index(brti, end)
    if k is None or c is None:
        return None
    return 100 if c >= k else 0


_ = NS
