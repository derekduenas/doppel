#!/usr/bin/env python3
"""Zero-dependency network-edge RTT benchmark for DOPPEL v4 execution placement.

Run identically on Apex, AWS us-east-1, and GCP us-east4 to choose the lowest-RTT
region for the Rust Execution Plane before Canary live trading:

    python3 ops/bench_rtt.py --label aws-us-east-1 --samples 30 --json rtt-aws-us-east-1.json
"""

from __future__ import annotations

import argparse
import http.client
import json
import math
import platform
import socket
import ssl
import time
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TARGETS: tuple[tuple[str, str, int, str], ...] = (
    ("pmus_api", "api.polymarket.us", 443, "/"),
    ("kalshi_elections", "api.elections.kalshi.com", 443, "/trade-api/v2/exchange/status"),
    ("kalshi_brti", "external-api.kalshi.com", 443, "/"),
    ("coinbase_exchange", "api.exchange.coinbase.com", 443, "/time"),
    ("coinbase_ws", "advanced-trade-ws.coinbase.com", 443, "/"),
    ("pm_intl_clob", "clob.polymarket.com", 443, "/time"),
)


@dataclass(frozen=True)
class TargetStats:
    name: str
    host: str
    resolved_ip: str | None
    tcp_ms: list[float]
    tls_ms: list[float]
    http_keepalive_ms: list[float]
    errors: int


def _pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    xs = sorted(values)
    idx = min(len(xs) - 1, max(0, math.ceil(p * len(xs)) - 1))
    return round(xs[idx], 3)


def _summary(values: list[float]) -> dict[str, float | int | None]:
    return {
        "n": len(values),
        "min_ms": round(min(values), 3) if values else None,
        "p50_ms": _pct(values, 0.50),
        "p95_ms": _pct(values, 0.95),
        "p99_ms": _pct(values, 0.99),
        "max_ms": round(max(values), 3) if values else None,
    }


def _bench_target(name: str, host: str, port: int, path: str, samples: int, timeout_s: float) -> TargetStats:
    ctx = ssl.create_default_context()
    tcp_ms: list[float] = []
    tls_ms: list[float] = []
    http_ms: list[float] = []
    errors = 0
    resolved_ip: str | None = None

    try:
        infos = socket.getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_STREAM)
        if infos:
            resolved_ip = str(infos[0][4][0])
    except OSError:
        resolved_ip = None

    for _ in range(samples):
        try:
            t0 = time.perf_counter_ns()
            raw = socket.create_connection((resolved_ip or host, port), timeout=timeout_s)
            t1 = time.perf_counter_ns()
            try:
                tls = ctx.wrap_socket(raw, server_hostname=host)
                t2 = time.perf_counter_ns()
                tls.close()
            finally:
                raw.close()
            tcp_ms.append((t1 - t0) / 1e6)
            tls_ms.append((t2 - t1) / 1e6)
        except OSError:
            errors += 1

    # Measure post-handshake HTTP/1.1 keep-alive RTT on a warm connection.
    conn: http.client.HTTPSConnection | None = None
    try:
        conn = http.client.HTTPSConnection(host, port=port, timeout=timeout_s, context=ctx)
        conn.connect()
        # Warm-up request (excluded from samples).
        conn.request("HEAD", path, headers={"Host": host, "Connection": "keep-alive", "User-Agent": "doppel-rtt/1"})
        resp = conn.getresponse()
        resp.read()
        for _ in range(samples):
            t0 = time.perf_counter_ns()
            conn.request("HEAD", path, headers={"Host": host, "Connection": "keep-alive", "User-Agent": "doppel-rtt/1"})
            resp = conn.getresponse()
            resp.read()
            t1 = time.perf_counter_ns()
            http_ms.append((t1 - t0) / 1e6)
    except (OSError, http.client.HTTPException):
        errors += 1
    finally:
        if conn is not None:
            conn.close()

    return TargetStats(name, host, resolved_ip, tcp_ms, tls_ms, http_ms, errors)


def _fmt(v: float | None) -> str:
    return "-" if v is None else f"{v:.2f}"


def main() -> int:
    parser = argparse.ArgumentParser(description="DOPPEL v4 network-edge RTT benchmark")
    parser.add_argument("--label", default=socket.gethostname(), help="Host/region label (e.g. aws-us-east-1)")
    parser.add_argument("--samples", type=int, default=20, help="Samples per metric per target")
    parser.add_argument("--timeout", type=float, default=5.0, help="Socket timeout in seconds")
    parser.add_argument("--json", type=Path, default=None, help="Optional JSON receipt output path")
    args = parser.parse_args()

    started_ns = time.time_ns()
    results = []
    for name, host, port, path in DEFAULT_TARGETS:
        st = _bench_target(name, host, port, path, args.samples, args.timeout)
        results.append({
            "name": st.name,
            "host": st.host,
            "resolved_ip": st.resolved_ip,
            "tcp": _summary(st.tcp_ms),
            "tls": _summary(st.tls_ms),
            "http_keepalive": _summary(st.http_keepalive_ms),
            "errors": st.errors,
        })

    print(f"\nDOPPEL v4 RTT Benchmark — {args.label} (samples={args.samples})\n")
    print(f"{'Target':<20} {'IP':<16} {'TCP p50':>8} {'TCP p95':>8} {'TLS p50':>8} {'HTTP p50':>9} {'HTTP p95':>9} {'Err':>4}")
    print("-" * 88)
    for r in results:
        print(
            f"{r['name']:<20} {(r['resolved_ip'] or '-'):<16} "
            f"{_fmt(r['tcp']['p50_ms']):>8} {_fmt(r['tcp']['p95_ms']):>8} "
            f"{_fmt(r['tls']['p50_ms']):>8} {_fmt(r['http_keepalive']['p50_ms']):>9} "
            f"{_fmt(r['http_keepalive']['p95_ms']):>9} {r['errors']:>4}"
        )

    receipt = {
        "schema": "doppel.rtt-benchmark/v1",
        "label": args.label,
        "ts_ns": started_ns,
        "platform": platform.platform(),
        "samples": args.samples,
        "targets": results,
    }
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
        print(f"\nWrote receipt to {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
