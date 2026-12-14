"""Run the market maker over a set of windows and score it.

Holdout guard: windows starting at or after HOLDOUT_START are refused unless --holdout is
given together with the path of a committed v1 preregistration file.
"""

from __future__ import annotations

import argparse
import json
import math
import pickle
from dataclasses import asdict, fields
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from .data import Cache, settle_from_index
from .fair import FairParams, IndexKnowledge, SpotClock, fair_path
from .ladder import Ladder, LadderParams
from .quoter import FairTrack, QuoteParams, Quoter
from .sentinel import LeadFeed, Sentinel, SentinelParams
from .sim import NS, SimParams, run_window

DEV_START = int(datetime(2026, 11, 25, 22, tzinfo=UTC).timestamp())
HOLDOUT_START = int(datetime(2026, 11, 26, 10, tzinfo=UTC).timestamp())
HOLDOUT_END = int(datetime(2026, 11, 26, 20, tzinfo=UTC).timestamp())
GRID_MS = 100


def code_sha256() -> str:
    """Hash of every mmx source file (sorted by name); the prereg pins this value."""
    import hashlib

    h = hashlib.sha256()
    for f in sorted(Path(__file__).parent.glob("*.py")):
        h.update(f.name.encode())
        h.update(f.read_bytes())
    return h.hexdigest()


def fair_tracks(
    cache: Cache, t0: int, t1: int, fp: FairParams, out: Path
) -> dict[str, FairTrack]:
    """Model path for each window on a 100 ms grid, cached on disk."""
    if out.exists():
        with out.open("rb") as fh:
            return pickle.load(fh)
    sp = cache.spot("spot_coinbase", t0 - 3600, t1 + 600)
    spot = SpotClock(sp["tw"], sp["te"], sp["px"], fp.max_spot_delay_s)
    bl = (
        cache.brti_received(t0 - 7200, t1 + 600)
        if fp.index_feed == "received"
        else cache.brti_live(t0 - 7200, t1 + 600)
    )
    idx = IndexKnowledge(bl["tw"], bl["sec"], bl["v"])
    tracks: dict[str, FairTrack] = {}
    for slug in cache.slugs(t0, t1):
        w = cache.window(slug)
        grid = np.arange(w.start * NS, w.end * NS, GRID_MS * 1_000_000)
        path = fair_path(w.start, w.end, grid, spot, idx, fp)
        z = path.mean_d / path.sd_d
        dens = np.exp(-0.5 * z * z) / math.sqrt(2 * math.pi)
        dpdd = (
            100.0 * dens / path.sd_d
        )  # cents per $ of D; nowcast enters D with weight ~1
        jump = np.abs(spot.at(grid) - spot.at(grid - NS))
        tracks[slug] = FairTrack(
            grid, path.p_up * 100, dpdd, path.vol, np.nan_to_num(jump)
        )
    with out.open("wb") as fh:
        pickle.dump(tracks, fh)
    return tracks


def run(
    cache: Cache,
    slugs: list[str],
    tracks: dict[str, FairTrack],
    qp: QuoteParams | LadderParams | SentinelParams,
    sp: SimParams,
    brti: dict[int, float],
    lead: LeadFeed | None = None,
) -> list[dict]:
    rows = []
    for slug in slugs:
        w = cache.window(slug)
        y = settle_from_index(brti, w.start, w.end)
        if y is None or slug not in tracks or len(w.book.tw) == 0:
            rows.append({"slug": slug, "excluded": "no_settle_or_book"})
            continue
        extra = None
        if isinstance(qp, SentinelParams):
            if lead is None:
                raise ValueError("Sentinel needs a lead feed")
            strat = Sentinel(qp, tracks[slug], lead, w.start, w.end)
            extra = lead.ticks(w.start * NS, w.end * NS)
        elif isinstance(qp, LadderParams):
            strat = Ladder(qp, tracks[slug], w.start, w.end)
        else:
            strat = Quoter(qp, tracks[slug], w.start, w.end)
        r = run_window(
            w, strat, sp, y, w.start * NS, w.end * NS, GRID_MS, extra_ticks=extra
        )
        bt = w.book.tw
        fills = []
        for f in r.fills:
            # markouts vs book mid after the fill (diagnostic; uses future data by design)
            mk = {}
            for h in (1, 5, 30):
                i = int(np.searchsorted(bt, f.t + h * NS, side="right")) - 1
                bb, ba = int(w.book.bid_px[i, 0]), int(w.book.ask_px[i, 0])
                mid = (
                    (bb + ba) / 2
                    if bb > 0 and ba > 0
                    else (float(y) if f.t + h * NS >= w.end * NS else math.nan)
                )
                mk[f"mk{h}"] = f.side * (mid - f.px)
            fills.append(
                {
                    "t": f.t,
                    "side": f.side,
                    "px": f.px,
                    "qty": f.qty,
                    "src": f.source,
                    "edge": f.side * (y - f.px),
                    "tte": w.end - f.t / NS,
                    **mk,
                }
            )
        rows.append(
            {
                "slug": slug,
                "dur": w.end - w.start,
                "pnl_c": r.pnl_c,
                "volume": r.volume,
                "inv_end": r.inv,
                "settle": y,
                "orders": r.n_orders,
                "rejects": r.n_rejects,
                "cancels": r.n_cancels,
                "fills": fills,
            }
        )
    return rows


