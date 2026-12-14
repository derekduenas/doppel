"""doppel-mm: replay the v1 quoter on recorded PM US BTC windows (paper only).

    doppel-mm --data TAPE --from TS --to TS [--latency-ms 250] [quoter params] --out OUT.json

Prints the twin verdict statistics (block bootstrap over windows) and P&L by fill source.
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from dataclasses import asdict, fields
from pathlib import Path

import orjson

from ..twin.cli import code_sha256, parse_ts
from ..twin.engine import SimConfig
from ..twin.verdict import verdict
from .quoter import QuoteParams
from .sim import genome_for, run_mm


def by_source(results: list[dict]) -> dict[str, dict]:
    """Maker contracts and settlement P&L by fill source (trade, inferred, book_cross)."""
    acc: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for w in results:
        if not w.get("eligible") or "fills" not in w:
            continue
        o = w["outcome"]
        for f in w["fills"]:
            pnl = (o - f["px"]) * f["qty"] if f["side"] == "buy" else (f["px"] - o) * f["qty"]
            acc[f["via"]][0] += f["qty"]
            acc[f["via"]][1] += pnl
    return {k: {"contracts": round(q, 2), "pnl_usd": round(p, 2), "c_per_contract": round(100 * p / q, 3) if q else None}
            for k, (q, p) in sorted(acc.items())}


def summary(prm: QuoteParams, results: list[dict], horizons: tuple[str, ...]) -> dict:
    g = genome_for(prm, horizons, 60, 60, 1e9, 2)
    v = verdict(g, results, 12, 2000, 0, 0.0)
    return {"verdict": {k: v[k] for k in ("windows_evaluated", "windows_traded", "excluded", "net_c_per_window",
                                          "net_c_per_contract", "total_net_usd", "max_drawdown_usd")},
            "by_source": by_source(results)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="doppel-mm")
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--from", dest="t_from", type=parse_ts, required=True)
    ap.add_argument("--to", dest="t_to", type=parse_ts, required=True)
    ap.add_argument("--latency-ms", type=float, default=SimConfig().latency_ms)
    ap.add_argument("--horizons", default="5m,15m")
    for f in fields(QuoteParams):
        if isinstance(f.default, bool):
            ap.add_argument("--" + f.name.replace("_", "-"), action="store_true", default=f.default)
        else:
            ap.add_argument("--" + f.name.replace("_", "-"), type=type(f.default), default=f.default)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    prm = QuoteParams(**{f.name: getattr(a, f.name) for f in fields(QuoteParams)})
    cfg = SimConfig(latency_ms=a.latency_ms)
    horizons = tuple(a.horizons.split(","))
    results = run_mm(a.data, prm, a.t_from, a.t_to, cfg, horizons)
    s = summary(prm, results, horizons)
    doc = {"code_sha256_twin": code_sha256(), "params": asdict(prm), "config": asdict(cfg), "range": [a.t_from, a.t_to],
           "diagnostic": a.latency_ms < SimConfig().latency_ms, **s, "windows": results}
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_bytes(orjson.dumps(doc, option=orjson.OPT_NON_STR_KEYS))
    v = s["verdict"]
    print(f"params {asdict(prm)} latency {a.latency_ms} ms")
    print(f"windows evaluated={v['windows_evaluated']} traded={v['windows_traded']} excluded={v['excluded']}")
    print(f"net/window {v['net_c_per_window']['mean']}c CI{v['net_c_per_window']['ci95']} | net/contract "
          f"{v['net_c_per_contract']['value']}c CI{v['net_c_per_contract']['ci95']} | total ${v['total_net_usd']} "
          f"maxDD ${v['max_drawdown_usd']}")
    print("by source", s["by_source"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
