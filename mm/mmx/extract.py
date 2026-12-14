"""Turn raw tape hours into compact numpy caches (one .npz per stream-hour).

Everything downstream reads these caches. Prices on the venue are whole cents; we store
integer cents and fail loudly if a sub-cent price ever appears.
"""

from __future__ import annotations

import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import orjson

from .tape import NS, iter_file

K = 10  # book levels kept per side


def cents(s: str) -> int:
    c = round(float(s) * 100)
    if abs(float(s) * 100 - c) > 1e-6:
        raise ValueError(f"sub-cent price {s}")
    return c


def iso_ns(s: str) -> int:
    """'2026-11-26T03:10:01.335242579Z' -> ns since epoch (nanosecond exact)."""
    head, _, frac = s.rstrip("Z").partition(".")
    base = int(datetime.fromisoformat(head).replace(tzinfo=UTC).timestamp()) * NS
    return base + int((frac + "000000000")[:9]) if frac else base


def extract_pmus(path: Path) -> dict[str, np.ndarray]:
    """BTC books and trades from a pmus_ws_5m / pmus_ws_15m hour."""
    books: dict[str, list] = defaultdict(list)
    trades: dict[str, list] = defaultdict(list)
    settle: dict[str, int] = {}
    for rec in iter_file(path):
        raw = rec["raw"]
        if not raw:
            continue
        j = orjson.loads(raw)
        md = j.get("marketData")
        if md is not None:
            slug = md["marketSlug"]
            if "-btc-" not in slug:
                continue
            row = np.zeros(4 * K + 2)
            for i, lv in enumerate(md.get("bids", [])[:K]):
                row[i] = cents(lv["px"]["value"])
                row[K + i] = float(lv["qty"])
            for i, lv in enumerate(md.get("offers", [])[:K]):
                row[2 * K + i] = cents(lv["px"]["value"])
                row[3 * K + i] = float(lv["qty"])
            row[4 * K] = 1.0 if md.get("state") == "MARKET_STATE_OPEN" else 0.0
            tt = md.get("transactTime")
            row[4 * K + 1] = (
                (iso_ns(tt) - rec["tw"]) / 1e6 if tt else np.nan
            )  # ms, venue minus receive
            books[slug].append((rec["tw"], row))
            sp = (md.get("stats") or {}).get("settlementPx")
            if sp is not None:
                settle[slug] = cents(sp["value"])
            continue
        tr = j.get("trade")
        if tr is not None:
            slug = tr["marketSlug"]
            if "-btc-" not in slug:
                continue
            buy = 1 if tr["taker"]["side"] == "ORDER_SIDE_BUY" else 0
            trades[slug].append(
                (
                    rec["tw"],
                    iso_ns(tr["tradeTime"]),
                    cents(tr["price"]["value"]),
                    float(tr["quantity"]["value"]),
                    buy,
                )
            )
    out: dict[str, np.ndarray] = {}
    for slug, rows in books.items():
        out[f"{slug}|book_tw"] = np.array([r[0] for r in rows], dtype=np.int64)
        out[f"{slug}|book"] = np.array([r[1] for r in rows])
    for slug, rows in trades.items():
        a = np.array(rows, dtype=np.float64)
        out[f"{slug}|tr_tw"] = np.array([r[0] for r in rows], dtype=np.int64)
        out[f"{slug}|tr_tt"] = np.array([r[1] for r in rows], dtype=np.int64)
        out[f"{slug}|tr"] = a[:, 2:]  # px cents, qty, taker_buy
    for slug, c in settle.items():
        out[f"{slug}|settle"] = np.array([c])
    return out


def extract_spot(path: Path, stream: str) -> dict[str, np.ndarray]:
    """BTC-USD trades: receive tw, exchange time, price, size."""
    rows = []
    for rec in iter_file(path):
        raw = rec["raw"]
        if not raw:
            continue
        j = orjson.loads(raw)
        if stream == "spot_coinbase":
            if (
                j.get("type") in ("match", "last_match")
                and j.get("product_id") == "BTC-USD"
            ):
                rows.append(
                    (rec["tw"], iso_ns(j["time"]), float(j["price"]), float(j["size"]))
                )
        elif stream == "spot_kraken":
            if j.get("channel") == "trade":
                for d in j.get("data", []):
                    if d.get("symbol") == "BTC/USD":
                        rows.append(
                            (
                                rec["tw"],
                                iso_ns(d["timestamp"]),
                                float(d["price"]),
                                float(d["qty"]),
                            )
                        )
        elif (
            stream == "spot_bitstamp"
            and j.get("channel") == "live_trades_btcusd"
            and j.get("event") == "trade"
        ):
            d = j["data"]
            rows.append(
                (
                    rec["tw"],
                    int(d["microtimestamp"]) * 1000,
                    float(d["price"]),
                    float(d["amount"]),
                )
            )
    if not rows:
        return {
            "tw": np.zeros(0, np.int64),
            "te": np.zeros(0, np.int64),
            "px": np.zeros(0),
            "sz": np.zeros(0),
        }
    return {
        "tw": np.array([r[0] for r in rows], dtype=np.int64),
        "te": np.array([r[1] for r in rows], dtype=np.int64),
        "px": np.array([r[2] for r in rows]),
        "sz": np.array([r[3] for r in rows]),
    }


