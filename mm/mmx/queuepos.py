"""Resting-side (maker) profit on PM US BTC windows, split by queue position.

No order ids are published, so position is measured at the start of each taker burst
(prints on one side, execution times within GAP_MS): the book snapshot whose venue time is
just before the burst gives the size shown at each price, and prints inside the burst at
that price consume it from the front (price-time priority assumed). A filled contract's
position is the number of contracts at its price that traded before it in the burst,
as a share of the size shown. Contracts filled beyond the size shown are "not shown"
(orders that arrived after the snapshot, or hidden size).

Maker profit per contract = price received minus mid later (5 s and 30 s after the burst)
or minus the settlement value; the maker fee is zero. About a quarter of executions never
print, so volumes are understated and positions are approximate.
"""

from __future__ import annotations

import math
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from .data import Cache, settle_from_index
from .tape import NS

GAP_MS = 50
FRAC = np.array([0.0, 0.1, 0.25, 0.5, 0.75, 1.0])
FRAC_NAMES = ["first 10%", "10-25%", "25-50%", "50-75%", "last 25%", "not shown"]
RANKS = np.array([0.0, 0.1, 0.25, 0.5, 0.75, 0.9, 0.99])
AGE_EDGES = np.array([0.0, 0.25, 1.0, 5.0, 1e9])
AGE_NAMES = ["<0.25 s", "0.25-1 s", "1-5 s", ">5 s"]
HORIZ = ("m5", "m30", "set")


def _mid(bid: np.ndarray, ask: np.ndarray) -> np.ndarray:
    """Mid in cents; an empty ask counts as 100, an empty bid as 0; both empty -> nan."""
    bid, ask = bid.astype(float), ask.astype(float)
    return np.where((bid <= 0) & (ask <= 0), np.nan, (bid + np.where(ask > 0, ask, 100.0)) / 2)


def _run_age(tw: np.ndarray, px: np.ndarray) -> np.ndarray:
    """Seconds since the value in px last changed, per row."""
    chg = np.r_[True, px[1:] != px[:-1]]
    start = np.maximum.accumulate(np.where(chg, tw, 0))
    return (tw - start) / NS


