"""Full taker-strategy search on PM US BTC windows (design data only).

Every strategy is: a causal entry condition on a 1-second grid -> an immediate-or-cancel order
at the best price seen at decision time -> hold to settlement. Fills are conservative
("strict"): the order arrives LAT_MS later and fills only against the first book snapshot
received after arrival, at prices no worse than the price seen at decision time, up to CAP
contracts. Fee = THETA * sum(q p (1-p)), rounded up to a cent per order; rebated tier pays 30%.

Features at decision time t (all known at t at the recorder):
  bb, ba, bq, aq   best bid/ask and sizes from the latest snapshot (<= 1.5 s old, market open)
  pm               model P(Up) in cents (received-index model track)
  dmid{5,30,60}    book mid now minus mid T seconds ago
  flow{10,60}      signed taker contracts received over the last T seconds
  imb              (bq - aq) / (bq + aq)
  lead{1,5}        Binance perp move over T seconds in cents of P(Up) (NaN where not recorded)
Scoring: settlement P&L summed per 15-minute block (5m and 15m pooled when both are traded),
t = mean / (sd / sqrt(blocks)) over all blocks of the period.
"""

from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np

from .data import Cache, settle_from_index, strike_from_index, window_bounds
from .sentinel import LeadFeed
from .sweeper import REBATE, THETA
from .tape import NS

LAT_MS = 50
CAP = 100.0
F = dict[str, np.ndarray]


def _feed_at(f: LeadFeed | None, t: np.ndarray) -> np.ndarray:
    if f is None or len(f.tw) == 0:
        return np.full(len(t), np.nan)
    i = np.searchsorted(f.tw, t, side="right") - 1
    return np.where(i >= 0, f.px[np.clip(i, 0, None)], np.nan)


