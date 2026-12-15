"""What do takers ("sweepers") earn on PM US BTC windows? Scored from public prints.

Part A (this file's `episodes` + `report`): group taker prints into episodes (same window, same
side, execution times within GAP_MS of each other). For each episode:
  depth   = how many cents the worst fill went through the opposite best shown in the last book
            snapshot received strictly before the first execution (0 = took only the best level)
  gross   = sum q * s * (settle - px)   (s = +1 taker bought YES), also markouts vs the mid
            1/5/30 s after the last execution
  fee     = THETA * p * (1 - p) per contract (p in dollars), unrounded; `reb` = 30% of it (70%
            rebate, through 2026-12-31), `base` = all of it. Cent rounding per order is ignored.
About a quarter of PM US executions never print, so totals are a lower bound on taker volume.

Design data only: refuses periods that overlap sealed hours.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from .data import Cache, settle_from_index
from .leadlag import SEALED_NS
from .tape import NS

GAP_MS = 50
THETA = 0.0695
REBATE = 0.70


def fee_c(px_c: np.ndarray) -> np.ndarray:
    """Full taker fee in cents per contract at price px (cents)."""
    p = px_c / 100.0
    return THETA * p * (1 - p) * 100.0


def episodes(cache: Cache, t0: int, t1: int) -> dict[str, np.ndarray]:
    brti = cache.brti_raw(t0 - 3600, t1 + 3600)
    keys = [
        "win",
        "dur",
        "tte",
        "side",
        "qty",
        "depth",
        "nlev",
        "cost",
        "gross",
        "mk1",
        "mk5",
        "mk30",
        "fee",
        "spread0",
        "t",
    ]
    cols: dict[str, list] = {k: [] for k in keys}
    for wi, slug in enumerate(cache.slugs(t0, t1)):
        w = cache.window(slug)
        y = settle_from_index(brti, w.start, w.end)
        b, tr = w.book, w.trades
        if y is None or len(b.tw) == 0 or len(tr.tw) == 0:
            continue
        tex = np.minimum(tr.tt, tr.tw)
        m = (tex >= w.start * NS) & (tex < w.end * NS)
        tex, px, q, tb = tex[m], tr.px[m].astype(float), tr.qty[m], tr.taker_buy[m]
        if len(tex) == 0:
            continue
        o = np.lexsort((tex, tb))
        tex, px, q, tb = tex[o], px[o], q[o], tb[o]
        new = np.ones(len(tex), bool)
        new[1:] = (tb[1:] != tb[:-1]) | (np.diff(tex) > GAP_MS * 1_000_000)
        st = np.nonzero(new)[0]
        en = np.append(st[1:], len(tex)) - 1
        s = np.where(tb[st], 1.0, -1.0)
        i0 = np.searchsorted(b.tw, tex[st], side="left") - 1
        ok = i0 >= 0
        bb, ba = b.bid_px[i0, 0].astype(float), b.ask_px[i0, 0].astype(float)
        ok &= (bb > 0) & (ba > 0)
        qsum = np.add.reduceat(q, st)
        cost = np.add.reduceat(q * px, st)
        worst = np.where(
            s > 0, np.maximum.reduceat(px, st), np.minimum.reduceat(px, st)
        )
        depth = np.where(s > 0, worst - ba, bb - worst)
        nlev = np.array(
            [len(np.unique(px[a : z + 1])) for a, z in zip(st, en, strict=True)]
        )

        def mid_at(t: np.ndarray, b=b, end_ns: int = w.end * NS, yc: float = float(y)):
            i = np.searchsorted(b.tw, t, side="right") - 1
            x = np.where(
                (b.bid_px[i, 0] > 0) & (b.ask_px[i, 0] > 0),
                (b.bid_px[i, 0] + b.ask_px[i, 0]) / 2,
                np.nan,
            )
            return np.where(t >= end_ns, yc, x)

        tend = tex[en]
        out = {
            "win": np.full(len(st), wi),
            "dur": np.full(len(st), w.end - w.start),
            "tte": w.end - tex[st] / NS,
            "side": s,
            "qty": qsum,
            "depth": depth,
            "nlev": nlev,
            "cost": cost,
            "gross": s * (y * qsum - cost),
            "fee": np.add.reduceat(q * fee_c(px), st),
            "spread0": ba - bb,
            "t": tex[st],
        }
        for h in (1, 5, 30):
            out[f"mk{h}"] = s * (mid_at(tend + h * NS) * qsum - cost)
        for k in keys:
            cols[k].append(out[k][ok])
    return {k: np.concatenate(v) for k, v in cols.items()}


def boot_ci(e: dict[str, np.ndarray], val: np.ndarray, m: np.ndarray, n: int = 1000):
    """90% CI of sum(val)/sum(qty) over episodes in m, resampling whole windows."""
    rng = np.random.default_rng(0)
    wins, inv = np.unique(e["win"][m], return_inverse=True)
    if len(wins) < 5:
        return float("nan"), float("nan")
    nu = np.bincount(inv, weights=val[m], minlength=len(wins))
    de = np.bincount(inv, weights=e["qty"][m], minlength=len(wins))
    i = rng.integers(0, len(wins), (n, len(wins)))
    r = nu[i].sum(1) / de[i].sum(1)
    return float(np.percentile(r, 5)), float(np.percentile(r, 95))


def report(e: dict[str, np.ndarray], days: float) -> str:
    q = e["qty"]
    net_reb = e["gross"] - (1 - REBATE) * e["fee"]
    net_base = e["gross"] - e["fee"]
    lines = [
        (
            f"episodes {len(q)}, contracts {q.sum():.0f}, windows {len(np.unique(e['win']))}, "
            f"covered {days:.2f} days"
        ),
        (
            f"{'class':26s} {'episodes':>8s} {'contracts':>10s} {'mk5':>6s} {'mk30':>6s} "
            f"{'gross':>6s} {'CI90':>15s} {'fee':>5s} {'net_reb':>7s} {'CI90':>15s} "
            f"{'$/day reb':>10s} {'$/day base':>10s}"
        ),
    ]

    def row(name: str, m: np.ndarray) -> None:
        if m.sum() == 0:
            return
        qq = q[m].sum()
        g = e["gross"][m].sum() / qq
        lo, hi = boot_ci(e, e["gross"], m)
        nlo, nhi = boot_ci(e, net_reb, m)
        fin5 = m & np.isfinite(e["mk5"])
        fin30 = m & np.isfinite(e["mk30"])
        lines.append(
            f"{name:26s} {m.sum():8d} {qq:10.0f} "
            f"{e['mk5'][fin5].sum() / q[fin5].sum():6.2f} "
            f"{e['mk30'][fin30].sum() / q[fin30].sum():6.2f} "
            f"{g:6.2f} [{lo:6.2f},{hi:6.2f}] {e['fee'][m].sum() / qq:5.2f} "
            f"{net_reb[m].sum() / qq:7.2f} [{nlo:6.2f},{nhi:6.2f}] "
            f"{net_reb[m].sum() / 100 / days:10.0f} {net_base[m].sum() / 100 / days:10.0f}"
        )

    allm = np.ones(len(q), bool)
    for dname, dm in (
        ("ALL", allm),
        ("15m", e["dur"] == 900),
        ("5m", e["dur"] == 300),
    ):
        lines.append(f"-- {dname}: c/contract; taker side")
        row("all takers", dm)
        row("depth 0 (best only)", dm & (e["depth"] <= 0))
        row("depth 1c through", dm & (e["depth"] == 1))
        row("depth 2c through", dm & (e["depth"] == 2))
        row("depth >=3c through", dm & (e["depth"] >= 3))
        for lo_, hi_ in ((0, 50), (50, 500), (500, 5000), (5000, 1e12)):
            row(f"size [{lo_:.0f},{hi_:.0f})", dm & (q >= lo_) & (q < hi_))
        for lo_, hi_ in ((0, 30), (30, 120), (120, 1e9)):
            row(
                f"time to end [{lo_:.0f},{hi_:.0f}) s",
                dm & (e["tte"] >= lo_) & (e["tte"] < hi_),
            )
        row("sweep: >=2 levels, >=500", dm & (e["nlev"] >= 2) & (q >= 500))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    args = argv if argv is not None else sys.argv[1:]
    cache = Cache(Path(args[0]))
    parts = []
    days = 0.0
    for a, b in zip(args[1::2], args[2::2], strict=True):
        t0 = int(datetime.fromisoformat(a).replace(tzinfo=UTC).timestamp())
        t1 = int(datetime.fromisoformat(b).replace(tzinfo=UTC).timestamp())
        if any(t0 * NS < hi and lo < t1 * NS for lo, hi in SEALED_NS):
            raise SystemExit("period overlaps sealed hours")
        parts.append(episodes(cache, t0, t1))
        # covered time = 15m windows with a usable book and prints
        w15 = np.unique(parts[-1]["win"][parts[-1]["dur"] == 900])
        days += len(w15) * 900 / 86400
        e1 = parts[-1]
        e1["win"] = e1["win"] + 1_000_000 * len(parts)
    e = {k: np.concatenate([p[k] for p in parts]) for k in parts[0]}
    print(report(e, days))


if __name__ == "__main__":
    main()
