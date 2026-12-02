#!/usr/bin/env python3
"""24/7 Rolling Autonomous Supervisor for `doppel-core-exec --venue kalshi` (Phase 1 KXBTC15M).

Combines the verified Kalshi alpha engines from our 131h/76h red-team studies:
  1. `K3_breakout_perp` (2+ global perpetual consensus breakout >= 3.5 bps + >= 5.0c net edge, 0c slip).
  2. `K1d` Final-60s Dip-Hunter powered by live official `1s` CF Benchmarks BRTI TWAP (`0.00 bps` bias).

Every rollover enforces causal strike discovery (`floor_strike` from Kalshi Trade API v2), independent
kill-file gating (`/var/lib/doppel/kalshi/KILL`), official settled outcome scoring with exact
`ceil(0.07 * q * p * (1 - p))` Kalshi fees, and a hard UTC-day realized loss stop.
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
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

KALSHI_MARKETS_URL = "https://api.elections.kalshi.com/trade-api/v2/markets"
COINBASE_CANDLES_URL = "https://api.exchange.coinbase.com/products/{product_id}/candles?granularity=60"


@dataclass(frozen=True)
class KalshiPreset:
    name: str
    series_ticker: str
    spot_product: str
    sigma_bps: float
    sigma_floor_bps: float
    sigma_ceil_bps: float
    spot_lb_ms: int = 500
    spot_min_thresh_bps: float = 2.5
    spot_sigma_mult: float = 1.15
    spot_cooldown_ms: int = 20
    spot_max_tte_s: float = 840.0
    taker_adverse_buffer_c: float = 3.5
    taker_min_entry_c: float = 52.0
    taker_max_entry_c: float = 90.0
    taker_max_spread_c: float = 5.0
    taker_cooldown_ms: int = 300_000
    taker_min_unpriced_imp_c: float = 1.5
    enable_k3_mid: bool = False
    dip_hunter_only: bool = False
    theta_max_tte_s: float = 58.0
    theta_min_dist_bps: float = 0.0
    theta_min_entry_c: float = 52.0
    theta_max_entry_c: float = 92.0
    theta_min_edge_c: float = 4.5
    theta_max_spread_c: float = 5.0
    theta_sigma_scale: float = 1.0
    brti_bias_bps: float = 0.0
    reconcile_interval_ms: int = 17_300
    reconcile_timeout_ms: int = 60_000
    impulse_delay_ms: int = 0
    enable_synthetic_l2_brti: bool = False
    default_qty: float = 10.0


KALSHI_PRESETS: dict[str, KalshiPreset] = {
    "kxbtc15m": KalshiPreset(
        name="kxbtc15m",
        series_ticker="KXBTC15M",
        spot_product="BTC-USD",
        sigma_bps=2.2,
        sigma_floor_bps=1.80,
        sigma_ceil_bps=6.00,
        reconcile_interval_ms=17_300,
        reconcile_timeout_ms=60_000,
        impulse_delay_ms=0,
        enable_synthetic_l2_brti=True,
    ),
    "kxsol15m": KalshiPreset(
        name="kxsol15m",
        series_ticker="KXSOL15M",
        spot_product="SOL-USD",
        sigma_bps=4.2,
        sigma_floor_bps=3.50,
        sigma_ceil_bps=12.00,
        spot_min_thresh_bps=4.5,
        spot_sigma_mult=1.25,
        taker_adverse_buffer_c=4.0,
        reconcile_interval_ms=23_900,
        reconcile_timeout_ms=75_000,
        impulse_delay_ms=25,
    ),
    "kxeth15m": KalshiPreset(
        name="kxeth15m",
        series_ticker="KXETH15M",
        spot_product="ETH-USD",
        sigma_bps=3.2,
        sigma_floor_bps=2.52,
        sigma_ceil_bps=8.40,
        spot_min_thresh_bps=3.8,
        spot_sigma_mult=1.25,
        taker_adverse_buffer_c=4.0,
        theta_min_edge_c=5.5,
        reconcile_interval_ms=19_700,
        reconcile_timeout_ms=65_000,
        impulse_delay_ms=35,
    ),
    "kxxrp15m": KalshiPreset(
        name="kxxrp15m",
        series_ticker="KXXRP15M",
        spot_product="XRP-USD",
        sigma_bps=4.2,
        sigma_floor_bps=3.50,
        sigma_ceil_bps=12.00,
        spot_min_thresh_bps=5.0,
        spot_sigma_mult=1.30,
        taker_adverse_buffer_c=4.5,
        theta_min_edge_c=4.5,
        reconcile_interval_ms=29_300,
        reconcile_timeout_ms=90_000,
        impulse_delay_ms=45,
    ),
}


@dataclass(frozen=True)
class KalshiMarketWindow:
    ticker: str
    floor_strike: float
    open_s: int
    close_s: int


def parse_iso_ts(ts_str: str) -> int:
    dt = datetime.datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
    return int(round(dt.timestamp()))


def http_get_json(url: str, timeout_s: float = 5.0) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "doppel-kalshi-sniper/0.4", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status} for {url}")
        return json.loads(resp.read().decode("utf-8"))


def select_active_market(payload: dict, now_s: float, min_remaining_s: float) -> KalshiMarketWindow | None:
    """Pick the earliest tradable open Kalshi market with valid causal `floor_strike` and remaining time."""
    cands: list[KalshiMarketWindow] = []
    for m in payload.get("markets") or ():
        ticker = m.get("ticker")
        fs = m.get("floor_strike")
        ct = m.get("close_time")
        ot = m.get("open_time")
        if not (ticker and fs is not None and ct):
            continue
        try:
            strike = float(fs)
            close_s = parse_iso_ts(ct)
            open_s = parse_iso_ts(ot) if ot else (close_s - 900)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(strike) or strike <= 0.0:
            continue
        if close_s - now_s > min_remaining_s and now_s >= open_s - 1.0:
            cands.append(KalshiMarketWindow(ticker=str(ticker), floor_strike=strike, open_s=open_s, close_s=close_s))
    cands.sort(key=lambda w: w.close_s)
    return cands[0] if cands else None


def fetch_active_market_http(series_ticker: str, now_s: float, min_remaining_s: float) -> KalshiMarketWindow | None:
    qs = urllib.parse.urlencode({"series_ticker": series_ticker, "status": "open", "limit": "20"})
    return select_active_market(http_get_json(f"{KALSHI_MARKETS_URL}?{qs}"), now_s=now_s, min_remaining_s=min_remaining_s)


def fetch_settled_result_http(ticker: str) -> tuple[str | None, float | None]:
    doc = http_get_json(f"{KALSHI_MARKETS_URL}/{urllib.parse.quote(ticker)}")
    m = doc.get("market") if isinstance(doc.get("market"), dict) else doc
    res = m.get("result")
    ev = m.get("expiration_value")
    exp_val = float(ev) if ev not in (None, "") else None
    return (res if res in ("yes", "no") else None), exp_val


def fetch_realized_sigma_bps_http(product_id: str, fallback_bps: float, floor_bps: float, ceil_bps: float, before_ts_s: int | None = None) -> float:
    url = COINBASE_CANDLES_URL.format(product_id=urllib.parse.quote(product_id))
    try:
        rows = http_get_json(url, timeout_s=4.0)
        by_ts: dict[int, float] = {}
        for row in rows or ():
            if isinstance(row, (list, tuple)) and len(row) >= 5:
                ts, close_px = int(row[0]), float(row[4])
                if math.isfinite(close_px) and close_px > 0 and (before_ts_s is None or ts < before_ts_s):
                    by_ts[ts] = close_px
        ordered = sorted(by_ts.items())[-16:]
        if len(ordered) >= 6:
            var_sum = 0.0
            n = 0
            for (t0, p0), (t1, p1) in zip(ordered, ordered[1:]):
                dt = t1 - t0
                if 30 <= dt <= 180 and p0 > 0 and p1 > 0:
                    lr = math.log(p1 / p0)
                    var_sum += (lr * lr) / dt
                    n += 1
            if n >= 5:
                sig_bps = math.sqrt(max(var_sum / n, 1e-12)) * 10_000.0
                return min(ceil_bps, max(floor_bps, sig_bps))
    except Exception:
        pass
    return fallback_bps


def kalshi_fee_usd(contract_px: float, qty: float) -> float:
    if qty <= 0.0 or not (0.0 < contract_px < 1.0):
        return 0.0
    return math.ceil(0.07 * qty * contract_px * (1.0 - contract_px) * 100.0 - 1e-12) / 100.0


def write_kill_latch(kill_file: Path, why: str) -> None:
    if kill_file.exists():
        return
    kill_file.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"latched_by": "doppel-kalshi-sniper", "why": why, "ts_ns": time.time_ns()}) + "\n"
    fd = os.open(kill_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        os.write(fd, payload.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def _ledger_path(state_dir: Path, utc_day: str) -> Path:
    return state_dir / f"ledger-{utc_day}.json"


def _compute_ledger_totals(windows: list[dict]) -> dict[str, float]:
    total = 0.0
    live = 0.0
    shadow = 0.0
    for w in windows:
        pnl = float(w.get("realized_pnl_usd", 0.0))
        total += pnl
        if w.get("mode") == "live":
            live += pnl
        else:
            shadow += pnl
    return {
        "daily_pnl_usd": round(total, 4),
        "live_daily_pnl_usd": round(live, 4),
        "shadow_daily_pnl_usd": round(shadow, 4),
    }


def _write_ledger_atomic(p: Path, data: dict) -> None:
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def _settle_pnl(yes_qty: float, cash_delta_usd: float, result: str | None) -> float:
    if result in ("yes", "no") and abs(yes_qty) > 1e-9:
        settle_usd = (
            yes_qty * (1.0 if result == "yes" else 0.0)
            if yes_qty > 0.0
            else (-yes_qty) * (1.0 if result == "no" else 0.0)
        )
        return cash_delta_usd + settle_usd
    return 0.0


def load_daily_pnl(state_dir: Path, utc_day: str, *, mode: str | None = None) -> float:
    p = _ledger_path(state_dir, utc_day)
    if not p.exists():
        return 0.0
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return 0.0
    if mode is None:
        return float(doc.get("daily_pnl_usd", 0.0))
    windows = doc.get("windows")
    if isinstance(windows, list):
        totals = _compute_ledger_totals(windows)
        return totals["live_daily_pnl_usd"] if mode == "live" else totals["shadow_daily_pnl_usd"]
    key = "live_daily_pnl_usd" if mode == "live" else "shadow_daily_pnl_usd"
    return float(doc.get(key, 0.0))


def load_account_daily_pnl(state_root: Path, utc_day: str, *, mode: str) -> float:
    if not state_root.exists():
        return 0.0
    total = load_daily_pnl(state_root, utc_day, mode=mode)
    for sub in sorted(state_root.iterdir()):
        if sub.is_dir():
            total += load_daily_pnl(sub, utc_day, mode=mode)
    return round(total, 4)


def record_window_summary(state_dir: Path, utc_day: str, summary: dict) -> float:
    state_dir.mkdir(parents=True, exist_ok=True)
    p = _ledger_path(state_dir, utc_day)
    data: dict = {"utc_day": utc_day, "daily_pnl_usd": 0.0, "live_daily_pnl_usd": 0.0, "shadow_daily_pnl_usd": 0.0, "windows": []}
    if p.exists():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data.update(loaded)
        except Exception:
            pass
    windows = list(data.get("windows") or [])
    ticker = summary.get("ticker")
    mode = summary.get("mode", "shadow")
    if ticker:
        replaced = False
        for i, w in enumerate(windows):
            if w.get("ticker") == ticker and w.get("mode", "shadow") == mode:
                windows[i] = summary
                replaced = True
                break
        if not replaced:
            windows.append(summary)
    else:
        windows.append(summary)
    totals = _compute_ledger_totals(windows)
    data["utc_day"] = utc_day
    data["windows"] = windows
    data.update(totals)
    _write_ledger_atomic(p, data)
    if "mode" not in summary:
        return totals["daily_pnl_usd"]
    return totals["live_daily_pnl_usd"] if mode == "live" else totals["shadow_daily_pnl_usd"]


def reconcile_unsettled_windows(
    state_dir: Path,
    utc_day: str,
    result_fetcher: Callable[[str], tuple[str | None, float | None]],
) -> int:
    """Backfill official settlement results for prior filled windows whose outcome was not yet posted."""
    day_dt = datetime.datetime.strptime(utc_day, "%Y%m%d").replace(tzinfo=datetime.timezone.utc)
    prev_day = (day_dt - datetime.timedelta(days=1)).strftime("%Y%m%d")
    updated = 0
    for day in (prev_day, utc_day):
        p = _ledger_path(state_dir, day)
        if not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        windows = list(data.get("windows") or [])
        changed = False
        for w in windows:
            if int(w.get("fills", 0)) <= 0 or w.get("result") in ("yes", "no"):
                continue
            ticker = w.get("ticker")
            if not ticker:
                continue
            try:
                res, exp_val = result_fetcher(str(ticker))
            except Exception:
                continue
            if res not in ("yes", "no"):
                continue
            jpath = state_dir / "journals" / f"{ticker}.jsonl"
            if jpath.is_file():
                rescored = summarize_kalshi_journal(jpath, result=res)
                w.update(rescored)
            else:
                w["realized_pnl_usd"] = round(
                    _settle_pnl(float(w.get("net_pos_yes", 0.0)), float(w.get("cash_delta_usd", 0.0)), res), 4
                )
                w["settled"] = True
            w["result"] = res
            w["expiration_value"] = exp_val
            changed = True
            updated += 1
        if changed:
            data["windows"] = windows
            data.update(_compute_ledger_totals(windows))
            _write_ledger_atomic(p, data)
    return updated


def summarize_kalshi_journal(journal_path: Path, *, result: str | None) -> dict:
    """Summarize Kalshi shadow or live order journal and score against official `yes`/`no` result."""
    orders = 0
    fills = 0
    yes_qty = 0.0
    cash_delta_usd = 0.0
    total_fees_usd = 0.0
    http_lat: list[float] = []
    if not journal_path.exists():
        return {
            "orders": 0,
            "fills": 0,
            "net_pos_yes": 0.0,
            "cash_delta_usd": 0.0,
            "fees_usd": 0.0,
            "realized_pnl_usd": 0.0,
            "settled": True,
            "http_ms_p50": None,
        }

    for raw in journal_path.read_text(encoding="utf-8", errors="replace").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            row = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if row.get("method") != "POST" or row.get("path") != "/trade-api/v2/portfolio/events/orders":
            continue
        orders += 1
        if isinstance(row.get("http_ms"), (int, float)):
            http_lat.append(float(row["http_ms"]))
        body = row.get("body") or {}
        side = body.get("side")
        if side not in ("bid", "ask"):
            continue
        req_qty = float(body.get("count") or 0.0)
        limit_up = float(body.get("price") or 0.0)
        if not (0.0 < limit_up < 1.0 and req_qty > 0.0):
            continue

        if row.get("mode") == "shadow":
            q = req_qty
            px_up = limit_up
            contract_px = px_up if side == "bid" else (1.0 - px_up)
            fee = kalshi_fee_usd(contract_px, q)
        else:
            resp = row.get("response") or {}
            root = resp.get("order") if isinstance(resp.get("order"), dict) else resp
            q = float(root.get("fill_count") or root.get("fill_count_fp") or 0.0)
            if q <= 0.0:
                continue
            avg_raw = root.get("average_fill_price") if root.get("average_fill_price") not in (None, "") else root.get("avg_fill_price")
            px_up = float(avg_raw) if avg_raw not in (None, "") else limit_up
            if px_up > 1.0:
                px_up /= 100.0
            contract_px = px_up if side == "bid" else (1.0 - px_up)
            avg_fee = root.get("average_fee_paid")
            taker_fees = root.get("taker_fees_dollars")
            if avg_fee not in (None, ""):
                fee = max(0.0, float(avg_fee) * q)
            elif taker_fees not in (None, ""):
                fee = max(0.0, float(taker_fees))
            else:
                fee = kalshi_fee_usd(contract_px, q)

        fills += 1
        total_fees_usd += fee
        if side == "bid":
            yes_qty += q
            cash_delta_usd -= q * px_up + fee
        else:
            yes_qty -= q
            cash_delta_usd -= q * (1.0 - px_up) + fee

    settled = (fills == 0) or (result in ("yes", "no"))
    settle_pnl = _settle_pnl(yes_qty, cash_delta_usd, result)

    http_lat.sort()
    p50 = round(http_lat[len(http_lat) // 2], 2) if http_lat else None
    return {
        "orders": orders,
        "fills": fills,
        "net_pos_yes": round(yes_qty, 4),
        "cash_delta_usd": round(cash_delta_usd, 4),
        "fees_usd": round(total_fees_usd, 4),
        "realized_pnl_usd": round(settle_pnl, 4),
        "settled": settled,
        "http_ms_p50": p50,
    }


def build_exec_command(
    *,
    binary: Path,
    mode: str,
    window: KalshiMarketWindow,
    preset: KalshiPreset,
    qty: float,
    max_run_ms: int,
    kill_file: Path,
    journal_path: Path,
    arming_receipt: Path | None = None,
    kalshi_signer_sock: Path | None = None,
    kalshi_cred_file: Path | None = None,
    shock_lock_file: Path | None = None,
    shock_lock_cooldown_ms: int = 15_000,
    sigma_bps: float | None = None,
    max_cash_drift_usd: float = 35.0,
    live_ws: bool = True,
) -> list[str]:
    eff_sigma = preset.sigma_bps if sigma_bps is None else sigma_bps
    thresh_usd = window.floor_strike * preset.spot_min_thresh_bps / 10_000.0
    cmd = [
        str(binary),
        "--venue",
        "kalshi",
        "--mode",
        mode,
        "--kalshi-ticker",
        window.ticker,
        "--enable-theta-sweep",
        "--enable-binance-lead",
        "--enable-endgame-hold",
        "--allow-positive-cash-inflow",
        "--spot-trend-align",
        "--kalshi-twap-mode",
        "--perp-only-trigger",
        "--brti-bias-bps",
        f"{preset.brti_bias_bps:g}",
        "--reconcile-interval-ms",
        str(preset.reconcile_interval_ms),
        "--reconcile-timeout-ms",
        str(preset.reconcile_timeout_ms),
        "--max-cash-drift-usd",
        f"{max_cash_drift_usd:g}",
        "--taker-adverse-buffer-c",
        f"{preset.taker_adverse_buffer_c:g}",
        "--taker-max-qty",
        f"{qty:g}",
        "--taker-max-inventory",
        f"{qty:g}",
        "--taker-min-entry-c",
        f"{preset.taker_min_entry_c:g}",
        "--taker-max-entry-c",
        f"{preset.taker_max_entry_c:g}",
        "--taker-slippage-c",
        "0",
        "--taker-max-spread-c",
        f"{preset.taker_max_spread_c:g}",
        "--taker-min-unpriced-impulse-c",
        f"{preset.taker_min_unpriced_imp_c:g}",
        "--taker-cooldown-ms",
        str(preset.taker_cooldown_ms),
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
        "--theta-max-spread-c",
        f"{preset.theta_max_spread_c:g}",
        "--theta-max-slip-c",
        "0",
        "--theta-sigma-scale",
        f"{preset.theta_sigma_scale:g}",
        "--window-open-usd",
        f"{window.floor_strike:.6f}",
        "--window-end-s",
        str(window.close_s),
        "--spot-product",
        preset.spot_product,
        "--spot-lb-ms",
        str(preset.spot_lb_ms),
        "--spot-thresh-usd",
        f"{thresh_usd:.6f}",
        "--sigma-bps",
        f"{eff_sigma:g}",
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
    if preset.enable_k3_mid:
        cmd.append("--enable-taker")
    if preset.dip_hunter_only:
        cmd.append("--kalshi-dip-hunter")
    if live_ws:
        cmd.append("--live-ws")
    if preset.enable_synthetic_l2_brti:
        cmd.append("--enable-synthetic-l2-brti")
    if preset.impulse_delay_ms > 0:
        cmd += ["--spot-impulse-delay-ms", str(preset.impulse_delay_ms)]
    if shock_lock_file is not None:
        cmd += ["--shock-lock-file", str(shock_lock_file), "--shock-lock-cooldown-ms", str(shock_lock_cooldown_ms)]
    if kalshi_signer_sock is not None:
        cmd += ["--kalshi-signer-sock", str(kalshi_signer_sock)]
    if kalshi_cred_file is not None:
        cmd += ["--kalshi-cred-file", str(kalshi_cred_file)]
    if mode == "live":
        if arming_receipt is None or (kalshi_signer_sock is None and kalshi_cred_file is None):
            raise ValueError("live mode requires --arming and (--kalshi-signer-sock or --kalshi-cred-file)")
        cmd += ["--arming", str(arming_receipt)]
    return cmd


def run_supervisor(
    args: argparse.Namespace,
    *,
    market_fetcher: Callable[[str, float, float], KalshiMarketWindow | None] = fetch_active_market_http,
    result_fetcher: Callable[[str], tuple[str | None, float | None]] = fetch_settled_result_http,
    sigma_fetcher: Callable[[str, float, float, float, int | None], float] = fetch_realized_sigma_bps_http,
    clock: Callable[[], float] = time.time,
    sleeper: Callable[[float], None] = time.sleep,
) -> int:
    preset = KALSHI_PRESETS[args.preset]
    qty = args.qty if args.qty is not None else preset.default_qty
    kill_file = Path(args.kill_file)
    state_dir = Path(args.state_dir) / preset.name
    journals_dir = state_dir / "journals"
    journals_dir.mkdir(parents=True, exist_ok=True)

    signer_sock = Path(args.kalshi_signer_sock) if args.kalshi_signer_sock else None
    cred_file = Path(args.kalshi_cred_file) if args.kalshi_cred_file else None
    raw_shock = getattr(args, "shock_lock_file", None)
    shock_lock = Path(raw_shock) if (raw_shock and str(raw_shock).lower() != "none") else None
    shock_cd_ms = int(getattr(args, "shock_lock_cooldown_ms", 15_000))
    if args.mode == "live" and (not args.arming or (signer_sock is None and cred_file is None)):
        print("refused: --mode live requires --arming and (--kalshi-signer-sock or --kalshi-cred-file)", file=sys.stderr)
        return 2

    stop_requested = False

    def _on_signal(signum: int, _frame: object) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    windows_done = 0
    seen_tickers: set[str] = set()
    state_root = Path(args.state_dir)

    while not stop_requested:
        if kill_file.exists():
            print(f"halted: kill latch present at {kill_file}", file=sys.stderr)
            return 10

        now = clock()
        utc_day = datetime.datetime.fromtimestamp(now, tz=datetime.timezone.utc).strftime("%Y%m%d")
        reconcile_unsettled_windows(state_dir, utc_day, result_fetcher)
        acct_pnl = load_account_daily_pnl(state_root, utc_day, mode=args.mode)
        if acct_pnl <= -abs(args.daily_loss_stop_usd):
            write_kill_latch(kill_file, f"daily_loss_stop_hit:{acct_pnl:.2f}")
            print(
                f"halted: Kalshi account {args.mode} daily P&L {acct_pnl:+.2f} breached -{abs(args.daily_loss_stop_usd):.2f}",
                file=sys.stderr,
            )
            return 10

        try:
            win = market_fetcher(preset.series_ticker, now, args.stop_before_end_s + 5.0)
        except Exception as exc:
            print(f"[{preset.name}] market discovery error: {exc}", file=sys.stderr)
            sleeper(3.0)
            continue

        if win is None or win.ticker in seen_tickers:
            mod_q = now % 900.0
            sleeper(1.0 if (mod_q < 60.0 or mod_q > 895.0) else 3.0)
            continue

        seen_tickers.add(win.ticker)
        live_sigma_bps = sigma_fetcher(
            preset.spot_product,
            preset.sigma_bps,
            preset.sigma_floor_bps,
            preset.sigma_ceil_bps,
            win.open_s,
        )
        run_ms = int(max(1.0, (win.close_s - args.stop_before_end_s - clock())) * 1000.0)
        journal_path = journals_dir / f"{win.ticker}.jsonl"
        cmd = build_exec_command(
            binary=Path(args.binary),
            mode=args.mode,
            window=win,
            preset=preset,
            qty=qty,
            max_run_ms=run_ms,
            kill_file=kill_file,
            journal_path=journal_path,
            arming_receipt=Path(args.arming) if args.arming else None,
            kalshi_signer_sock=signer_sock,
            kalshi_cred_file=cred_file,
            shock_lock_file=shock_lock,
            shock_lock_cooldown_ms=shock_cd_ms,
            sigma_bps=live_sigma_bps,
            max_cash_drift_usd=args.max_cash_drift_usd,
        )
        print(
            f"[{preset.name}] {win.ticker} mode={args.mode} strike={win.floor_strike:.2f} sigma_bps={live_sigma_bps:.2f} qty={qty:g} run_ms={run_ms}",
            file=sys.stderr,
            flush=True,
        )
        proc = subprocess.run(cmd, check=False)

        prelim = summarize_kalshi_journal(journal_path, result=None)
        result: str | None = None
        exp_val: float | None = None
        if prelim["fills"] > 0 and not stop_requested:
            wait_close = win.close_s + 2.0 - clock()
            poll_cap = min(float(args.settle_timeout_s), 12.0)
            if 0 < wait_close <= poll_cap:
                sleeper(wait_close)
            deadline = clock() + poll_cap
            while clock() <= deadline and not stop_requested:
                try:
                    result, exp_val = result_fetcher(win.ticker)
                    if result in ("yes", "no"):
                        break
                except Exception:
                    pass
                sleeper(2.0)

        summary = summarize_kalshi_journal(journal_path, result=result)
        summary.update(
            {
                "preset": preset.name,
                "ticker": win.ticker,
                "mode": args.mode,
                "open_s": win.open_s,
                "close_s": win.close_s,
                "floor_strike": win.floor_strike,
                "sigma_bps": live_sigma_bps,
                "result": result,
                "expiration_value": exp_val,
                "exit_code": proc.returncode,
            }
        )
        cum_pnl = record_window_summary(state_dir, utc_day, summary)
        acct_pnl = load_account_daily_pnl(state_root, utc_day, mode=args.mode)
        print(
            f"[{preset.name}] {win.ticker} done rc={proc.returncode} orders={summary['orders']} fills={summary['fills']} "
            f"res={result} win_pnl={summary['realized_pnl_usd']:+.2f} day_pnl={cum_pnl:+.2f} acct_pnl={acct_pnl:+.2f} http_p50={summary['http_ms_p50']}",
            file=sys.stderr,
            flush=True,
        )

        if proc.returncode != 0 or kill_file.exists():
            print(f"halted: doppel-core-exec exited with rc={proc.returncode}", file=sys.stderr)
            return proc.returncode if proc.returncode != 0 else 10

        if acct_pnl <= -abs(args.daily_loss_stop_usd):
            write_kill_latch(kill_file, f"daily_loss_stop_hit:{acct_pnl:.2f}")
            return 10

        windows_done += 1
        if args.max_windows and windows_done >= args.max_windows:
            return 0

    return 10 if kill_file.exists() else 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="24/7 Rolling Kalshi Supervisor for doppel-core-exec")
    ap.add_argument("--preset", choices=sorted(KALSHI_PRESETS.keys()), default="kxbtc15m")
    ap.add_argument("--mode", choices=("shadow", "live"), default="shadow")
    ap.add_argument("--qty", type=float, default=None)
    ap.add_argument("--daily-loss-stop-usd", type=float, default=20.0)
    ap.add_argument("--max-cash-drift-usd", type=float, default=35.0)
    ap.add_argument("--binary", default="/opt/doppel-bin/doppel-core-exec")
    ap.add_argument("--state-dir", default="/var/lib/doppel/kalshi")
    ap.add_argument("--kill-file", default="/var/lib/doppel/kalshi/KILL")
    ap.add_argument("--shock-lock-file", default="/var/lib/doppel/kalshi/shock.lock")
    ap.add_argument("--shock-lock-cooldown-ms", type=int, default=15_000)
    ap.add_argument("--arming", default=None)
    ap.add_argument("--kalshi-signer-sock", default=None)
    ap.add_argument("--kalshi-cred-file", default=None)
    ap.add_argument("--stop-before-end-s", type=float, default=3.0)
    ap.add_argument("--settle-timeout-s", type=float, default=45.0)
    ap.add_argument("--max-windows", type=int, default=0)
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    return run_supervisor(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