def _fill(
    lp: np.ndarray,
    lq: np.ndarray,
    limit: np.ndarray,
    buy: bool,
    ok: np.ndarray,
    cap: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Contracts, cost (cents) and fee in cents for an IOC limit against book rows lp/lq."""
    m = (lp > 0) & ((lp <= limit[:, None]) if buy else (lp >= limit[:, None]))
    cum = np.minimum(np.cumsum(lq * m, axis=1), cap)
    take = np.diff(cum, axis=1, prepend=0.0) * ok[:, None]
    q = take.sum(1)
    cost = (take * lp).sum(1)
    fs = (take * (lp / 100.0) * (1 - lp / 100.0)).sum(1)
    fee = np.where(q > 0, np.ceil(THETA * fs * 100 - 1e-9), 0.0)
    return q, cost, fee


def build(
    cache: Cache,
    tracks: dict,
    lead: LeadFeed | None,
    t0: int,
    t1: int,
    cap: float = CAP,
) -> tuple[F, dict]:
    """Feature table over all windows (rows = window-seconds) plus window metadata."""
    brti = cache.brti_raw(t0 - 3600, t1 + 3600)
    cols: dict[str, list[np.ndarray]] = {}
    meta: dict[str, list] = {"slug": [], "dur": [], "blk": [], "y": [], "K": [], "row0": [], "n": []}  # fmt: skip
    row = 0
    for slug in cache.slugs(t0, t1):
        w = cache.window(slug)
        y = settle_from_index(brti, w.start, w.end)
        k = strike_from_index(brti, w.start)
        ft = tracks.get(slug)
        b, tr = w.book, w.trades
        if y is None or k is None or ft is None or len(b.tw) < 10:
            continue
        grid = np.arange((w.start + 5) * NS, (w.end - 1) * NS, NS, dtype=np.int64)
        n = len(grid)
        i = np.searchsorted(b.tw, grid, side="right") - 1
        ii = np.clip(i, 0, None)
        bb, ba = b.bid_px[ii, 0].astype(float), b.ask_px[ii, 0].astype(float)
        valid = (
            (i >= 0)
            & (bb > 0)
            & (ba > 0)
            & b.open_[ii]
            & (grid - b.tw[ii] < 1_500_000_000)
        )

        def mid_at(t: np.ndarray, b=b) -> np.ndarray:
            j = np.searchsorted(b.tw, t, side="right") - 1
            jj = np.clip(j, 0, None)
            ok = (j >= 0) & (b.bid_px[jj, 0] > 0) & (b.ask_px[jj, 0] > 0)
            return np.where(ok, (b.bid_px[jj, 0] + b.ask_px[jj, 0]) / 2.0, np.nan)

        mid = np.where(valid, (bb + ba) / 2.0, np.nan)
        o = np.argsort(tr.tw, kind="stable")
        ttw = tr.tw[o]
        cs = np.concatenate(
            [[0.0], np.cumsum(np.where(tr.taker_buy[o], 1.0, -1.0) * tr.qty[o])]
        )
        g = np.clip(np.searchsorted(ft.grid_ns, grid, side="right") - 1, 0, None)
        dp = ft.dpdd_c[g]
        lnow = _feed_at(lead, grid)
        arrive = grid + LAT_MS * 1_000_000
        j1 = np.searchsorted(b.tw, arrive, side="right")
        jj = np.clip(j1, 0, len(b.tw) - 1)
        okf = valid & (j1 < len(b.tw)) & (b.tw[jj] - grid < 1_500_000_000) & b.open_[jj]
        bq_, bcost, bfee = _fill(
            b.ask_px[jj].astype(float), b.ask_qty[jj], ba, True, okf, cap
        )
        sq_, scost, sfee = _fill(
            b.bid_px[jj].astype(float), b.bid_qty[jj], bb, False, okf, cap
        )
        bq0, aq0 = b.bid_qty[ii, 0], b.ask_qty[ii, 0]
        d = {
            "wi": np.full(n, len(meta["slug"])),
            "t": grid,
            "tte": (w.end * NS - grid) / NS,
            "valid": valid,
            "bb": bb,
            "ba": ba,
            "mid": mid,
            "pm": ft.p_up_c[g],
            "imb": np.where(bq0 + aq0 > 0, (bq0 - aq0) / np.maximum(bq0 + aq0, 1e-9), np.nan),
            "bq": bq_, "bcost": bcost, "bfee": bfee,
            "sq": sq_, "scost": scost, "sfee": sfee,
        }  # fmt: skip
        for t_s in (5, 30, 60):
            d[f"dmid{t_s}"] = mid - mid_at(grid - t_s * NS)
        for t_s in (10, 60):
            d[f"flow{t_s}"] = (
                cs[np.searchsorted(ttw, grid, side="right")]
                - cs[np.searchsorted(ttw, grid - t_s * NS, side="right")]
            )
        for t_s in (1, 5):
            d[f"lead{t_s}"] = dp * (lnow - _feed_at(lead, grid - t_s * NS))
        for kk, v in d.items():
            cols.setdefault(kk, []).append(v)
        meta["slug"].append(slug)
        meta["dur"].append(w.end - w.start)
        meta["blk"].append(w.start // 900)
        meta["y"].append(float(y))
        meta["K"].append(float(k))
        meta["row0"].append(row)
        meta["n"].append(n)
        row += n
    f = {kk: np.concatenate(v) for kk, v in cols.items()}
    m = {kk: (np.array(v) if kk != "slug" else v) for kk, v in meta.items()}
    f["dur"] = m["dur"][f["wi"]]
    f["y"] = m["y"][f["wi"]]
    m["all_blocks"] = np.unique(
        [window_bounds(s)[0] // 900 for s in cache.slugs(t0, t1)]
    )
    return f, m


def entries(
    side: np.ndarray, wi: np.ndarray, t: np.ndarray, cool_s: int, max_n: int
) -> np.ndarray:
    """Indices where an order is sent: side != 0, at most max_n per window, cool_s apart."""
    out = []
    last_w, last_t, cnt = -1, 0, 0
    for i in np.nonzero(side)[0]:
        wv = wi[i]
        if wv != last_w:
            last_w, cnt, last_t = wv, 0, -(10**18)
        if cnt >= max_n or t[i] - last_t < cool_s * NS:
            continue
        out.append(i)
        cnt += 1
        last_t = t[i]
    return np.array(out, dtype=np.int64)


def score(f: F, m: dict, side: np.ndarray, cool_s: int = 10, max_n: int = 3) -> dict:
    side = np.where(f["valid"], side, 0)
    e = entries(side, f["wi"], f["t"], cool_s, max_n)
    if len(e) == 0:
        return {"orders": 0, "fills": 0, "contracts": 0.0, "t_reb": 0.0, "t_base": 0.0}
    s = side[e]
    q = np.where(s > 0, f["bq"][e], f["sq"][e])
    gross = np.where(
        s > 0, f["y"][e] * q - f["bcost"][e], f["scost"][e] - f["y"][e] * q
    )
    fee = np.where(s > 0, f["bfee"][e], f["sfee"][e])
    blocks = m["all_blocks"]
    bi = np.searchsorted(blocks, m["blk"][f["wi"][e]])
    out: dict = {
        "orders": len(e),
        "fills": int((q > 0).sum()),
        "contracts": float(q.sum()),
        "gross_cpc": float(gross.sum() / max(q.sum(), 1)),
    }
    for name, wgt in (("reb", 1 - REBATE), ("base", 1.0)):
        per = np.bincount(
            bi, weights=(gross - wgt * fee) / 100.0, minlength=len(blocks)
        )
        sd = per.std(ddof=1)
        out[f"usd_{name}"] = float(per.sum())
        out[f"per_{name}"] = per
        out[f"t_{name}"] = (
            float(per.mean() / (sd / math.sqrt(len(per)))) if sd > 0 else 0.0
        )
        if name == "base":
            day = (blocks * 900 - blocks[0] * 900) // 86400
            out["days_base"] = [
                round(float(per[day == dd].sum())) for dd in np.unique(day)
            ]
    return out


def _tte(f: F, lo: float, hi: float) -> np.ndarray:
    return (f["tte"] >= lo) & (f["tte"] < hi)


TTE = {"all": (20, 1e9), ">120": (120, 1e9), "30-120": (30, 120), "<30": (1, 30)}


def catalog() -> list[tuple[str, dict, Callable[[F], np.ndarray], dict]]:
    """(family, params, side function, entry policy). Side: +1 buy YES, -1 sell YES, 0 none."""
    out: list = []
    tight = lambda f: f["ba"] - f["bb"] <= 2

    def add(fam, params, fn, cool_s=10, max_n=3):
        out.append((fam, params, fn, {"cool_s": cool_s, "max_n": max_n}))

    for th in (2, 4, 6, 10, 15):
        for tn, (lo, hi) in TTE.items():
            add("model_edge", {"thr": th, "tte": tn},
                lambda f, th=th, lo=lo, hi=hi: _tte(f, lo, hi) * tight(f) * (
                    1 * (f["pm"] - f["ba"] >= th) - 1 * (f["bb"] - f["pm"] >= th)))  # fmt: skip
    for key, grid_x in (
        ("dmid5", (2, 4, 8)), ("dmid30", (2, 4, 8)), ("dmid60", (2, 4, 8)),
        ("flow10", (500, 2000, 5000)), ("flow60", (500, 2000, 5000)),
        ("lead1", (2, 4, 8)), ("lead5", (2, 4, 8)),
    ):  # fmt: skip
        for x in grid_x:
            for sgn, dn in ((1, "follow"), (-1, "fade")):
                for tn, (lo, hi) in TTE.items():
                    add(key, {"x": x, "dir": dn, "tte": tn},
                        lambda f, key=key, x=x, sgn=sgn, lo=lo, hi=hi: _tte(f, lo, hi) * tight(f)
                        * sgn * (1 * (f[key] >= x) - 1 * (f[key] <= -x)))  # fmt: skip
    for x in (0.5, 0.8):
        for sgn, dn in ((1, "follow"), (-1, "fade")):
            for tn, (lo, hi) in TTE.items():
                add("imbalance", {"x": x, "dir": dn, "tte": tn},
                    lambda f, x=x, sgn=sgn, lo=lo, hi=hi: _tte(f, lo, hi) * tight(f)
                    * sgn * (1 * (f["imb"] >= x) - 1 * (f["imb"] <= -x)))  # fmt: skip
    for lo_p, hi_p in ((5, 20), (20, 35), (35, 65), (65, 80), (80, 95)):
        for lo, hi in ((1, 30), (30, 120), (120, 300), (300, 1e9)):
            for sgn, dn in ((1, "buy"), (-1, "sell")):
                add("price_band", {"band": f"{lo_p}-{hi_p}", "tte": f"{lo:.0f}-{hi:.0f}", "side": dn},
                    lambda f, lo_p=lo_p, hi_p=hi_p, lo=lo, hi=hi, sgn=sgn: sgn * (
                        _tte(f, lo, hi) & (f["mid"] >= lo_p) & (f["mid"] < hi_p)
                        & (f["ba"] - f["bb"] <= 3)), cool_s=30, max_n=1)  # fmt: skip
    for tmax in (30, 15, 8, 4):
        for pm_min in (97.0, 99.0, 99.5):
            for px_max in (99, 98, 97):
                add("late_lock", {"tte<": tmax, "model>=": pm_min, "px<=": px_max},
                    lambda f, tmax=tmax, pm_min=pm_min, px_max=px_max: (f["tte"] < tmax) * (
                        1 * ((f["pm"] >= pm_min) & (f["ba"] <= px_max))
                        - 1 * ((f["pm"] <= 100 - pm_min) & (f["bb"] >= 100 - px_max))),
                    cool_s=2, max_n=5)  # fmt: skip
    return out


def coherence(f: F, m: dict, theta: float, cool_s: int = 5, max_n: int = 10) -> dict:
    """5m vs 15m windows that end together settle on the same closing average.

    If K5 >= K15 then Up(5m) implies Up(15m), so bid(5m) should not exceed ask(15m); if it does
    by theta, sell 5m at its bid and buy 15m at its ask (and the mirror case when K5 < K15).
    Both legs are sent as independent IOC orders; each leg's own fill and P&L is counted."""
    by_end = {}
    for wi, slug in enumerate(m["slug"]):
        s, e = window_bounds(slug)
        by_end[(e, e - s)] = wi
    pnl_blocks: dict[str, list] = {
        "blk": [],
        "reb": [],
        "base": [],
        "q": [],
        "locked": [],
    }
    n_orders = 0
    for (e, dur), w15 in by_end.items():
        if dur != 900 or (e, 300) not in by_end:
            continue
        w5 = by_end[(e, 300)]
        r5 = slice(m["row0"][w5], m["row0"][w5] + m["n"][w5])
        t5 = f["t"][r5]
        off = ((t5 - f["t"][m["row0"][w15]]) // NS).astype(int)
        ok = (off >= 0) & (off < m["n"][w15])
        idx5 = np.arange(r5.start, r5.stop)[ok]
        idx15 = m["row0"][w15] + off[ok]
        both = f["valid"][idx5] & f["valid"][idx15] & (f["tte"][idx5] >= 2)
        both &= (
            t5[ok] - t5[0] >= 5 * NS
        )  # strikes known a few seconds into the 5m window
        if m["K"][w5] >= m["K"][w15]:
            hi, lo = idx5, idx15  # sell `hi` (subset event), buy `lo` (superset event)
            yh, yl = m["y"][w5], m["y"][w15]
        else:
            hi, lo = idx15, idx5
            yh, yl = m["y"][w15], m["y"][w5]
        sig = both & (f["bb"][hi] - f["ba"][lo] >= theta)
        last, cnt = -(10**18), 0
        for k in np.nonzero(sig)[0]:
            if cnt >= max_n or f["t"][hi[k]] - last < cool_s * NS:
                continue
            last, cnt = f["t"][hi[k]], cnt + 1
            n_orders += 1
            qs, ql = f["sq"][hi[k]], f["bq"][lo[k]]
            gross = (f["scost"][hi[k]] - yh * qs) + (yl * ql - f["bcost"][lo[k]])
            fee = f["sfee"][hi[k]] + f["bfee"][lo[k]]
            pnl_blocks["blk"].append(m["blk"][w15])
            pnl_blocks["reb"].append((gross - (1 - REBATE) * fee) / 100)
            pnl_blocks["base"].append((gross - fee) / 100)
            pnl_blocks["q"].append(qs + ql)
            pnl_blocks["locked"].append(min(qs, ql))
    out: dict = {"orders": n_orders, "contracts": float(np.sum(pnl_blocks["q"])),
                 "paired": float(np.sum(pnl_blocks["locked"]))}  # fmt: skip
    blocks = m["all_blocks"]
    for name in ("reb", "base"):
        per = np.bincount(
            np.searchsorted(blocks, np.array(pnl_blocks["blk"], dtype=np.int64)),
            weights=np.array(pnl_blocks[name]), minlength=len(blocks),
        ) if n_orders else np.zeros(len(blocks))  # fmt: skip
        sd = per.std(ddof=1)
        out[f"usd_{name}"] = float(per.sum())
        out[f"t_{name}"] = (
            float(per.mean() / (sd / math.sqrt(len(per)))) if sd > 0 else 0.0
        )
    return out
