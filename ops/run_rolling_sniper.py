#!/usr/bin/env python3
"""24/7 Rolling Multi-Window Supervisor for `doppel-core-exec` (`5m` & `15m` Spot-Impulse Sniper).

Automates hands-free rollover across consecutive PM US crypto up/down windows while keeping every
hard riskd invariant intact:
  1. Checks global `KILL` file and cumulative UTC-day realized P&L before every window; writes `KILL`
     and exits `10` if daily losses reach `--daily-loss-stop-usd`.
  2. Polls PM US's public settlement reference endpoint (`/v1/asset-prices/history`, `ASSET_PRICE_BUCKET_1S`)
     after window open `S` until `timestamp == S - 1` (`priceToBeat`) is causally published; if unavailable
     within `--strike-timeout-s`, skips the window fail-closed (`0` orders sent).
  3. Launches `doppel-core-exec --live-ws --enable-taker` with exact preset parameters and `--max-run-ms`
     ending `--stop-before-end-s` (default `3s`) prior to window settlement, so scheduled rollover cancels
     cleanly without latching `KILL`.
  4. Parses each window's JSONL journal (`shadow` or `live`), logs `sign_us` / `http_ms` latency percentiles
     and realized P&L (fetching `A(E-1)` only if any residual shares settled at expiry), and updates the
     UTC-day ledger atomically.
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import signal
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

ASSET_PRICES_URL = "https://gateway.polymarket.us/v1/asset-prices/history"
COINBASE_CANDLES_URL = "https://api.exchange.coinbase.com/products/{product_id}/candles?granularity=60"
PMUS_PREFIX = {
    "btc": "cpc-btc",
    "eth": "cpceth-eth",
    "sol": "cpcsol-sol",
    "xrp": "cpcxrp-xrp",
}


@dataclass(frozen=True)
class StreamPreset:
    name: str
    asset: str
    horizon: str
    horizon_s: int
    spot_product: str
    spot_thresh_bps: float
    sigma_bps: float
    spot_lb_ms: int
    taker_cooldown_ms: int
    spot_max_tte_s: float
    adverse_buffer_c: float
    exit_after_ms: int
    default_qty: float
    spot_min_thresh_bps: float = 2.4
    spot_sigma_mult: float = 1.15
    spot_cooldown_ms: int = 20
    min_unpriced_imp_c: float = 2.5
    min_entry_c: float = 52.0
    max_entry_c: float = 94.0
    max_spread_c: float = 4.0
    trend_align: bool = True
    endgame_hold: bool = True
    spot_impulse_delay_ms: int = 0
    shock_lock_cooldown_ms: int = 10_000
    enable_binance_lead: bool = True
    enable_theta_sweep: bool = True
    theta_max_tte_s: float = 90.0
    theta_min_dist_bps: float = 3.0
    theta_min_entry_c: float = 65.0
    theta_max_entry_c: float = 88.0
    theta_min_edge_c: float = 4.0
    reconcile_interval_ms: int = 8_000
    reconcile_timeout_ms: int = 36_000
    rollover_stagger_s: float = 0.0
    enable_taker: bool = False
    theta_sigma_scale: float = 0.65


PRESETS: dict[str, StreamPreset] = {
    # Tournament Winner `T03_cal_s065_65_88_90s` (102h Train/OOS under 125ms_adv + 50ms maker-cancel):
    # Pure Endgame Theta Leader Sweeper ONLY (`enable_taker=False`, `exit_after_ms=0`), calibrated `0.65x`
    # diffusive vol scale (`theta_sigma_scale=0.65`), strictly `[65c, 88c]`, `tte <= 90s` (`5m`) / `<= 180s` (`15m`),
    # `edge >= 4.0c` post-Dec-31 (`5.2 trades/d`, `86.7%` Train / `85.7%` OOS win, `+$9.16/d` reb / `+$8.57/d` post-Dec-31,
    # `P(<=0) = 4.46%` on 10,000x block bootstrap):
    "btc-5m": StreamPreset(
        "btc-5m", "btc", "5m", 300, "BTC-USD", 2.8, 2.5, 500, 300_000, 290.0, 3.0, 0, 25.0,
        2.4, 1.15, 20, 2.5, 52.0, 88.0, 4.0, True, True, 0, 10_000, True, True, 90.0, 3.0, 65.0, 88.0, 4.0,
        8_000, 36_000, 0.0, False, 0.65,
    ),
    "eth-5m": StreamPreset(
        "eth-5m", "eth", "5m", 300, "ETH-USD", 3.5, 3.5, 500, 300_000, 290.0, 3.0, 0, 25.0,
        3.0, 1.15, 20, 2.5, 52.0, 88.0, 4.0, True, True, 0, 10_000, True, True, 90.0, 3.5, 65.0, 88.0, 4.0,
        8_000, 36_000, 1.4, False, 0.65,
    ),
    "sol-5m": StreamPreset(
        "sol-5m", "sol", "5m", 300, "SOL-USD", 5.0, 5.5, 800, 300_000, 290.0, 3.0, 0, 25.0,
        4.2, 1.15, 20, 3.0, 52.0, 88.0, 3.5, True, True, 0, 10_000, True, True, 90.0, 4.5, 65.0, 88.0, 4.5,
        8_000, 36_000, 2.1, False, 0.65,
    ),
    "xrp-5m": StreamPreset(
        "xrp-5m", "xrp", "5m", 300, "XRP-USD", 5.0, 5.5, 800, 300_000, 290.0, 3.0, 0, 25.0,
        4.2, 1.15, 20, 3.0, 52.0, 88.0, 3.5, True, True, 0, 10_000, True, True, 90.0, 4.5, 65.0, 88.0, 4.5,
        8_000, 36_000, 2.8, False, 0.65,
    ),
    "btc-15m": StreamPreset(
        "btc-15m", "btc", "15m", 900, "BTC-USD", 2.8, 2.5, 800, 300_000, 880.0, 3.0, 0, 50.0,
        2.4, 1.15, 20, 3.0, 52.0, 88.0, 3.5, True, True, 3, 10_000, True, True, 180.0, 3.0, 65.0, 88.0, 4.0,
        8_000, 36_000, 0.7, False, 0.65,
    ),
    # Note: eth-15m, sol-15m, xrp-15m were vetoed for live capital by OOS t-stat; kept for shadow research only.
    "eth-15m": StreamPreset(
        "eth-15m", "eth", "15m", 900, "ETH-USD", 3.5, 3.5, 800, 300_000, 880.0, 3.0, 0, 40.0,
        3.0, 1.15, 20, 3.0, 52.0, 88.0, 3.5, True, True, 3, 10_000, True, True, 180.0, 3.5, 65.0, 88.0, 4.0,
        8_000, 36_000, 1.8, False, 0.65,
    ),
    "sol-15m": StreamPreset(
        "sol-15m", "sol", "15m", 900, "SOL-USD", 5.0, 5.5, 800, 300_000, 880.0, 3.0, 0, 40.0,
        4.2, 1.15, 20, 3.0, 52.0, 88.0, 3.5, True, True, 3, 10_000, True, True, 180.0, 4.5, 65.0, 88.0, 4.5,
        8_000, 36_000, 2.4, False, 0.65,
    ),
    "xrp-15m": StreamPreset(
        "xrp-15m", "xrp", "15m", 900, "XRP-USD", 5.0, 5.5, 800, 300_000, 880.0, 3.0, 0, 40.0,
        4.2, 1.15, 20, 3.0, 52.0, 88.0, 3.5, True, True, 3, 10_000, True, True, 180.0, 4.5, 65.0, 88.0, 4.5,
        8_000, 36_000, 3.0, False, 0.65,
    ),
}


def build_pmus_slug(asset: str, horizon: str, start_s: int) -> str:
    prefix = PMUS_PREFIX[asset]
    stamp = time.strftime("%Y-%m-%d-%H%M", time.gmtime(start_s))
    return f"{prefix}-updown-{horizon}-{stamp}z"


def extract_boundary_price(payload: dict, target_ts_s: int) -> float | None:
    """Extract official PM US 1s reference price (`close`, `tickCount >= 1`) at `target_ts_s`."""
    for ser in payload.get("series") or ():
        for candle in ser.get("candles") or ():
            try:
                ts = int(candle["timestamp"])
                ticks = int(candle.get("tickCount", 0))
                val = float(candle["close"])
            except (KeyError, TypeError, ValueError):
                continue
            if ts == target_ts_s and ticks >= 1 and math.isfinite(val) and val > 0.0:
                return val
    return None


def fetch_boundary_price_http(asset: str, target_ts_s: int, timeout_s: float = 4.0) -> float | None:
    qs = urllib.parse.urlencode(
        {
            "assets": f"crypto:{asset}",
            "from": str(target_ts_s - 1),
            "to": str(target_ts_s + 1),
            "bucket": "ASSET_PRICE_BUCKET_1S",
        }
    )
    req = urllib.request.Request(
        f"{ASSET_PRICES_URL}?{qs}",
        headers={"User-Agent": "doppel-rolling-sniper/0.4", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        if resp.status != 200:
            return None
        data = json.loads(resp.read().decode("utf-8"))
    return extract_boundary_price(data, target_ts_s)


def wait_for_boundary_price(
    asset: str,
    target_ts_s: int,
    deadline_s: float,
    fetcher: Callable[[str, int], float | None] = fetch_boundary_price_http,
    poll_s: float = 0.4,
    clock: Callable[[], float] = time.time,
    sleeper: Callable[[float], None] = time.sleep,
) -> float | None:
    while clock() < deadline_s:
        try:
            px = fetcher(asset, target_ts_s)
            if px is not None:
                return px
        except Exception:
            pass
        rem = deadline_s - clock()
        if rem <= 0:
            break
        sleeper(min(poll_s, rem))
    return None


def extract_realized_sigma_bps(
    candles: object,
    fallback_bps: float,
    before_ts_s: int | None = None,
) -> float:
    """Compute trailing realized 1s-equivalent volatility (bps/sqrt(s)) from PM US 1s reference candles
    (`{"series": [{"candles": [...]}]}`), with fallback support for Coinbase 1m candle lists.
    """
    pts: list[tuple[int, float]] = []
    min_dt, max_dt, min_n = 1, 5, 20
    if isinstance(candles, dict):
        for ser in candles.get("series") or ():
            for c in ser.get("candles") or ():
                try:
                    ts = int(c["timestamp"])
                    val = float(c["close"])
                    ticks = int(c.get("tickCount", 1))
                except (KeyError, TypeError, ValueError):
                    continue
                if ticks >= 1 and (before_ts_s is None or ts < before_ts_s) and math.isfinite(val) and val > 0.0:
                    pts.append((ts, val))
        pts.sort(key=lambda x: x[0])
        pts = pts[-600:]
    elif isinstance(candles, list):
        min_dt, max_dt, min_n = 60, 180, 3
        for row in candles:
            if not isinstance(row, (list, tuple)) or len(row) < 5:
                continue
            try:
                ts = int(row[0])
                close = float(row[4])
            except (TypeError, ValueError):
                continue
            if (before_ts_s is None or ts < before_ts_s) and math.isfinite(close) and close > 0.0:
                pts.append((ts, close))
        pts.sort(key=lambda x: x[0])
        pts = pts[-11:]
    else:
        return fallback_bps

    var_sum = 0.0
    n = 0
    for (t1, c1), (t2, c2) in zip(pts, pts[1:]):
        dt = t2 - t1
        if min_dt <= dt <= max_dt:
            lr = math.log(c2 / c1)
            var_sum += (lr * lr) / float(dt)
            n += 1
    if n < min_n:
        return fallback_bps
    raw_bps = math.sqrt(max(var_sum / float(n), 1e-12)) * 10_000.0
    # Prevent 1m-smoothed under-estimation from collapsing to a 1.20 bps hair-trigger floor.
    lo = 0.72 * fallback_bps
    hi = 2.4 * fallback_bps
    return round(min(max(raw_bps, lo), hi), 3)


def fetch_realized_sigma_bps_http(
    product_id: str,
    fallback_bps: float,
    before_ts_s: int | None = None,
    timeout_s: float = 2.5,
) -> float:
    end_ts = int(before_ts_s if before_ts_s is not None else time.time())
    asset = product_id.split("-")[0].strip().lower()
    # Primary: official PM US 1-second reference series (`crypto:<asset>`, true 1s variance).
    try:
        qs = urllib.parse.urlencode(
            {
                "assets": f"crypto:{asset}",
                "from": str(end_ts - 300),
                "to": str(end_ts),
                "bucket": "ASSET_PRICE_BUCKET_1S",
            }
        )
        req = urllib.request.Request(
            f"{ASSET_PRICES_URL}?{qs}",
            headers={"User-Agent": "doppel-rolling-sniper/0.4", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                sig = extract_realized_sigma_bps(data, -1.0, before_ts_s=before_ts_s)
                if sig > 0.0:
                    lo = 0.72 * fallback_bps
                    hi = 2.4 * fallback_bps
                    return round(min(max(sig, lo), hi), 3)
    except Exception:
        pass

    # Fallback: Coinbase 1m candles clamped to `[0.72 * fallback_bps, 2.4 * fallback_bps]`.
    try:
        req = urllib.request.Request(
            COINBASE_CANDLES_URL.format(product_id=urllib.parse.quote(product_id, safe="-")),
            headers={"User-Agent": "doppel-rolling-sniper/0.4", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            if resp.status != 200:
                return fallback_bps
            data = json.loads(resp.read().decode("utf-8"))
        return extract_realized_sigma_bps(data, fallback_bps, before_ts_s=before_ts_s)
    except Exception:
        return fallback_bps


def _num(val: object) -> float | None:
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    if isinstance(val, str):
        try:
            f = float(val)
            return f if math.isfinite(f) else None
        except ValueError:
            return None
    return None


def _pmus_fee_usd(vwap: float, qty: float, rebated: bool = True) -> float:
    if qty <= 0.0 or not (0.0 < vwap < 1.0):
        return 0.0
    billed = round(0.0695 * qty * vwap * (1.0 - vwap), 2)
    return billed * 0.30 if rebated else billed


def summarize_window_journal(
    journal_path: Path,
    ptb: float | None = None,
    settle: float | None = None,
    rebated_fees: bool = True,
) -> dict:
    """Parse `doppel-core-exec` window JSONL journal (`shadow` or `live`) into fills, P&L, and RTT stats."""
    orders = 0
    fills = 0
    net_pos_up = 0.0
    cash_flow_usd = 0.0
    fees_usd = 0.0
    sign_us_list: list[int] = []
    http_ms_list: list[float] = []

    if not journal_path.is_file():
        return {
            "orders": 0,
            "fills": 0,
            "net_pos_up": 0.0,
            "realized_pnl_usd": 0.0,
            "fees_usd": 0.0,
            "sign_us_p50": None,
            "http_ms_p50": None,
            "http_ms_max": None,
        }

    for raw_line in journal_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        rec = json.loads(line)
        if rec.get("path") != "/v1/orders" or rec.get("method") != "POST":
            continue
        orders += 1
        if isinstance(rec.get("sign_us"), int):
            sign_us_list.append(int(rec["sign_us"]))
        if isinstance(rec.get("http_ms"), (int, float)):
            http_ms_list.append(float(rec["http_ms"]))

        if rec.get("mode") != "live":
            continue
        resp = rec.get("response")
        if not isinstance(resp, dict):
            continue
        body = rec.get("body") or {}
        intent = str(body.get("intent", ""))
        limit_px = _num(((body.get("price") or {}).get("value"))) or 0.5

        root = resp.get("order") if isinstance(resp.get("order"), dict) else resp
        qty = _num(root.get("cumQuantity")) or _num(root.get("filledQuantity")) or 0.0
        avg_px = _num((root.get("avgPx") or {}).get("value") if isinstance(root.get("avgPx"), dict) else root.get("avgPx"))
        if qty <= 0.0 and isinstance(resp.get("executions"), list):
            max_cq = 0.0
            sum_lq = 0.0
            sum_pq = 0.0
            last_p = None
            for ex in resp["executions"]:
                if not isinstance(ex, dict):
                    continue
                ord_obj = ex.get("order") if isinstance(ex.get("order"), dict) else {}
                cq = _num(ex.get("cumQuantity")) or _num(ord_obj.get("cumQuantity")) or 0.0
                max_cq = max(max_cq, cq)
                o_ap = ord_obj.get("avgPx")
                o_p = _num(o_ap.get("value") if isinstance(o_ap, dict) else o_ap)
                if o_p and o_p > 0.0:
                    avg_px = o_p
                lq = _num(ex.get("lastShares")) or _num(ex.get("quantity")) or 0.0
                px_obj = ex.get("lastPx")
                p = _num(px_obj.get("value") if isinstance(px_obj, dict) else px_obj)
                if p and p > 0.0:
                    last_p = p
                if lq > 0.0:
                    sum_lq += lq
                    if p and p > 0.0:
                        sum_pq += p * lq
            qty = max_cq if max_cq > 0.0 else sum_lq
            if avg_px is None and sum_lq > 0.0 and sum_pq > 0.0:
                avg_px = sum_pq / sum_lq
            elif avg_px is None:
                avg_px = last_p

        if qty <= 0.0:
            continue
        fills += 1
        leg_px = avg_px if (avg_px is not None and 0.0 < avg_px < 1.0) else limit_px
        if leg_px > 1.0:
            leg_px /= 100.0
        up_px = leg_px
        signed_q = qty if intent in ("ORDER_INTENT_BUY_LONG", "ORDER_INTENT_SELL_SHORT") else -qty
        fee = _pmus_fee_usd(up_px, qty, rebated=rebated_fees)
        net_pos_up += signed_q
        cash_flow_usd -= signed_q * up_px + fee
        fees_usd += fee

    settle_val = 0.0
    if abs(net_pos_up) > 1e-6 and ptb is not None and settle is not None:
        up_wins = 1.0 if settle >= ptb else 0.0
        # Long Up (+q) pays +$1 if Up wins; Short Up (-q, opened with +up_px cash inflow) owes -$1 if Up wins.
        settle_val = net_pos_up * up_wins

    realized = round(cash_flow_usd + settle_val, 4)
    sign_sorted = sorted(sign_us_list)
    http_sorted = sorted(http_ms_list)
    return {
        "orders": orders,
        "fills": fills,
        "net_pos_up": round(net_pos_up, 4),
        "realized_pnl_usd": realized,
        "fees_usd": round(fees_usd, 4),
        "sign_us_p50": sign_sorted[len(sign_sorted) // 2] if sign_sorted else None,
        "http_ms_p50": round(http_sorted[len(http_sorted) // 2], 2) if http_sorted else None,
        "http_ms_max": round(http_sorted[-1], 2) if http_sorted else None,
    }


def write_kill_latch(kill_file: Path, why: str) -> None:
    kill_file.parent.mkdir(parents=True, exist_ok=True)
    if kill_file.exists():
        return
    payload = json.dumps({"latched_by": "run_rolling_sniper", "why": why, "ts_ns": time.time_ns()}) + "\n"
    with open(kill_file, "x", encoding="utf-8") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())


def load_daily_pnl(state_dir: Path, utc_day: str) -> float:
    path = state_dir / f"ledger-{utc_day}.json"
    if not path.is_file():
        return 0.0
    return float(json.loads(path.read_text(encoding="utf-8")).get("realized_pnl_usd", 0.0))


def load_portfolio_daily_pnl(root_state_dir: Path, utc_day: str) -> float:
    """Sum realized UTC-day P&L across all sibling stream directories for an account-wide hard loss stop."""
    if not root_state_dir.is_dir():
        return 0.0
    total = 0.0
    for lpath in root_state_dir.glob(f"*/ledger-{utc_day}.json"):
        try:
            total += float(json.loads(lpath.read_text(encoding="utf-8")).get("realized_pnl_usd", 0.0))
        except Exception:
            continue
    return round(total, 4)


def record_window_summary(state_dir: Path, utc_day: str, summary: dict) -> float:
    state_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = state_dir / f"ledger-{utc_day}.json"
    prev = 0.0
    windows = 0
    if ledger_path.is_file():
        cur = json.loads(ledger_path.read_text(encoding="utf-8"))
        prev = float(cur.get("realized_pnl_usd", 0.0))
        windows = int(cur.get("windows", 0))
    new_total = round(prev + float(summary.get("realized_pnl_usd", 0.0)), 4)
    tmp = ledger_path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"utc_day": utc_day, "windows": windows + 1, "realized_pnl_usd": new_total}, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, ledger_path)
    with open(state_dir / "windows.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(summary) + "\n")
    return new_total


def build_exec_command(
    *,
    binary: Path,
    mode: str,
    slug: str,
    preset: StreamPreset,
    open_usd: float,
    end_s: int,
    qty: float,
    max_run_ms: int,
    kill_file: Path,
    journal_path: Path,
    arming_receipt: Path | None,
    pmus_signer_sock: Path | None,
    pmus_market_signer_sock: Path | None,
    sigma_bps: float | None = None,
    max_cash_drift_usd: float = 1.0,
    shock_lock_dir: Path | None = None,
) -> list[str]:
    thresh_usd = round(open_usd * (preset.spot_thresh_bps / 10_000.0), 6)
    eff_sigma_bps = sigma_bps if (sigma_bps is not None and sigma_bps > 0.0) else preset.sigma_bps
    cmd = [
        str(binary),
        "--mode",
        mode,
        "--slug",
        slug,
        "--live-ws",
        "--allow-positive-cash-inflow",
        "--reconcile-interval-ms",
        str(preset.reconcile_interval_ms),
        "--reconcile-timeout-ms",
        str(preset.reconcile_timeout_ms),
        "--max-cash-drift-usd",
        f"{max_cash_drift_usd:g}",
        "--taker-max-qty",
        f"{qty:g}",
        "--taker-max-inventory",
        f"{qty:g}",
        "--taker-adverse-buffer-c",
        f"{preset.adverse_buffer_c:g}",
        "--taker-min-entry-c",
        f"{preset.min_entry_c:g}",
        "--taker-max-entry-c",
        f"{preset.max_entry_c:g}",
        "--taker-max-spread-c",
        f"{preset.max_spread_c:g}",
        "--taker-min-unpriced-impulse-c",
        f"{preset.min_unpriced_imp_c:g}",
        "--taker-slippage-c",
        "2.0",
        "--taker-cooldown-ms",
        str(preset.taker_cooldown_ms),
        "--window-open-usd",
        f"{open_usd:.8f}",
        "--window-end-s",
        str(end_s),
        "--spot-product",
        preset.spot_product,
        "--spot-lb-ms",
        str(preset.spot_lb_ms),
        "--spot-thresh-usd",
        f"{thresh_usd:.6f}",
        "--sigma-bps",
        f"{eff_sigma_bps:g}",
        "--spot-min-thresh-bps",
        f"{preset.spot_min_thresh_bps:g}",
        "--spot-sigma-mult",
        f"{preset.spot_sigma_mult:g}",
        "--spot-cooldown-ms",
        str(preset.spot_cooldown_ms),
        "--spot-max-tte-s",
        f"{preset.spot_max_tte_s:g}",
        "--max-run-ms",
        str(max_run_ms),
        "--kill-file",
        str(kill_file),
        "--journal",
        str(journal_path),
    ]
    if preset.enable_taker:
        cmd.append("--enable-taker")
    if preset.exit_after_ms > 0:
        cmd += ["--enable-edge-conv-exit", "--taker-exit-after-ms", str(preset.exit_after_ms)]
    if preset.endgame_hold:
        cmd.append("--enable-endgame-hold")
    if preset.trend_align:
        cmd.append("--spot-trend-align")
    if preset.enable_binance_lead:
        cmd.append("--enable-binance-lead")
    if preset.enable_theta_sweep:
        cmd += [
            "--enable-theta-sweep",
            "--theta-max-tte-s",
            f"{preset.theta_max_tte_s:g}",
            "--theta-min-dist-bps",
            f"{preset.theta_min_dist_bps:g}",
            "--theta-min-entry-c",
            f"{preset.theta_min_entry_c:g}",
            "--theta-max-entry-c",
            f"{preset.theta_max_entry_c:g}",
            "--theta-min-edge-c",
            f"{preset.theta_min_edge_c:g}",
            "--theta-sigma-scale",
            f"{preset.theta_sigma_scale:g}",
        ]
    if preset.spot_impulse_delay_ms > 0:
        cmd += ["--spot-impulse-delay-ms", str(preset.spot_impulse_delay_ms)]
    if shock_lock_dir is not None:
        cmd += [
            "--shock-lock-file",
            str(shock_lock_dir / f"shock-{preset.asset}.lock"),
            "--shock-lock-cooldown-ms",
            str(preset.shock_lock_cooldown_ms),
        ]
    if pmus_market_signer_sock is not None:
        cmd += ["--pmus-market-signer-sock", str(pmus_market_signer_sock)]
    if mode == "live":
        if arming_receipt is None or pmus_signer_sock is None:
            raise ValueError("live mode requires both --arming and --pmus-signer-sock")
        cmd += ["--arming", str(arming_receipt), "--pmus-signer-sock", str(pmus_signer_sock)]
    return cmd


def run_supervisor(
    args: argparse.Namespace,
    *,
    fetcher: Callable[[str, int], float | None] = fetch_boundary_price_http,
    sigma_fetcher: Callable[[str, float, int | None], float] = fetch_realized_sigma_bps_http,
    clock: Callable[[], float] = time.time,
    sleeper: Callable[[float], None] = time.sleep,
) -> int:
    preset = PRESETS[args.preset]
    qty = args.qty if args.qty is not None else preset.default_qty
    kill_file = Path(args.kill_file)
    root_state_dir = Path(args.state_dir)
    state_dir = root_state_dir / preset.name
    journals_dir = state_dir / "journals"
    journals_dir.mkdir(parents=True, exist_ok=True)

    if args.mode == "live" and (not args.arming or not args.pmus_signer_sock):
        print("refused: --mode live requires --arming and --pmus-signer-sock", file=sys.stderr)
        return 2

    stop_requested = False

    def _on_signal(signum: int, _frame: object) -> None:
        nonlocal stop_requested
        stop_requested = True
        write_kill_latch(kill_file, f"supervisor_signal_{signum}")

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    windows_done = 0
    last_start_s = -1

    while not stop_requested:
        if kill_file.exists():
            print(f"halted: kill latch present at {kill_file}", file=sys.stderr)
            return 10

        now = clock()
        utc_day = datetime.datetime.fromtimestamp(now, tz=datetime.timezone.utc).strftime("%Y%m%d")
        daily_pnl = min(load_daily_pnl(state_dir, utc_day), load_portfolio_daily_pnl(root_state_dir, utc_day))
        if daily_pnl <= -abs(args.daily_loss_stop_usd):
            write_kill_latch(kill_file, f"daily_loss_stop_hit:{daily_pnl:.2f}")
            print(f"halted: daily P&L {daily_pnl:+.2f} breached -{abs(args.daily_loss_stop_usd):.2f}", file=sys.stderr)
            return 10

        w_len = preset.horizon_s
        start_s = int(now // w_len) * w_len
        end_s = start_s + w_len
        rem_s = end_s - now

        if start_s == last_start_s or rem_s <= args.stop_before_end_s + 5.0:
            wait_s = max(0.2, end_s - clock() + 1.2)
            sleeper(min(wait_s, 5.0))
            continue

        # Wait at least 1.2s (+ deterministic sibling rollover stagger) past window open so `timestamp == start_s - 1`
        # is published and multi-stream `/v1/portfolio/positions` startups never burst simultaneously.
        min_open_s = start_s + 1.2 + preset.rollover_stagger_s
        if now < min_open_s:
            sleeper(min_open_s - now)

        ptb = wait_for_boundary_price(
            preset.asset,
            start_s - 1,
            deadline_s=min(clock() + args.strike_timeout_s, end_s - args.stop_before_end_s - 4.0),
            fetcher=fetcher,
            clock=clock,
            sleeper=sleeper,
        )
        last_start_s = start_s
        slug = build_pmus_slug(preset.asset, preset.horizon, start_s)

        if ptb is None:
            print(f"[{preset.name}] {slug}: skipped (opening strike A({start_s - 1}) unavailable)", file=sys.stderr)
            windows_done += 1
            if args.max_windows and windows_done >= args.max_windows:
                return 0
            continue

        live_sigma_bps = sigma_fetcher(preset.spot_product, preset.sigma_bps, start_s)
        run_ms = int(max(1.0, (end_s - args.stop_before_end_s - clock())) * 1000.0)
        journal_path = journals_dir / f"{slug}.jsonl"
        cmd = build_exec_command(
            binary=Path(args.binary),
            mode=args.mode,
            slug=slug,
            preset=preset,
            open_usd=ptb,
            end_s=end_s,
            qty=qty,
            max_run_ms=run_ms,
            kill_file=kill_file,
            journal_path=journal_path,
            arming_receipt=Path(args.arming) if args.arming else None,
            pmus_signer_sock=Path(args.pmus_signer_sock) if args.pmus_signer_sock else None,
            pmus_market_signer_sock=Path(args.pmus_market_signer_sock) if args.pmus_market_signer_sock else None,
            sigma_bps=live_sigma_bps,
            max_cash_drift_usd=args.max_cash_drift_usd,
            shock_lock_dir=root_state_dir,
        )
        print(
            f"[{preset.name}] {slug} mode={args.mode} ptb={ptb:.4f} sigma_bps={live_sigma_bps:.2f} qty={qty:g} run_ms={run_ms}",
            file=sys.stderr,
            flush=True,
        )
        proc = subprocess.run(cmd, check=False)

        # If any residual position remained open past +2s exit, wait briefly after window close for A(end_s - 1).
        prelim = summarize_window_journal(journal_path, ptb=ptb, settle=None)
        settle_px = None
        if abs(prelim["net_pos_up"]) > 1e-6:
            wait_close = end_s + 1.5 - clock()
            if wait_close > 0:
                sleeper(wait_close)
            settle_px = wait_for_boundary_price(
                preset.asset,
                end_s - 1,
                deadline_s=clock() + 10.0,
                fetcher=fetcher,
                clock=clock,
                sleeper=sleeper,
            )
        summary = summarize_window_journal(journal_path, ptb=ptb, settle=settle_px)
        summary.update(
            {
                "preset": preset.name,
                "slug": slug,
                "mode": args.mode,
                "start_s": start_s,
                "end_s": end_s,
                "ptb": ptb,
                "sigma_bps": live_sigma_bps,
                "settle": settle_px,
                "exit_code": proc.returncode,
            }
        )
        cum_pnl = record_window_summary(state_dir, utc_day, summary)
        port_pnl = load_portfolio_daily_pnl(root_state_dir, utc_day)
        print(
            f"[{preset.name}] {slug} done rc={proc.returncode} orders={summary['orders']} fills={summary['fills']} "
            f"win_pnl={summary['realized_pnl_usd']:+.2f} day_pnl={cum_pnl:+.2f} port_pnl={port_pnl:+.2f} http_p50={summary['http_ms_p50']}",
            file=sys.stderr,
            flush=True,
        )

        if proc.returncode != 0 or kill_file.exists():
            print(f"halted: doppel-core-exec exited with rc={proc.returncode}", file=sys.stderr)
            return proc.returncode if proc.returncode != 0 else 10

        worst_pnl = min(cum_pnl, port_pnl)
        if worst_pnl <= -abs(args.daily_loss_stop_usd):
            write_kill_latch(kill_file, f"daily_loss_stop_hit:{worst_pnl:.2f}")
            print(f"halted: daily P&L {worst_pnl:+.2f} breached -{abs(args.daily_loss_stop_usd):.2f}", file=sys.stderr)
            return 10

        windows_done += 1
        if args.max_windows and windows_done >= args.max_windows:
            return 0

    return 10 if kill_file.exists() else 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="24/7 Rolling Multi-Window Supervisor for doppel-core-exec")
    ap.add_argument("--preset", choices=sorted(PRESETS.keys()), default="btc-5m")
    ap.add_argument("--mode", choices=("shadow", "live"), default="shadow")
    ap.add_argument("--qty", type=float, default=None, help="Max IOC contracts per snipe (defaults to preset)")
    ap.add_argument("--daily-loss-stop-usd", type=float, default=60.0)
    ap.add_argument("--max-cash-drift-usd", type=float, default=1.0, help="Reconcile cash drift budget (increase when sharing account across sibling streams)")
    ap.add_argument("--binary", default="/opt/doppel-bin/doppel-core-exec")
    ap.add_argument("--state-dir", default="/var/lib/doppel/sniper")
    ap.add_argument("--kill-file", default="/var/lib/doppel/core/KILL")
    ap.add_argument("--arming", default=None, help="Owner-signed arming receipt path (required for live)")
    ap.add_argument("--pmus-signer-sock", default=None, help="PM US REST order signer socket (required for live)")
    ap.add_argument("--pmus-market-signer-sock", default=None)
    ap.add_argument("--strike-timeout-s", type=float, default=12.0)
    ap.add_argument("--stop-before-end-s", type=float, default=3.0)
    ap.add_argument("--max-windows", type=int, default=0, help="Stop after N windows (0 = run forever)")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    return run_supervisor(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
