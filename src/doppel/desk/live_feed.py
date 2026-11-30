"""Live market view for the desk console: what the recorder has received, nothing computed beyond it.

Reads the tape incrementally with the paper runtime's own reader (``paper.tail.StreamTail``: byte
offsets, complete zstd frames only, CRC checked), so each poll costs only the new bytes.

- ``status.json``: every recorder source (connected, message count, last error).
- ``pmus_ws_5m`` / ``pmus_ws_15m``: PM US books and prints for the BTC windows, parsed with the twin's
  ``twin.tape.ws_event``, so the book shown is the book the twin and the paper runtime see. The REST
  stream ``pmus_books`` is stale (CDN-cached) and is not used.
- ``ref_brti_live``: BRTI one-second values as received.
- ``kalshi_books``: Kalshi ``KXBTC15M`` order books. Each Kalshi market is shown next to the PM US 15m
  window that closes at the same instant. They are different contracts on different venues; the view is
  a comparison, never a locked pair.

The strike shown for a live window is INDICATIVE: the mean of the received BRTI seconds [start-60, start-1]
(the settlement definition, `docs/decisions/2026-11-27-opening-price-protocol.md`). Settled strikes come
from the paper journals.
"""

from __future__ import annotations

import math
import re
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import orjson

from ..paper.tail import StreamTail, TapeError
from ..tape.universe import HORIZONS, pmus_slug
from ..twin.tape import Book, Trade, ws_event

NS = 1_000_000_000
ET = ZoneInfo("America/New_York")  # Handles US Eastern EST/EDT DST transitions automatically
KALSHI_RE = re.compile(r"^KXBTC15M-(\d{2})([A-Z]{3})(\d{2})(\d{2})(\d{2})-")
MONTHS = {m: i for i, m in enumerate(("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"), 1)}
WS_STREAMS = {"5m": "pmus_ws_5m", "15m": "pmus_ws_15m"}
MAX_BYTES_PER_POLL = 1 << 20   # compressed bytes per stream per poll (~35 MB of JSON): bounds CPU while catching up
BRTI_KEEP_S = 1200
MID_KEEP_S = 900


def kalshi_close_s(ticker: str) -> int | None:
    """UTC close of a ``KXBTC15M-YYMONDDHHMM-..`` ticker, or None if the ticker has another shape."""
    m = KALSHI_RE.match(ticker)
    if not m or m.group(2) not in MONTHS:
        return None
    yy, mon, dd, hh, mm = int(m.group(1)), MONTHS[m.group(2)], int(m.group(3)), int(m.group(4)), int(m.group(5))
    try:
        return int(datetime(2000 + yy, mon, dd, hh, mm, tzinfo=ET).timestamp())
    except ValueError:
        return None


def _levels(pairs, n: int = 8) -> list[list[float]]:
    return [[round(px, 4), round(q, 2)] for px, q in pairs[:n]]


def kalshi_book(raw: str) -> dict | None:
    """Kalshi orderbook_fp -> YES bid/ask ladders in dollars. YES ask = 1 - best NO bid."""
    try:
        ob = orjson.loads(raw).get("orderbook_fp") or {}
    except (orjson.JSONDecodeError, AttributeError):
        return None

    def side(key):
        out = []
        for row in ob.get(key) or ():
            try:
                px, q = float(row[0]), float(row[1])
            except (TypeError, ValueError, IndexError):
                continue
            if 0 < px < 1 and q > 0:
                out.append((px, q))
        return sorted(out, key=lambda t: -t[0])

    yes, no = side("yes_dollars"), side("no_dollars")
    asks = sorted(((round(1 - px, 4), q) for px, q in no), key=lambda t: t[0])
    return {"bids": _levels(yes), "asks": _levels(asks),
            "best_bid": yes[0][0] if yes else None, "best_ask": asks[0][0] if asks else None}