def window_rows(w, y: int) -> dict[str, np.ndarray] | None:
    """Per-print rows for one window (see module docstring)."""
    b, tr = w.book, w.trades
    if len(b.tw) < 10 or len(tr.tw) == 0:
        return None
    lag = b.tt_lag_ms if b.tt_lag_ms is not None else np.full(len(b.tw), -50.0)
    content = np.maximum.accumulate(b.tw + (np.where(np.isfinite(lag), lag, -50.0) * 1e6).astype(np.int64))
    tex = np.minimum(tr.tt, tr.tw)
    m = (tex >= w.start * NS) & (tex < w.end * NS)
    tex, px, q, tb = tex[m], tr.px[m].astype(np.int64), tr.qty[m].astype(float), tr.taker_buy[m]
    if len(tex) == 0:
        return None
    o = np.lexsort((tex, tb))
    tex, px, q, tb = tex[o], px[o], q[o], tb[o]
    new = np.ones(len(tex), bool)
    new[1:] = (tb[1:] != tb[:-1]) | (np.diff(tex) > GAP_MS * 1_000_000)
    ep = np.cumsum(new) - 1
    st = np.nonzero(new)[0]
    t_end = np.maximum.reduceat(tex, st)[ep]
    ref = np.searchsorted(content, tex[st], side="left") - 1  # venue time strictly before the burst
    ok_ep = (ref >= 0) & (tex[st] - content[np.clip(ref, 0, None)] < 2 * NS)
    r = np.clip(ref, 0, None)[ep]
    lev_px = np.where(tb[:, None], b.ask_px[r], b.bid_px[r]).astype(np.int64)
    lev_q = np.where(tb[:, None], b.ask_qty[r], b.bid_qty[r]).astype(float)
    hit = lev_px == px[:, None]
    found = hit.any(1)
    rank = np.where(found, hit.argmax(1), -1)
    q0 = (lev_q * hit).sum(1)
    # contracts at the same price traded earlier in the same burst
    g = np.lexsort((tex, px, ep))
    gk = np.r_[True, (ep[g][1:] != ep[g][:-1]) | (px[g][1:] != px[g][:-1])]
    cs = np.cumsum(q[g])
    base = np.maximum.accumulate(np.where(gk, cs - q[g], 0.0))
    ahead = np.empty(len(q))
    ahead[g] = cs - q[g] - base
    gid = np.cumsum(gk) - 1
    vol_g = np.bincount(gid, weights=q[g])
    vol = np.empty(len(q))
    vol[g] = vol_g[gid]
    s = np.where(tb, 1.0, -1.0)
    mid = _mid(b.bid_px[:, 0], b.ask_px[:, 0])

    def mid_at(t: np.ndarray) -> np.ndarray:
        i = np.clip(np.searchsorted(b.tw, t, side="right") - 1, 0, None)
        return np.where(t >= w.end * NS, float(y), mid[i])

    age_best = np.where(tb, _run_age(b.tw, b.ask_px[:, 0])[r], _run_age(b.tw, b.bid_px[:, 0])[r])
    return {
        "ok": ok_ep[ep], "dur": np.full(len(q), w.end - w.start), "blk": np.full(len(q), w.start // 900),
        "ep": ep, "q": q, "px": px.astype(float), "s": s, "rank": rank, "q0": q0, "ahead": ahead,
        "vol": vol, "age": age_best, "tte": w.end - tex / NS,
        "spread": (b.ask_px[r, 0] - b.bid_px[r, 0]).astype(float),
        "m5": -s * (mid_at(t_end + 5 * NS) - px), "m30": -s * (mid_at(t_end + 30 * NS) - px),
        "set": -s * (float(y) - px),
    }  # fmt: skip


def collect(cache: Cache, t0: int, t1: int) -> tuple[dict[str, np.ndarray], np.ndarray]:
    brti = cache.brti_raw(t0 - 3600, t1 + 3600)
    cols: dict[str, list[np.ndarray]] = {}
    blocks = set()
    off = 0
    for slug in cache.slugs(t0, t1):
        w = cache.window(slug)
        blocks.add(w.start // 900)
        y = settle_from_index(brti, w.start, w.end)
        rows = None if y is None else window_rows(w, y)
        if rows is None:
            continue
        rows["ep"] = rows["ep"] + off
        off = int(rows["ep"].max()) + 1
        for k, v in rows.items():
            cols.setdefault(k, []).append(v)
    return {k: np.concatenate(v) for k, v in cols.items()}, np.array(sorted(blocks))


def frac_split(r: dict[str, np.ndarray]) -> np.ndarray:
    """Contracts of each print falling in each position bucket (n x 6)."""
    q0 = np.where(r["rank"] >= 0, r["q0"], 0.0)
    lo, hi = r["ahead"], r["ahead"] + r["q"]
    out = np.zeros((len(lo), len(FRAC_NAMES)))
    for k in range(len(FRAC) - 1):
        a, z = FRAC[k] * q0, FRAC[k + 1] * q0
        out[:, k] = np.clip(np.minimum(hi, z) - np.maximum(lo, a), 0.0, None)
    out[:, -1] = np.clip(hi - np.maximum(lo, q0), 0.0, None)
    return out


def tstat(x: np.ndarray) -> float:
    sd = x.std(ddof=1) if len(x) > 1 else 0.0
    return float(x.mean() / (sd / math.sqrt(len(x)))) if sd > 0 else 0.0


class Acc:
    """Per-block sums over several periods, for clustered t-scores."""

    def __init__(self) -> None:
        self.parts: dict[str, list[np.ndarray]] = {}

    def add(self, key: str, blk_idx: np.ndarray, w: np.ndarray, nb: int) -> None:
        fin = np.isfinite(w)
        self.parts.setdefault(key, []).append(np.bincount(blk_idx[fin], weights=w[fin], minlength=nb))

    def get(self, key: str) -> np.ndarray:
        return np.concatenate(self.parts[key])


def main(argv: list[str] | None = None) -> None:
    args = list(argv if argv is not None else sys.argv[1:])
    cache = Cache(Path(args[0]))
    periods = [tuple(int(datetime.strptime(x, "%Y%m%d%H").replace(tzinfo=UTC).timestamp())
                     for x in p.split("-")) for p in args[1:]]  # fmt: skip
    acc = Acc()
    days = 0.0
    for t0, t1 in periods:
        r, blocks = collect(cache, t0, t1)
        days += len(blocks) * 900 / 86400
        nb = len(blocks)
        bi = np.searchsorted(blocks, r["blk"])
        split = frac_split(r)
        for dn, dur in (("15m", 900), ("5m", 300)):
            base = r["ok"] & (r["dur"] == dur) & (r["tte"] > 35)
            for k, name in enumerate(FRAC_NAMES):
                acc.add(f"{dn}|pos|{name}|q", bi[base], split[base, k], nb)
                for h in HORIZ:
                    acc.add(f"{dn}|pos|{name}|{h}", bi[base], split[base, k] * r[h][base] / 100, nb)
            shown = base & (r["rank"] >= 0)
            cleared = r["vol"] >= 0.999 * r["q0"]
            for name, m in (("level not cleared by the burst", shown & ~cleared),
                            ("level cleared by the burst", shown & cleared),
                            ("at the best price", shown & (r["rank"] == 0)),
                            ("behind the best price", shown & (r["rank"] > 0))):  # fmt: skip
                acc.add(f"{dn}|cut|{name}|q", bi[m], r["q"][m], nb)
                for h in HORIZ:
                    acc.add(f"{dn}|cut|{name}|{h}", bi[m], r["q"][m] * r[h][m] / 100, nb)
            for k, name in enumerate(AGE_NAMES):
                m = shown & (r["rank"] == 0) & (r["age"] >= AGE_EDGES[k]) & (r["age"] < AGE_EDGES[k + 1])
                acc.add(f"{dn}|age|{name}|q", bi[m], r["q"][m], nb)
                for h in HORIZ:
                    acc.add(f"{dn}|age|{name}|{h}", bi[m], r["q"][m] * r[h][m] / 100, nb)
            # one contract always resting at a fixed share of the way down the best-price queue
            best = base & (r["rank"] == 0)
            first = best & (r["ahead"] == 0)  # one row per (burst, best price)
            for f in RANKS:
                m = first & (r["vol"] > f * r["q0"])
                acc.add(f"{dn}|rank|{f}|q", bi[m], np.ones(m.sum()), nb)
                for h in HORIZ:
                    acc.add(f"{dn}|rank|{f}|{h}", bi[m], r[h][m] / 100, nb)
            acc.add(f"{dn}|rank|bursts|q", bi[first], np.ones(first.sum()), nb)
    print(f"periods {args[1:]}: {days:.2f} days of 15-minute blocks. Simulation-free measurement on public prints.")
    for dn in ("15m", "5m"):
        tot_q = sum(acc.get(f"{dn}|pos|{n}|q").sum() for n in FRAC_NAMES)
        tot = {h: sum(acc.get(f"{dn}|pos|{n}|{h}").sum() for n in FRAC_NAMES) for h in HORIZ}
        print(f"\n=== {dn} windows: {tot_q:,.0f} printed contracts ({tot_q / days:,.0f}/day). Resting side, all makers: "
              + ", ".join(f"{lab} ${tot[h] / days:+,.0f}/day ({100 * tot[h] / tot_q:+.2f}c/ct)"
                          for h, lab in zip(HORIZ, ("5 s", "30 s", "settlement"), strict=True)))  # fmt: skip

        def table(kind: str, names: list[str], title: str, dn: str = dn, tot_q: float = tot_q) -> None:
            print(f"  -- {title}")
            for n in names:
                qv = acc.get(f"{dn}|{kind}|{n}|q").sum()
                cells = []
                for h in HORIZ:
                    v = acc.get(f"{dn}|{kind}|{n}|{h}")
                    cells.append(f"{100 * v.sum() / max(qv, 1):+6.2f}c ${v.sum() / days:+8,.0f}/day t {tstat(v):+5.1f}")
                print(f"    {n:32s} {100 * qv / tot_q:5.1f}% of volume | 5 s {cells[0]} | 30 s {cells[1]} | settle {cells[2]}")

        table("pos", FRAC_NAMES, "by position in the queue at the price when the burst started")
        table("cut", ["level not cleared by the burst", "level cleared by the burst",
                      "at the best price", "behind the best price"], "by what the burst did")  # fmt: skip
        table("age", AGE_NAMES, "fills at the best price, by how long that price had been the best")
        nbursts = acc.get(f"{dn}|rank|bursts|q").sum()
        print(f"  -- one contract always resting at the best price on both sides, by place in the queue ({nbursts / days:,.0f} bursts/day)")
        for f in RANKS:
            n = acc.get(f"{dn}|rank|{f}|q").sum()
            cells = []
            for h in HORIZ:
                v = acc.get(f"{dn}|rank|{f}|{h}")
                cells.append(f"{100 * v.sum() / max(n, 1):+6.2f}c per fill, ${v.sum() / days:+7.2f}/day t {tstat(v):+5.1f}")
            print(f"    {100 * f:4.0f}% of the way back: filled in {100 * n / nbursts:5.1f}% of bursts ({n / days:6,.0f} fills/day)"
                  f" | 5 s {cells[0]} | 30 s {cells[1]} | settle {cells[2]}")


if __name__ == "__main__":
    main()
