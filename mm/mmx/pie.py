"""How much do the market's existing makers earn? Scored from public prints, no strategy involved.

Every print has a resting maker on the other side of the taker. Per contract, the maker earns
  vs settlement:  side * (settle - px)        (side = +1 if the maker bought YES)
  spread:         side * (mid_before - px)    (what the taker paid over the mid)
  markout h:      side * (mid_after_h - px)
so  markout = spread + mid move, and the mid move (mostly negative for makers) is adverse selection.
mid_before is the last book snapshot received strictly before the print's execution time
min(tradeTime, receive); markouts are measured from the execution time.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from .data import Cache, settle_from_index

NS = 1_000_000_000


def maker_rows(cache: Cache, t0: int, t1: int) -> dict[str, np.ndarray]:
    brti = cache.brti_raw(t0 - 3600, t1 + 3600)
    cols: dict[str, list] = {
        k: []
        for k in (
            "win",
            "dur",
            "tte",
            "px",
            "qty",
            "side",
            "edge",
            "spread",
            "mk1",
            "mk5",
            "mk30",
            "at_best",
            "book_spread",
        )
    }
    for wi, slug in enumerate(cache.slugs(t0, t1)):
        w = cache.window(slug)
        y = settle_from_index(brti, w.start, w.end)
        b, tr = w.book, w.trades
        if y is None or len(b.tw) == 0 or len(tr.tw) == 0:
            continue
        tex = np.minimum(
            tr.tt, tr.tw
        )  # execution time; some prints arrive seconds late
        m = (tex >= w.start * NS) & (tex < w.end * NS)
        tw, px, q, tb = tex[m], tr.px[m], tr.qty[m], tr.taker_buy[m]
        i0 = np.searchsorted(b.tw, tw, side="left") - 1
        ok = i0 >= 0
        tw, px, q, tb, i0 = tw[ok], px[ok], q[ok], tb[ok], i0[ok]
        bb, ba = b.bid_px[i0, 0], b.ask_px[i0, 0]
        two = (bb > 0) & (ba > 0)
        mid0 = np.where(two, (bb + ba) / 2, np.nan)
        side = np.where(tb, -1, 1)  # taker bought YES -> maker sold
        best = np.where(tb, px == ba, px == bb)

        def mid_at(
            t: np.ndarray, b=b, end_ns: int = w.end * NS, yc: float = float(y)
        ) -> np.ndarray:
            i = np.searchsorted(b.tw, t, side="right") - 1
            x = np.where(
                (b.bid_px[i, 0] > 0) & (b.ask_px[i, 0] > 0),
                (b.bid_px[i, 0] + b.ask_px[i, 0]) / 2,
                np.nan,
            )
            return np.where(t >= end_ns, yc, x)

        cols["win"].append(np.full(len(tw), wi))
        cols["dur"].append(np.full(len(tw), w.end - w.start))
        cols["tte"].append(w.end - tw / NS)
        cols["px"].append(px)
        cols["qty"].append(q)
        cols["side"].append(side)
        cols["edge"].append(side * (y - px))
        cols["spread"].append(side * (mid0 - px))
        for h in (1, 5, 30):
            cols[f"mk{h}"].append(side * (mid_at(tw + h * NS) - px))
        cols["at_best"].append(best)
        cols["book_spread"].append(np.where(two, ba - bb, np.nan))
    return {k: np.concatenate(v) for k, v in cols.items()}


def wmean(x: np.ndarray, q: np.ndarray, m: np.ndarray) -> float:
    s = m & np.isfinite(x)
    return float((x[s] * q[s]).sum() / q[s].sum()) if q[s].sum() > 0 else float("nan")


def cluster_ci(
    r: dict[str, np.ndarray], key: str, m: np.ndarray, n_boot: int = 1000, seed: int = 0
):
    """90% CI of the qty-weighted mean, resampling whole windows."""
    rng = np.random.default_rng(seed)
    s = m & np.isfinite(r[key])
    wins = np.unique(r["win"][s])
    num = {wv: 0.0 for wv in wins}
    den = {wv: 0.0 for wv in wins}
    for wv, x, q in zip(r["win"][s], r[key][s], r["qty"][s], strict=True):
        num[wv] += x * q
        den[wv] += q
    nu = np.array([num[wv] for wv in wins])
    de = np.array([den[wv] for wv in wins])
    bs = []
    for _ in range(n_boot):
        i = rng.integers(0, len(wins), len(wins))
        bs.append(nu[i].sum() / de[i].sum())
    return float(np.percentile(bs, 5)), float(np.percentile(bs, 95))


def report(r: dict[str, np.ndarray]) -> str:
    q = r["qty"]
    lines = []
    allm = np.ones(len(q), bool)
    lo, hi = cluster_ci(r, "edge", allm)
    lines.append(
        f"prints {len(q)}, contracts {q.sum():.0f}, windows {len(np.unique(r['win']))}"
    )
    lines.append(
        f"maker gross P&L vs settlement: ${(r['edge'] * q).sum() / 100:.0f}; "
        f"{wmean(r['edge'], q, allm):.2f} c/ct, 90% CI [{lo:.2f}, {hi:.2f}]"
    )
    lines.append("c/ct   spread  mk1    mk5    mk30   settle | contracts")

    def row(name: str, m: np.ndarray) -> None:
        lines.append(
            f"{name:22s} "
            + " ".join(
                f"{wmean(r[k], q, m):6.2f}"
                for k in ("spread", "mk1", "mk5", "mk30", "edge")
            )
            + f" | {q[m].sum():8.0f}"
        )

    row("all", allm)
    for d in (300, 900):
        row(f"dur {d}", r["dur"] == d)
    for a, b in ((0, 30), (30, 60), (60, 120), (120, 300), (300, 900)):
        row(f"tte [{a},{b})", (r["tte"] >= a) & (r["tte"] < b))
    for a, b in ((1, 10), (10, 25), (25, 40), (40, 60), (60, 75), (75, 90), (90, 100)):
        row(f"px [{a},{b})", (r["px"] >= a) & (r["px"] < b))
    for a, b in ((0, 5), (5, 25), (25, 100), (100, 500), (500, 1e9)):
        row(f"print qty [{a},{b:.0f})", (q >= a) & (q < b))
    for a, b in (
        (-1e9, 0.25),
        (0.25, 0.75),
        (0.75, 1.25),
        (1.25, 1.75),
        (1.75, 2.75),
        (2.75, 4.25),
        (4.25, 1e9),
    ):
        row(f"dist from mid [{a},{b})", (r["spread"] >= a) & (r["spread"] < b))
    row("at best", r["at_best"])
    row("through best", ~r["at_best"])
    for a, b in ((1, 2), (2, 3), (3, 6), (6, 100)):
        row(f"book spread [{a},{b})", (r["book_spread"] >= a) & (r["book_spread"] < b))
    return "\n".join(lines)


def main() -> None:
    cache = Cache(Path(sys.argv[1]))
    t0 = int(datetime.fromisoformat(sys.argv[2]).replace(tzinfo=UTC).timestamp())
    t1 = int(datetime.fromisoformat(sys.argv[3]).replace(tzinfo=UTC).timestamp())
    if (
        t1 > int(datetime(2026, 11, 26, 10, tzinfo=UTC).timestamp())
        and "--allow-spent" not in sys.argv
    ):
        raise SystemExit(
            "holdout hours are spent for v1; pass --allow-spent to read them for diagnosis"
        )
    print(report(maker_rows(cache, t0, t1)))


if __name__ == "__main__":
    main()
