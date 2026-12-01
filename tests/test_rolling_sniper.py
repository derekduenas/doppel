"""Unit tests for `ops/run_rolling_sniper.py`."""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
from pathlib import Path


def _load_module():
    path = Path(__file__).resolve().parents[1] / "ops" / "run_rolling_sniper.py"
    spec = importlib.util.spec_from_file_location("run_rolling_sniper", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_slug_and_boundary_extraction():
    mod = _load_module()
    # 2026-11-30T18:00:00Z == 1796061600
    assert mod.build_pmus_slug("btc", "5m", 1796061600) == "cpc-btc-updown-5m-2026-11-30-1800z"
    assert mod.build_pmus_slug("eth", "15m", 1796061600) == "cpceth-eth-updown-15m-2026-11-30-1800z"
    assert mod.build_pmus_slug("sol", "15m", 1796061600) == "cpcsol-sol-updown-15m-2026-11-30-1800z"

    payload = {
        "series": [
            {
                "candles": [
                    {"timestamp": 1796061598, "close": "95100.10", "tickCount": 60},
                    {"timestamp": 1796061599, "close": "95102.25", "tickCount": 60},
                ]
            }
        ]
    }
    assert mod.extract_boundary_price(payload, 1796061599) == 95102.25
    assert mod.extract_boundary_price(payload, 1796061600) is None

    # Trailing 1s PM US reference series (`ASSET_PRICE_BUCKET_1S`): +/- 2.5 bps/s -> ~2.5 bps/sqrt(s).
    s1_candles = []
    px1 = 95_000.0
    for k in range(60):
        ts = 1796061600 - (59 - k)
        px1 = px1 * (1.00025 if k % 2 == 0 else 1.0 / 1.00025)
        s1_candles.append({"timestamp": ts, "close": f"{px1:.4f}", "tickCount": 1})
    sig_1s = mod.extract_realized_sigma_bps({"series": [{"candles": s1_candles}]}, fallback_bps=2.5, before_ts_s=1796061600)
    assert 2.45 <= sig_1s <= 2.55

    # Ultra-calm 1s series clamps cleanly to 0.72 * fallback = 1.80 bps (never dropping to the old 1.20 bps floor bug).
    calm_candles = [{"timestamp": 1796061500 + k, "close": "95000.00", "tickCount": 1} for k in range(40)]
    assert mod.extract_realized_sigma_bps({"series": [{"candles": calm_candles}]}, fallback_bps=2.5) == 1.8

    # Trailing 1m candles fallback: steady ~15.5 bps/min == ~2.0 bps/sqrt(s), ignoring the forming bar at t=1796061600.
    candles = []
    px = 95_000.0
    for k in range(11):
        ts = 1796061600 - (10 - k) * 60
        px = px * (1.00155 if k % 2 == 0 else 1.0 / 1.00155)
        candles.append([ts, px - 10, px + 10, px, px if k < 10 else 99_999.0, 12.5])
    sig = mod.extract_realized_sigma_bps(candles, fallback_bps=2.5, before_ts_s=1796061600)
    assert 1.95 <= sig <= 2.05

    cmd = mod.build_exec_command(
        binary=Path("/opt/doppel-bin/doppel-core-exec"),
        mode="shadow",
        slug="cpc-btc-updown-5m-2026-11-30-1800z",
        preset=mod.PRESETS["btc-5m"],
        open_usd=95_000.0,
        end_s=1796061900,
        qty=15.0,
        max_run_ms=295_000,
        kill_file=Path("/tmp/KILL"),
        journal_path=Path("/tmp/j.jsonl"),
        arming_receipt=None,
        pmus_signer_sock=None,
        pmus_market_signer_sock=None,
        sigma_bps=sig,
        shock_lock_dir=Path("/var/lib/doppel/sniper"),
    )
    assert "--enable-taker" not in cmd
    assert "--enable-edge-conv-exit" not in cmd
    assert "--taker-exit-after-ms" not in cmd
    assert "--enable-binance-lead" in cmd
    assert "--enable-theta-sweep" in cmd
    assert "--spot-trend-align" in cmd
    assert "--enable-endgame-hold" in cmd
    assert "--allow-positive-cash-inflow" in cmd
    assert cmd[cmd.index("--reconcile-interval-ms") + 1] == "8000"
    assert cmd[cmd.index("--reconcile-timeout-ms") + 1] == "36000"
    assert cmd[cmd.index("--taker-min-entry-c") + 1] == "52"
    assert cmd[cmd.index("--taker-max-entry-c") + 1] == "88"
    assert cmd[cmd.index("--theta-max-tte-s") + 1] == "90"
    assert cmd[cmd.index("--theta-min-entry-c") + 1] == "65"
    assert cmd[cmd.index("--theta-max-entry-c") + 1] == "88"
    assert cmd[cmd.index("--theta-min-edge-c") + 1] == "4"
    assert cmd[cmd.index("--theta-sigma-scale") + 1] == "0.65"
    assert cmd[cmd.index("--spot-min-thresh-bps") + 1] == "2.4"
    assert cmd[cmd.index("--spot-sigma-mult") + 1] == "1.15"
    assert cmd[cmd.index("--spot-cooldown-ms") + 1] == "20"
    assert cmd[cmd.index("--taker-min-unpriced-impulse-c") + 1] == "2.5"
    assert cmd[cmd.index("--taker-max-spread-c") + 1] == "4"
    assert cmd[cmd.index("--sigma-bps") + 1] == f"{sig:g}"
    assert "--spot-impulse-delay-ms" not in cmd
    assert cmd[cmd.index("--shock-lock-file") + 1] == "/var/lib/doppel/sniper/shock-btc.lock"
    assert cmd[cmd.index("--shock-lock-cooldown-ms") + 1] == "10000"

    cmd15 = mod.build_exec_command(
        binary=Path("/opt/doppel-bin/doppel-core-exec"),
        mode="shadow",
        slug="cpc-btc-updown-15m-2026-11-30-1800z",
        preset=mod.PRESETS["btc-15m"],
        open_usd=95_000.0,
        end_s=1796062500,
        qty=12.0,
        max_run_ms=895_000,
        kill_file=Path("/tmp/KILL"),
        journal_path=Path("/tmp/j15.jsonl"),
        arming_receipt=None,
        pmus_signer_sock=None,
        pmus_market_signer_sock=None,
        sigma_bps=sig,
        max_cash_drift_usd=12.0,
        shock_lock_dir=Path("/var/lib/doppel/sniper"),
    )
    assert "--spot-trend-align" in cmd15
    assert "--enable-binance-lead" in cmd15
    assert "--enable-theta-sweep" in cmd15
    assert "--taker-exit-after-ms" not in cmd15
    assert cmd15[cmd15.index("--theta-max-tte-s") + 1] == "180"
    assert cmd15[cmd15.index("--theta-sigma-scale") + 1] == "0.65"
    assert cmd15[cmd15.index("--spot-lb-ms") + 1] == "800"
    assert cmd15[cmd15.index("--taker-min-unpriced-impulse-c") + 1] == "3"
    assert cmd15[cmd15.index("--max-cash-drift-usd") + 1] == "12"
    assert cmd15[cmd15.index("--spot-impulse-delay-ms") + 1] == "3"
    assert cmd15[cmd15.index("--shock-lock-file") + 1] == "/var/lib/doppel/sniper/shock-btc.lock"
    assert cmd15[cmd15.index("--shock-lock-cooldown-ms") + 1] == "10000"


def test_live_journal_pnl_and_telemetry_summary(tmp_path: Path):
    mod = _load_module()
    jpath = tmp_path / "win.jsonl"
    lines = [
        {
            "mode": "live",
            "method": "POST",
            "path": "/v1/orders",
            "sign_us": 12,
            "http_ms": 9.4,
            "body": {"intent": "ORDER_INTENT_BUY_LONG", "price": {"value": "0.48"}},
            "response": {"executions": [{"cumQuantity": "25", "lastShares": "25", "lastPx": {"value": "0.48"}}]},
        },
        {
            "mode": "live",
            "method": "POST",
            "path": "/v1/orders",
            "sign_us": 8,
            "http_ms": 11.2,
            "body": {"intent": "ORDER_INTENT_SELL_LONG", "price": {"value": "0.54"}},
            "response": {"executions": [{"cumQuantity": "25", "lastShares": "25", "lastPx": {"value": "0.54"}}]},
        },
    ]
    jpath.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    s = mod.summarize_window_journal(jpath)
    assert s["orders"] == 2
    assert s["fills"] == 2
    assert s["net_pos_up"] == 0.0
    # Gross = 25 * $0.06 = $1.50; fees = 0.30 * ($0.43 + $0.43) = $0.258 -> +$1.242
    assert abs(s["realized_pnl_usd"] - 1.242) < 1e-3
    assert s["sign_us_p50"] in (8, 12)
    assert s["http_ms_max"] == 11.2

    # Unclosed BUY_SHORT residual settling at binary expiry (both Down-win and Up-win).
    # PM US prices BUY_SHORT in YES-side USD (`0.52` YES == buying NO at `0.48`).
    short_j = tmp_path / "short.jsonl"
    short_j.write_text(
        json.dumps(
            {
                "mode": "live",
                "method": "POST",
                "path": "/v1/orders",
                "body": {"intent": "ORDER_INTENT_BUY_SHORT", "price": {"value": "0.52"}},
                "response": {"executions": [{"cumQuantity": "25", "lastShares": "25", "lastPx": {"value": "0.52"}}]},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    # Bought 25 No @ 48c (YES=52c, $12 cost, $0.129 rebated fee): Down wins -> +$13 - $0.129 = +$12.871; Up wins -> -$12 - $0.129 = -$12.129.
    s_win = mod.summarize_window_journal(short_j, ptb=100.0, settle=99.0)
    s_loss = mod.summarize_window_journal(short_j, ptb=100.0, settle=101.0)
    assert abs(s_win["realized_pnl_usd"] - 12.871) < 1e-3
    assert abs(s_loss["realized_pnl_usd"] - (-12.129)) < 1e-3


def test_supervisor_rolls_shadow_window_and_enforces_daily_stop(tmp_path: Path):
    mod = _load_module()
    fake_bin = tmp_path / "fake-core-exec"
    fake_bin.write_text(
        "#!/bin/sh\n"
        "J=''\n"
        "while [ $# -gt 0 ]; do\n"
        "  if [ \"$1\" = \"--journal\" ]; then J=\"$2\"; shift 2; else shift; fi\n"
        "done\n"
        "printf '%s\\n' '{\"mode\":\"shadow\",\"method\":\"POST\",\"path\":\"/v1/orders\",\"sign_us\":0,\"http_ms\":0.1}' >> \"$J\"\n"
        "exit 0\n",
        encoding="utf-8",
    )
    os.chmod(fake_bin, os.stat(fake_bin).st_mode | stat.S_IXUSR)

    state_dir = tmp_path / "state"
    kill_file = tmp_path / "KILL"
    now_box = [1796061602.0]  # 2s into a 300s window

    def fake_clock() -> float:
        return now_box[0]

    def fake_sleep(dt: float) -> None:
        now_box[0] += dt

    args = mod.parse_args(
        [
            "--preset",
            "btc-5m",
            "--mode",
            "shadow",
            "--qty",
            "25",
            "--binary",
            str(fake_bin),
            "--state-dir",
            str(state_dir),
            "--kill-file",
            str(kill_file),
            "--max-windows",
            "1",
        ]
    )
    rc = mod.run_supervisor(
        args,
        fetcher=lambda _a, _t: 95000.5,
        sigma_fetcher=lambda _p, _fb, _ts: 1.85,
        clock=fake_clock,
        sleeper=fake_sleep,
    )
    assert rc == 0
    assert not kill_file.exists()
    win_log = (state_dir / "btc-5m" / "windows.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(win_log) == 1
    row = json.loads(win_log[0])
    assert row["slug"] == "cpc-btc-updown-5m-2026-11-30-1800z"
    assert row["sigma_bps"] == 1.85
    assert row["orders"] == 1

    # Seed sibling stream losses so portfolio-wide UTC-day P&L (-25 + -40 = -65 <= -60) halts btc-5m too!
    utc_day = "20261130"
    (state_dir / "btc-5m" / f"ledger-{utc_day}.json").write_text(
        json.dumps({"utc_day": utc_day, "windows": 3, "realized_pnl_usd": -25.00}),
        encoding="utf-8",
    )
    (state_dir / "btc-15m").mkdir(parents=True, exist_ok=True)
    (state_dir / "btc-15m" / f"ledger-{utc_day}.json").write_text(
        json.dumps({"utc_day": utc_day, "windows": 2, "realized_pnl_usd": -40.00}),
        encoding="utf-8",
    )
    now_box[0] = 1796061902.0
    rc2 = mod.run_supervisor(
        args,
        fetcher=lambda _a, _t: 95000.5,
        sigma_fetcher=lambda _p, _fb, _ts: 1.85,
        clock=fake_clock,
        sleeper=fake_sleep,
    )
    assert rc2 == 10
    assert kill_file.exists()