class LiveFeed:
    def __init__(self, tape: Path, asset: str = "btc", clock=time.time_ns):
        self.tape, self.asset, self.clock = Path(tape), asset, clock
        now = clock()
        self.tails = {s: StreamTail(self.tape, s, now - 60 * NS) for s in WS_STREAMS.values()}
        self.tails["ref_brti_live"] = StreamTail(self.tape, "ref_brti_live", now - BRTI_KEEP_S * NS)
        self.tails["kalshi_books"] = StreamTail(self.tape, "kalshi_books", now - 60 * NS)
        self.books: dict[str, dict] = {}                  # slug -> latest book (dict form) and receive time
        self.mids: dict[str, deque[tuple[int, float]]] = {}                  # slug -> (second, mid) samples
        self.prints: dict[str, deque] = {}                # slug -> last prints
        self.brti: dict[int, float] = {}                  # second -> value (first received)
        self.kalshi: dict[str, dict] = {}                 # ticker -> book + receive time
        self.status: dict = {}
        self.status_age_s: float | None = None
        self.errors: deque = deque(maxlen=20)
        self.records_read = 0

    # ------------------------------------------------------------------ polling
    def poll(self) -> None:
        now = self.clock()
        self._read_status(now)
        for name, tail in self.tails.items():
            try:
                recs = tail.poll(now, max_bytes=MAX_BYTES_PER_POLL)
            except (TapeError, OSError) as exc:
                self.errors.append({"t": now // NS, "stream": name, "error": str(exc)[:200]})
                continue
            self.records_read += len(recs)
            for rec in recs:
                if name == "ref_brti_live":
                    self._on_brti(rec)
                elif name == "kalshi_books":
                    self._on_kalshi(rec)
                else:
                    self._on_ws(rec)
        self._prune(now)

    def _read_status(self, now: int) -> None:
        p = self.tape / "status.json"
        try:
            self.status = orjson.loads(p.read_bytes()).get("sources") or {}
            self.status_age_s = round(now / NS - p.stat().st_mtime, 1)
        except (OSError, orjson.JSONDecodeError, AttributeError):
            self.status, self.status_age_s = {}, None

    def _on_ws(self, rec: dict) -> None:
        raw = rec.get("raw") or ""
        if f"{self.asset}-updown" not in raw:          # cheap filter before parsing the JSON
            return
        ev = ws_event(rec)
        if ev is None or ev[1] is None:
            return
        kind, slug, obj, _ = ev
        if not isinstance(slug, str):
            return
        if kind == "book" and isinstance(obj, Book):
            b = obj
            self.books[slug] = {"tw": b.tw, "bids": _levels(b.bids), "asks": _levels(b.asks), "open": b.open,
                                "best_bid": b.best_bid, "best_ask": b.best_ask, "mid": b.mid,
                                "last_trade_px": b.last_trade_px}
            if b.mid is not None:
                q = self.mids.setdefault(slug, deque(maxlen=MID_KEEP_S))
                sec = b.tw // NS
                if q and q[-1][0] == sec:
                    q[-1] = (sec, b.mid)
                else:
                    q.append((sec, b.mid))
        elif kind == "trade" and isinstance(obj, Trade):
            t = obj
            self.prints.setdefault(slug, deque(maxlen=40)).append(
                {"tw": t.tw, "px": t.price, "qty": t.qty, "side": t.aggressor})

    def _on_brti(self, rec: dict) -> None:
        for t_ms, value in (rec.get("meta") or {}).get("new") or ():
            try:
                v = float(value)
            except (TypeError, ValueError):
                continue
            if math.isfinite(v) and v > 0:
                self.brti.setdefault(int(t_ms) // 1000, v)

    def _on_kalshi(self, rec: dict) -> None:
        meta = rec.get("meta") or {}
        key = meta.get("key") or ""
        if meta.get("status") != 200 or not key.startswith("KXBTC15M-"):
            return
        book = kalshi_book(rec.get("raw") or "")
        if book is not None:
            book["tw"] = rec["tw"]
            book["close_s"] = kalshi_close_s(key)
            self.kalshi[key] = book

    def _prune(self, now: int) -> None:
        s = now // NS
        for k in [k for k in self.brti if k < s - BRTI_KEEP_S]:
            del self.brti[k]
        live = {pmus_slug(self.asset, h, st) for h, n in HORIZONS.items() for st in (s // n * n - n, s // n * n, s // n * n + n)}
        for d in (self.books, self.mids, self.prints):
            for k in [k for k in d if k not in live]:
                del d[k]
        for k in [k for k, b in self.kalshi.items() if (b.get("close_s") or 0) < s - 900]:
            del self.kalshi[k]

    # ------------------------------------------------------------------ view
    def indicative_strike(self, start: int) -> tuple[float | None, int]:
        vals = [self.brti[t] for t in range(start - 60, start) if t in self.brti]
        return (math.fsum(vals) / 60.0 if len(vals) == 60 else None), len(vals)

    def window(self, horizon: str, now_s: float) -> dict:
        n = HORIZONS[horizon]
        start = int(now_s) // n * n
        slug = pmus_slug(self.asset, horizon, start)
        strike, have = self.indicative_strike(start)
        book = self.books.get(slug)
        mids: list[tuple[int, float]] = list(self.mids.get(slug) or [])
        out = {"horizon": horizon, "slug": slug, "start": start, "end": start + n, "tte_s": round(start + n - now_s, 1),
               "strike_indicative": round(strike, 2) if strike is not None else None, "strike_seconds": have,
               "book": book, "book_age_s": round(now_s - book["tw"] / NS, 1) if book else None,
               "mids": [[t - start, round(m * 100, 2)] for t, m in mids if t >= start],
               "prints": list(self.prints.get(slug, ()))[-15:]}
        if horizon == "15m":
            match = [(t, b) for t, b in self.kalshi.items() if b.get("close_s") == start + n]
            out["kalshi"] = None
            if match:
                ticker, kb = match[0]
                out["kalshi"] = {"ticker": ticker, **kb, "age_s": round(now_s - kb["tw"] / NS, 1)}
        return out

    def snapshot(self) -> dict:
        now_s = self.clock() / NS
        latest = max(self.brti) if self.brti else None
        brti = [[t, self.brti[t]] for t in sorted(self.brti) if t >= now_s - 900]
        sources = {name: {"connected": bool(v.get("connected")), "msgs": v.get("msgs"), "errors": v.get("errors"),
                          "last_error": (str(v.get("last_error"))[:160] if v.get("last_error") else None)}
                   for name, v in sorted(self.status.items()) if isinstance(v, dict)}
        return {"asset": self.asset, "now_s": round(now_s, 3),
                "brti": {"last": self.brti.get(latest) if latest else None, "last_s": latest,
                         "age_s": round(now_s - latest, 1) if latest else None, "series": brti},
                "windows": [self.window("5m", now_s), self.window("15m", now_s)],
                "recorder": {"status_age_s": self.status_age_s, "sources": sources},
                "feed_errors": list(self.errors)[-5:], "records_read": self.records_read}
