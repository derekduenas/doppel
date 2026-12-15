"""A sweeper rule we could run: take the stale PM US quote when a fast feed has just moved.

At each 100 ms decision time t in a window (20 s after the start to 20 s before the end, mid in
[10, 90], book spread <= max_spread):
  signal_c = dP/dD (cents per $, model track) * (feed(t) - feed(t - W))        [receive time]
  if signal_c >= thr: buy YES;  if <= -thr: sell YES.
The order is an immediate-or-cancel limit `levels` cents through the best price seen at t, for at
most `cap` contracts, arriving at t + latency. One order per window side per cooldown.

Fill models (what is there to hit on arrival):
  optim   the snapshot in effect on arrival (usually the one the decision was made on, whose
          content is already ~50 ms old when received): we win every race.
  race    as optim, minus public prints on our side at that price whose venue time lies between
          the snapshot's venue time and our arrival: takers who got there first are netted out;
          maker cancels in that gap are not (still optimistic about cancels).
  strict  the first snapshot received after arrival: only what nobody took or pulled.
  verified  liquidity that provably existed at or after our arrival: what is still shown at that
          price in the first snapshot after arrival, plus public prints on our side at that price
          with venue time between our arrival (+ margin) and that snapshot's venue time. Quotes a
          maker pulled in that gap without being hit are not counted.

P&L per order = side * (settle * q - cost) - fee. Fee = THETA * sum(q * p * (1 - p)), rounded UP to
a whole cent per order (rounding direction unverified); rebated tier pays 30% of the rounded fee.

Design data only: refuses periods that overlap sealed hours.
"""

from __future__ import annotations

import math
import pickle
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from .data import Cache, settle_from_index
from .leadlag import SEALED_NS
from .sentinel import LeadFeed
from .sweeper import REBATE, THETA
from .tape import NS

GRID = 100_000_000
COOLDOWN = 2 * NS
COLS = ["win", "dur", "side", "px0", "qty", "cost", "gross", "mk5", "fee", "shown", "t"]


def feed_at(f: LeadFeed, t: np.ndarray) -> np.ndarray:
    i = np.searchsorted(f.tw, t, side="right") - 1
    return np.where(i >= 0, f.px[np.clip(i, 0, None)], np.nan)


def verified_take(
    b, tex, tpx, tq, tb, jn: int, s: int, px0: int, levels: int, cap: float,
    arrive: int, margin_ms: int, t: int,
) -> tuple[float, float, float]:  # fmt: skip
    """Contracts, cost (cents) and sum q*p*(1-p) fillable under the `verified` model.

    jn is the first snapshot received after arrival. Counted per price level from the best
    seen at decision time out to `levels` cents through: size still shown at that price in
    snapshot jn, plus prints on our side at that price with venue time in
    (arrive + margin, venue time of snapshot jn]."""
    q = cost = feesum = 0.0
    if jn >= len(b.tw) or b.tw[jn] - t >= 1_500_000_000:
        return q, cost, feesum
    lag = b.tt_lag_ms[jn] if b.tt_lag_ms is not None else float("nan")
    content = int(b.tw[jn]) + int((lag if math.isfinite(lag) else -50.0) * 1e6)
    a, z = np.searchsorted(tex, [arrive + margin_ms * 1_000_000, content], side="right")
    npx = b.ask_px[jn] if s > 0 else b.bid_px[jn]
    nq = b.ask_qty[jn] if s > 0 else b.bid_qty[jn]
    room = cap
    for step in range(levels + 1):
        px_l = px0 + s * step
        if not 1 <= px_l <= 99 or room <= 0:
            break
        still = float(nq[npx == px_l].sum())
        hit = (tpx[a:z] == px_l) & (tb[a:z] == (s > 0))
        take = min(room, still + float(tq[a:z][hit].sum()))
        q += take
        cost += take * px_l
        feesum += take * (px_l / 100) * (1 - px_l / 100)
        room -= take
    return q, cost, feesum