def summarize(rows: list[dict], n_boot: int = 2000, seed: int = 0) -> dict:
    ok = [r for r in rows if "excluded" not in r]
    pnl = np.array([r["pnl_c"] for r in ok]) / 100.0
    vol = np.array([r["volume"] for r in ok])
    rng = np.random.default_rng(seed)
    n = len(ok)
    bs_tot, bs_pc = [], []
    for _ in range(n_boot):
        i = rng.integers(0, n, n)
        bs_tot.append(pnl[i].sum())
        bs_pc.append(100 * pnl[i].sum() / max(vol[i].sum(), 1e-9))
    allf = [f for r in ok for f in r["fills"]]
    by_src = {}
    for s in ("print_at", "print_through", "cross"):
        fs = [f for f in allf if f["src"] == s]
        q = sum(f["qty"] for f in fs)
        by_src[s] = {
            "qty": q,
            "edge_c": (sum(f["edge"] * f["qty"] for f in fs) / q) if q else None,
        }
    q_all = sum(f["qty"] for f in allf)

    def wavg(key: str) -> float | None:
        fs = [f for f in allf if np.isfinite(f[key])]
        q = sum(f["qty"] for f in fs)
        return sum(f[key] * f["qty"] for f in fs) / q if q else None

    return {
        "windows": n,
        "excluded": len(rows) - n,
        "traded_windows": int((vol > 0).sum()),
        "pnl_usd": float(pnl.sum()),
        "volume": float(vol.sum()),
        "c_per_contract": float(100 * pnl.sum() / max(vol.sum(), 1e-9)),
        "pnl_ci90_usd": [
            float(np.percentile(bs_tot, 5)),
            float(np.percentile(bs_tot, 95)),
        ],
        "cpc_ci90": [float(np.percentile(bs_pc, 5)), float(np.percentile(bs_pc, 95))],
        "by_source": by_src,
        "markout_c": {k: wavg(k) for k in ("mk1", "mk5", "mk30")},
        "edge_c": (sum(f["edge"] * f["qty"] for f in allf) / q_all) if q_all else None,
        "max_abs_inv_end": float(max((abs(r["inv_end"]) for r in ok), default=0.0)),
    }


def _add_dataclass_args(ap: argparse.ArgumentParser, cls, prefix: str) -> None:
    for f in fields(cls):
        default = f.default
        if isinstance(default, bool):
            ap.add_argument(
                f"--{prefix}{f.name}",
                type=lambda s: s.lower() in ("1", "true", "yes"),
                default=default,
            )
        else:
            ap.add_argument(f"--{prefix}{f.name}", type=type(default), default=default)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="mmx market-maker replay (paper only)")
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument(
        "--from", dest="t0", required=True, help="ISO UTC, e.g. 2026-11-25T22:00"
    )
    ap.add_argument("--to", dest="t1", required=True)
    ap.add_argument(
        "--holdout",
        type=Path,
        default=None,
        help="committed v1 prereg (required for holdout)",
    )
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--tracks", type=Path, required=True)
    _add_dataclass_args(ap, QuoteParams, "q.")
    _add_dataclass_args(ap, SimParams, "s.")
    a = ap.parse_args(argv)
    t0 = int(datetime.fromisoformat(a.t0).replace(tzinfo=UTC).timestamp())
    t1 = int(datetime.fromisoformat(a.t1).replace(tzinfo=UTC).timestamp())
    if t1 > HOLDOUT_START and (a.holdout is None or not a.holdout.exists()):
        raise SystemExit(
            "refusing: range touches HOLDOUT without --holdout <committed prereg>"
        )
    qp = QuoteParams(**{f.name: getattr(a, f"q.{f.name}") for f in fields(QuoteParams)})
    sp = SimParams(**{f.name: getattr(a, f"s.{f.name}") for f in fields(SimParams)})
    cache = Cache(a.cache)
    tracks = fair_tracks(cache, t0, t1, FairParams(), a.tracks)
    brti = cache.brti_raw(t0 - 3600, t1 + 3600)
    rows = run(cache, cache.slugs(t0, t1), tracks, qp, sp, brti)
    s = summarize(rows)
    out = {
        "quote_params": asdict(qp),
        "sim_params": asdict(sp),
        "range": [a.t0, a.t1],
        "summary": s,
    }
    print(json.dumps(out, indent=1))
    if a.out:
        a.out.write_text(json.dumps({**out, "rows": rows}))


if __name__ == "__main__":
    main()