def extract_lead(path: Path, stream: str) -> dict[str, np.ndarray]:
    """Offshore BTC perp trades (Binance USDT-M aggTrade, Hyperliquid): receive tw, exchange
    time, price, size, taker side. Prices are USDT/USD-perp levels, so use changes, not levels."""
    rows = []
    for rec in iter_file(path):
        raw = rec["raw"]
        if not raw:
            continue
        j = orjson.loads(raw)
        if stream == "lead_binance_perp_trades":
            if j.get("e") == "aggTrade" and j.get("s") == "BTCUSDT":
                rows.append(
                    (
                        rec["tw"],
                        int(j["T"]) * 1_000_000,
                        float(j["p"]),
                        float(j["q"]),
                        0.0 if j["m"] else 1.0,
                    )
                )
        elif j.get("channel") == "trades":
            for d in j.get("data", []):
                if d.get("coin") == "BTC":
                    rows.append(
                        (
                            rec["tw"],
                            int(d["time"]) * 1_000_000,
                            float(d["px"]),
                            float(d["sz"]),
                            1.0 if d["side"] == "B" else 0.0,
                        )
                    )
    a = np.array(rows, dtype=np.float64).reshape(-1, 5)
    return {
        "tw": np.array([r[0] for r in rows], dtype=np.int64),
        "te": np.array([r[1] for r in rows], dtype=np.int64),
        "px": a[:, 2],
        "sz": a[:, 3],
        "buy": a[:, 4],
    }


def extract_brti_raw(path: Path) -> dict[str, np.ndarray]:
    """Index value per second, keyed by value time, plus when the recorder received it.

    `rcv` (ns) is the recorder's receive time of that second (p50 ~0.64 s after the second on
    DEV), so the same stream is both settlement truth and a causal live feed.
    """
    s, v, rcv = [], [], []
    for rec in iter_file(path):
        if rec["raw"]:
            j = orjson.loads(rec["raw"])
            s.append(j["t_ms"] // 1000)
            v.append(float(j["v"]))
            rcv.append(
                round(float(j["received"]) * 1e9)
                if j.get("received") is not None
                else -1
            )
    return {
        "sec": np.array(s, dtype=np.int64),
        "v": np.array(v),
        "rcv": np.array(rcv, dtype=np.int64),
    }


def extract_brti_live(path: Path) -> dict[str, np.ndarray]:
    """Causal index knowledge: (receive tw, value second, value) for each newly seen second."""
    tw, s, v = [], [], []
    for rec in iter_file(path):
        meta = rec.get("meta") or {}
        for t_ms, val in meta.get("new", []) or []:
            tw.append(rec["tw"])
            s.append(int(t_ms) // 1000)
            v.append(float(val))
    return {
        "tw": np.array(tw, dtype=np.int64),
        "sec": np.array(s, dtype=np.int64),
        "v": np.array(v),
    }


STREAMS = [
    "pmus_ws_5m",
    "pmus_ws_15m",
    "spot_coinbase",
    "spot_kraken",
    "spot_bitstamp",
    "ref_brti_raw",
    "ref_brti_live",
    "lead_binance_perp_trades",
    "lead_hyperliquid_trades",
]

# Hours (YYYYMMDD/HH) that design work may not decode: SEALED-A and TEST2 from
# evidence/prereg/2026-12-14-mm-fresh-split2.md. Opening them needs a round-2 prereg path.
SEALED = [("20261126/20", "20261128/03"), ("20261203/00", "20261208/12")]


def sealed(rel: str) -> bool:
    return any(a <= rel[:11] < b for a, b in SEALED)


def extract_one(tape: Path, cache: Path, stream: str, rel: str) -> str:
    dst = cache / stream / rel.replace(".dtape.zst", ".npz")
    if dst.exists():
        return f"skip {dst}"
    src = tape / stream / rel
    if stream.startswith("pmus_ws"):
        out = extract_pmus(src)
    elif stream.startswith("spot_"):
        out = extract_spot(src, stream)
    elif stream.startswith("lead_"):
        out = extract_lead(src, stream)
    elif stream == "ref_brti_raw":
        out = extract_brti_raw(src)
    else:
        out = extract_brti_live(src)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp.npz")
    np.savez(tmp, allow_pickle=False, **out)  # type: ignore[arg-type]
    tmp.rename(dst)
    return f"ok {dst}"


def main(argv: list[str] | None = None) -> None:
    from concurrent.futures import ProcessPoolExecutor

    args = list(argv if argv is not None else sys.argv[1:])
    prereg = None
    if "--holdout" in args:
        i = args.index("--holdout")
        prereg = Path(args[i + 1])
        del args[i : i + 2]
        if not prereg.is_file():
            raise SystemExit(f"--holdout needs an existing prereg file: {prereg}")
    tape, cache = Path(args[0]), Path(args[1])
    before = (
        args[2] if len(args) > 2 else "99999999/99"
    )  # e.g. "20261126/10": hours strictly before
    jobs = []
    for stream in STREAMS:
        for p in sorted((tape / stream).glob("*/*.dtape.zst")):
            rel = f"{p.parent.name}/{p.name}"
            if rel[:11] < before and (prereg is not None or not sealed(rel)):
                jobs.append((stream, rel))
    with ProcessPoolExecutor() as ex:
        futs = [ex.submit(extract_one, tape, cache, s, r) for s, r in jobs]
        for f in futs:
            print(f.result(), flush=True)


if __name__ == "__main__":
    main()