def run_rule(
    cache: Cache,
    tracks: dict,
    feed: LeadFeed,
    t0: int,
    t1: int,
    w_ms: int,
    thr: float,
    lat_ms: int,
    max_spread: int = 2,
    model: str = "optim",
    cap: float = 100.0,
    levels: int = 0,
    margin_ms: int = 0,
) -> dict[str, np.ndarray]:
    brti = cache.brti_raw(t0 - 3600, t1 + 3600)
    rows: list[tuple] = []
    for wi, slug in enumerate(cache.slugs(t0, t1)):
        w = cache.window(slug)
        y = settle_from_index(brti, w.start, w.end)
        ft = tracks.get(slug)
        b, tr = w.book, w.trades
        if y is None or ft is None or len(b.tw) < 10 or b.tt_lag_ms is None:
            continue
        tex = np.minimum(tr.tt, tr.tw)
        o = np.argsort(tex, kind="stable")
        tex, tpx, tq, tb = tex[o], tr.px[o], tr.qty[o], tr.taker_buy[o]
        grid = np.arange((w.start + 20) * NS, (w.end - 20) * NS, GRID, dtype=np.int64)
        g = np.searchsorted(ft.grid_ns, grid, side="right") - 1
        sig = ft.dpdd_c[np.clip(g, 0, None)] * (
            feed_at(feed, grid) - feed_at(feed, grid - w_ms * 1_000_000)
        )
        i = np.searchsorted(b.tw, grid, side="right") - 1
        ok = (i >= 0) & np.isfinite(sig) & (np.abs(sig) >= thr)
        ok &= grid - b.tw[np.clip(i, 0, None)] < 1_500_000_000  # book not stale
        last = {1: -(10**18), -1: -(10**18)}
        for k in np.nonzero(ok)[0]:
            s = 1 if sig[k] > 0 else -1
            t = int(grid[k])
            if t - last[s] < COOLDOWN:
                continue
            bb, ba = int(b.bid_px[i[k], 0]), int(b.ask_px[i[k], 0])
            if bb <= 0 or ba <= 0 or ba - bb > max_spread:
                continue
            if not 10 <= (bb + ba) / 2 <= 90:
                continue
            last[s] = t
            px0 = ba if s > 0 else bb
            limit = px0 + s * levels
            arrive = t + lat_ms * 1_000_000
            j = int(np.searchsorted(b.tw, arrive, side="right")) - 1
            shown0 = float((b.ask_qty if s > 0 else b.bid_qty)[i[k], 0])
            q = cost = feesum = 0.0
            if model == "verified":
                q, cost, feesum = verified_take(
                    b,
                    tex,
                    tpx,
                    tq,
                    tb,
                    j + 1,
                    s,
                    px0,
                    levels,
                    cap,
                    arrive,
                    margin_ms,
                    t,
                )
            else:
                if model == "strict":
                    j += 1
                if j < len(b.tw) and b.tw[j] - t < 1_500_000_000:
                    lpx = b.ask_px[j] if s > 0 else b.bid_px[j]
                    lq = b.ask_qty[j] if s > 0 else b.bid_qty[j]
                    room = cap
                    for px_l, q_l in zip(lpx, lq, strict=True):
                        px_l = int(px_l)
                        if px_l <= 0 or room <= 0:
                            break
                        if (s > 0 and px_l > limit) or (s < 0 and px_l < limit):
                            break
                        avail = float(q_l)
                        if model == "race":
                            lag = b.tt_lag_ms[j]
                            content = b.tw[j] + int(
                                (lag if math.isfinite(lag) else -50.0) * 1e6
                            )
                            a, z = np.searchsorted(tex, [content, arrive], side="right")
                            m = (tpx[a:z] == px_l) & (tb[a:z] == (s > 0))
                            avail -= float(tq[a:z][m].sum())
                        take = min(room, max(avail, 0.0))
                        q += take
                        cost += take * px_l
                        feesum += take * (px_l / 100) * (1 - px_l / 100)
                        room -= take
            fee = (
                math.ceil(THETA * feesum * 100 - 1e-9) if q > 0 else 0.0
            )  # cents per order
            j5 = int(np.searchsorted(b.tw, t + 5 * NS, side="right")) - 1
            b5, a5 = int(b.bid_px[j5, 0]), int(b.ask_px[j5, 0])
            m5 = (
                float(y)
                if t + 5 * NS >= w.end * NS
                else ((b5 + a5) / 2 if b5 > 0 and a5 > 0 else np.nan)
            )
            rows.append(
                (wi, w.end - w.start, s, px0, q, cost, s * (y * q - cost),
                 s * (m5 * q - cost), fee, shown0, t)
            )  # fmt: skip
    a = np.array(rows, dtype=float).reshape(-1, len(COLS))
    return dict(zip(COLS, a.T, strict=True))


