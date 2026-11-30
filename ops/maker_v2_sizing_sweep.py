#!/usr/bin/env python3
"""Read-only Evaluator v2 sizing & spread sweep for Maker v2 on PM US BTC 5m tape.

Evaluates contract sizes, half-spreads, and inventory skew under receipt-time
settlement (doppel.evaluator_v2) without modifying any frozen v1 files.

Usage:
  python ops/maker_v2_sizing_sweep.py --data /var/lib/doppel/tape --days 5
"""
from __future__ import annotations

import argparse
import json
import math
import time
from dataclasses import replace
from pathlib import Path

from doppel import evaluator_v2 as ev2
from doppel.strategy.genome import from_dict
from doppel.twin.engine import SimConfig
from doppel.twin.features import RefStore
from doppel.twin.tape import iter_windows, tape_span


def _summarize(replay: ev2.Replay) -> dict:
    settled = [w for w in replay.windows if w.get("eligible") and w.get("net_usd") is not None]
    nets = [float(w["net_usd"]) for w in settled]
    n = len(nets)
    total_usd = sum(nets)
    fills = sum(int(w.get("n_fills") or 0) for w in settled)
    contracts = sum(float(w.get("contracts") or 0.0) for w in settled)
    wins = sum(1 for x in nets if x > 0)
    mean = total_usd / n if n else 0.0
    var = sum((x - mean) ** 2 for x in nets) / (n - 1) if n > 1 else 0.0
    std = math.sqrt(var)
    t_stat = (mean / (std / math.sqrt(n))) if (n > 1 and std > 0) else 0.0
    # Cumulative drawdown in settled window order
    peak = 0.0
    cum = 0.0
    max_dd = 0.0
    for x in nets:
        cum += x
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
    net_c_per_ct = (total_usd * 100.0 / contracts) if contracts > 0 else 0.0
    return {
        "settled": n,
        "wins": wins,
        "fills": fills,
        "contracts": round(contracts, 1),
        "net_usd": round(total_usd, 2),
        "net_c_per_ct": round(net_c_per_ct, 3),
        "t_stat": round(t_stat, 2),
        "max_dd_usd": round(max_dd, 2),
        "stood_down": sum(1 for w in settled if w.get("stood_down")),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Maker v2 Evaluator v2 sizing sweep")
    ap.add_argument("--data", type=Path, required=True, help="Tape root directory")
    ap.add_argument(
        "--base-genome",
        type=Path,
        default=Path("genomes/h1/h1-maker-h3-guard30.json"),
        help="Base Maker genome JSON",
    )
    ap.add_argument("--days", type=float, default=5.0, help="Lookback days from tape end")
    ap.add_argument("--max-notional", type=float, default=25.0, help="Canary max notional/window USD")
    ap.add_argument("--max-inventory", type=int, default=40, help="Canary max inventory contracts")
    ap.add_argument("--max-loss-day", type=float, default=60.0, help="Canary hard daily loss stop USD")
    ap.add_argument("--out", type=Path, help="Optional JSON output path")
    args = ap.parse_args(argv)

    base = from_dict(json.loads(args.base_genome.read_text()))
    base_maker = base.maker
    if base_maker is None:
        raise SystemExit(f"base genome {args.base_genome} has no maker rule")
    span = tape_span(args.data)
    if span is None:
        raise SystemExit(f"no PM US BTC 5m tape found under {args.data}")
    t_min, t_max = span
    t_from = max(int(t_min), int(t_max - args.days * 86400))
    t_to = int(t_max)

    t0 = time.time()
    print(f"Tape span: {t_min}..{t_max} | scanning {t_from}..{t_to} ({(t_to - t_from) / 3600:.1f}h)...", flush=True)
    store = RefStore(args.data)
    store.load_boundaries("btc", t_from - 1, t_to)
    print(f"Loaded boundaries in {time.time() - t0:.1f}s", flush=True)
    cfg = SimConfig(latency_ms=250.0, opening="received_raw")

    # Pre-load windows once so the full parameter grid runs in seconds.
    t1 = time.time()
    items = []
    for wt in iter_windows(args.data, ["btc"], ["5m"], t_from, t_to, cfg.depth_levels, False):
        ref = store.window_ref(wt.asset, wt.start, wt.end, base.fair.vol_window_s)
        hist = ev2.boundaries(store, wt.asset, wt.start, wt.end)
        items.append((wt, ref, hist))

    print(
        f"Loaded {len(items)} BTC 5m windows in {time.time() - t1:.1f}s | "
        f"risk: notional=${args.max_notional:g}, inv={args.max_inventory}, loss/day=${args.max_loss_day:g}",
        flush=True,
    )

    rows: list[dict] = []
    sizes = [5, 10, 15, 25, 40]
    spreads = [2.5, 3.0, 3.5]
    skews = [0.05, 0.10]

    for spread in spreads:
        for skew in skews:
            for size in sizes:
                g = replace(
                    base,
                    name=f"maker-v2-h{spread:g}-sz{size}-sk{skew:g}",
                    maker=replace(
                        base_maker,
                        half_spread_c=spread,
                        size=size,
                        skew_c_per_contract=skew,
                    ),
                    risk=replace(
                        base.risk,
                        max_notional_per_window=args.max_notional,
                        max_inventory=args.max_inventory,
                        max_loss_per_day=args.max_loss_day,
                    ),
                )
                replay = ev2.run_windows(g, items, cfg)
                stats = _summarize(replay)
                rows.append({"spread_c": spread, "skew_c": skew, "size": size, **stats})

    rows.sort(key=lambda r: (r["t_stat"], r["net_usd"]), reverse=True)
    header = f"{'spread':>6} {'skew':>5} {'size':>4} | {'win':>4} {'fills':>5} {'cts':>7} | {'net_usd':>8} {'c/ct':>6} {'t_stat':>6} {'max_dd':>7} {'halt':>4}"
    print(header)
    print("-" * len(header))
    for r in rows[:18]:
        print(
            f"{r['spread_c']:>6.1f} {r['skew_c']:>5.2f} {r['size']:>4d} | "
            f"{r['settled']:>4d} {r['fills']:>5d} {r['contracts']:>7.1f} | "
            f"{r['net_usd']:>+8.2f} {r['net_c_per_ct']:>+6.2f} {r['t_stat']:>+6.2f} "
            f"{r['max_dd_usd']:>7.2f} {r['stood_down']:>4d}"
        )

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps({"generated_s": int(time.time()), "rows": rows}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