def block_t(
    r: dict[str, np.ndarray], m: np.ndarray, n_blocks: int, fee_w: float
) -> dict:
    """P&L per 15-minute block (5m and 15m windows pooled) and its t-score over all blocks."""
    pnl = (r["gross"] - fee_w * r["fee"]) * m / 100.0
    blk = (r["t"] // (900 * NS)).astype(np.int64)
    _, inv = np.unique(blk, return_inverse=True)
    per = np.bincount(inv, weights=pnl)
    per = np.concatenate([per, np.zeros(max(n_blocks - len(per), 0))])
    sd = per.std(ddof=1)
    return {
        "usd": float(per.sum()),
        "t": float(per.mean() / (sd / math.sqrt(len(per)))) if sd > 0 else 0.0,
        "n_blocks": len(per),
    }


def summarize(r: dict[str, np.ndarray], days: float, m: np.ndarray) -> str:
    q = r["qty"] * m
    n_sig, n_fill = int(m.sum()), int((q > 0).sum())
    if q.sum() == 0:
        return f"signals {n_sig:6d} fills      0"
    net = (r["gross"] - (1 - REBATE) * r["fee"]) * m
    base = (r["gross"] - r["fee"]) * m
    wins, inv = np.unique(r["win"], return_inverse=True)
    nu = np.bincount(inv, weights=net, minlength=len(wins))
    de = np.bincount(inv, weights=q, minlength=len(wins))
    keep = de > 0
    nu, de = nu[keep], de[keep]
    rng = np.random.default_rng(0)
    ii = rng.integers(0, len(nu), (1000, len(nu)))
    bs = nu[ii].sum(1) / de[ii].sum(1)
    tot = nu[ii].sum(1) / 100 / days
    fin = np.isfinite(r["mk5"]) & m
    # capital: premium paid per window (buys cost px, sells cost 100 - px per contract)
    prem = np.where(r["side"] > 0, r["cost"], 100 * r["qty"] - r["cost"]) * m
    pw = np.bincount(inv, weights=prem, minlength=len(wins)) / 100
    return (
        f"fills {n_fill:5d}/{n_sig:5d} contracts {q.sum():9.0f} avg/order {q.sum() / max(n_fill, 1):6.0f} "
        f"mk5 {r['mk5'][fin].sum() / q[fin].sum():+5.2f} gross {(r['gross'] * m).sum() / q.sum():+5.2f} "
        f"net_reb {net.sum() / q.sum():+5.2f} [{np.percentile(bs, 5):+5.2f},{np.percentile(bs, 95):+5.2f}] "
        f"$/day reb {net.sum() / 100 / days:+7.0f} [{np.percentile(tot, 5):+7.0f},{np.percentile(tot, 95):+7.0f}] "
        f"base {base.sum() / 100 / days:+7.0f} | premium/window p95 ${np.percentile(pw[pw > 0], 95):7.0f}"
    )


def main(argv: list[str] | None = None) -> None:
    args = argv if argv is not None else sys.argv[1:]
    cache = Cache(Path(args[0]))
    with Path(args[1]).open("rb") as fh:
        tracks = pickle.load(fh)
    t0 = int(datetime.fromisoformat(args[2]).replace(tzinfo=UTC).timestamp())
    t1 = int(datetime.fromisoformat(args[3]).replace(tzinfo=UTC).timestamp())
    if any(t0 * NS < hi and lo < t1 * NS for lo, hi in SEALED_NS):
        raise SystemExit("period overlaps sealed hours")
    thr = float(args[4]) if len(args) > 4 else 4.0
    days = sum(1 for s in cache.slugs(t0, t1) if "-15m-" in s) * 900 / 86400
    d = cache.lead("lead_binance_perp_trades", t0 - 120, t1 + 120)
    f = LeadFeed(d["tw"], d["px"])
    print(
        f"binance_perp signal, W 200 ms, thr {thr:.0f}c; covered {days:.2f} days; c/contract"
    )
    for model in ("optim", "race", "strict"):
        for lat in (10, 50):
            for cap, levels in ((10, 0), (100, 0), (500, 0), (2000, 0), (500, 1), (2000, 1), (2000, 2), (10000, 2)):  # fmt: skip
                r = run_rule(cache, tracks, f, t0, t1, 200, thr, lat, model=model, cap=cap, levels=levels)  # fmt: skip
                for dn, dm in (("15m", r["dur"] == 900), ("5m", r["dur"] == 300)):
                    print(
                        f"{model:6s} lat {lat:2d}ms cap {cap:5d} +{levels}c {dn:3s} "
                        + summarize(r, days, dm),
                        flush=True,
                    )
    r = run_rule(cache, tracks, f, t0, t1, 200, thr, 10)
    for dn, dm in (("15m", r["dur"] == 900), ("5m", r["dur"] == 300)):
        sh = r["shown"][dm]
        print(f"size shown at the best when the signal fires, {dn}: p25 {np.percentile(sh, 25):.0f} "
              f"p50 {np.percentile(sh, 50):.0f} p75 {np.percentile(sh, 75):.0f} p90 {np.percentile(sh, 90):.0f}")  # fmt: skip


if __name__ == "__main__":
    main()
