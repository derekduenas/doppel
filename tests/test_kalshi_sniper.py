"""Tests for the Phase 1 Kalshi autonomous supervisor and host-isolated signer."""
from __future__ import annotations

import argparse
import base64
import datetime
import json
import subprocess
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

from ops import kalshi_order_signer as signer
from ops import run_kalshi_sniper as sniper


def _write_key_json(path: Path, key_id: str, priv_key) -> Path:
    pem = priv_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    path.write_text(json.dumps({"key_id": key_id, "private_key_pem": pem}), encoding="utf-8")
    return path


def test_kalshi_signer_ed25519_rsa_and_allowlist(tmp_path: Path) -> None:
    ed_priv = ed25519.Ed25519PrivateKey.generate()
    ed_path = _write_key_json(tmp_path / "ed.json", "kid-ed-1", ed_priv)
    key_id, loaded_ed = signer.load_credential(ed_path)
    assert key_id == "kid-ed-1"

    line = signer.sign_request_line(
        b"GET\t/trade-api/v2/cfbenchmarks/values?id=BRTI\n",
        key_id,
        loaded_ed,
        now_ms=1700000000123,
    )
    assert line is None  # missing "sign-rest" prefix

    signed = signer.sign_request_line(
        b"sign-rest\tGET\t/trade-api/v2/cfbenchmarks/values?id=BRTI\n",
        key_id,
        loaded_ed,
        now_ms=1700000000123,
    )
    assert signed is not None
    got_kid, got_ts, got_sig = signed.decode("ascii").strip().split("\t")
    assert got_kid == "kid-ed-1"
    assert got_ts == "1700000000123"
    ed_priv.public_key().verify(
        base64.b64decode(got_sig),
        b"1700000000123GET/trade-api/v2/cfbenchmarks/values",
    )

    ws_signed = signer.sign_request_line(
        b"sign-rest\tGET\t/trade-api/ws/v2\n",
        key_id,
        loaded_ed,
        now_ms=1700000000999,
    )
    assert ws_signed is not None

    # Disallowed paths must always be refused
    assert signer.sign_request_line(b"sign-rest\tPOST\t/trade-api/v2/portfolio/withdraw\n", key_id, loaded_ed) is None
    assert signer.sign_request_line(b"sign-rest\tPOST\t/trade-api/v2/portfolio/events/orders", key_id, loaded_ed) is None

    # RSA-PSS verification
    rsa_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_path = _write_key_json(tmp_path / "rsa.json", "kid-rsa-1", rsa_priv)
    r_kid, r_key = signer.load_credential(rsa_path)
    r_signed = signer.sign_request_line(
        b"sign-rest\tPOST\t/trade-api/v2/portfolio/events/orders\n",
        r_kid,
        r_key,
        now_ms=1700000001000,
    )
    assert r_signed is not None
    _, r_ts, r_sig = r_signed.decode("ascii").strip().split("\t")
    rsa_priv.public_key().verify(
        base64.b64decode(r_sig),
        f"{r_ts}POST/trade-api/v2/portfolio/events/orders".encode("ascii"),
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=hashes.SHA256().digest_size),
        hashes.SHA256(),
    )
    assert signer.sign_request_line(b"sign-rest\tGET\t/trade-api/v2/portfolio/orders?status=resting\n", r_kid, r_key, now_ms=1700000001001) is not None
    assert signer.sign_request_line(b"sign-rest\tGET\t/trade-api/v2/portfolio/events/orders?status=resting\n", r_kid, r_key, now_ms=1700000001002) is not None


def test_select_active_market_picks_earliest_causal_window() -> None:
    now = 1_700_000_100.0
    iso = lambda s: datetime.datetime.fromtimestamp(s, tz=datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    payload = {
        "markets": [
            {"ticker": "NOSTRIKE", "floor_strike": None, "open_time": iso(now - 60), "close_time": iso(now + 400)},
            {"ticker": "TOO_SOON", "floor_strike": 65000.0, "open_time": iso(now - 890), "close_time": iso(now + 4)},
            {"ticker": "FUTURE", "floor_strike": 65000.0, "open_time": iso(now + 60), "close_time": iso(now + 960)},
            {"ticker": "SECOND", "floor_strike": 65100.0, "open_time": iso(now - 10), "close_time": iso(now + 800)},
            {"ticker": "FIRST", "floor_strike": 65050.25, "open_time": iso(now - 60), "close_time": iso(now + 300)},
        ]
    }
    win = sniper.select_active_market(payload, now_s=now, min_remaining_s=8.0)
    assert win is not None
    assert win.ticker == "FIRST"
    assert win.floor_strike == 65050.25


def test_build_exec_command_and_live_mode_guards(tmp_path: Path) -> None:
    preset = sniper.KALSHI_PRESETS["kxbtc15m"]
    win = sniper.KalshiMarketWindow(ticker="KXBTC15M-26DEC02-B65000", floor_strike=65000.0, open_s=1000, close_s=1900)

    shadow_cmd = sniper.build_exec_command(
        binary=tmp_path / "doppel-core-exec",
        mode="shadow",
        window=win,
        preset=preset,
        qty=25.0,
        max_run_ms=50000,
        kill_file=tmp_path / "KILL",
        journal_path=tmp_path / "j.jsonl",
        sigma_bps=2.5,
    )
    assert "--venue" in shadow_cmd and shadow_cmd[shadow_cmd.index("--venue") + 1] == "kalshi"
    assert "--kalshi-twap-mode" in shadow_cmd
    assert "--enable-theta-sweep" in shadow_cmd
    assert "--enable-taker" not in shadow_cmd
    assert "--kalshi-dip-hunter" not in shadow_cmd
    assert "--perp-only-trigger" in shadow_cmd
    assert shadow_cmd[shadow_cmd.index("--taker-slippage-c") + 1] == "0"
    assert shadow_cmd[shadow_cmd.index("--theta-max-tte-s") + 1] == "58"
    assert shadow_cmd[shadow_cmd.index("--theta-min-entry-c") + 1] == "52"
    assert shadow_cmd[shadow_cmd.index("--theta-max-entry-c") + 1] == "92"
    assert shadow_cmd[shadow_cmd.index("--theta-min-edge-c") + 1] == "4.5"
    assert shadow_cmd[shadow_cmd.index("--theta-max-slip-c") + 1] == "0"
    assert shadow_cmd[shadow_cmd.index("--theta-sigma-scale") + 1] == "1"
    assert shadow_cmd[shadow_cmd.index("--brti-bias-bps") + 1] == "0"
    assert "--enable-synthetic-l2-brti" in shadow_cmd
    assert "--live-ws" in shadow_cmd
    assert shadow_cmd[shadow_cmd.index("--reconcile-interval-ms") + 1] == "11300"
    assert shadow_cmd[shadow_cmd.index("--reconcile-timeout-ms") + 1] == "45000"

    sol_preset = sniper.KALSHI_PRESETS["kxsol15m"]
    sol_win = sniper.KalshiMarketWindow(ticker="KXSOL15M-26DEC02-B72", floor_strike=72.5, open_s=1000, close_s=1900)
    sol_cmd = sniper.build_exec_command(
        binary=tmp_path / "doppel-core-exec",
        mode="shadow",
        window=sol_win,
        preset=sol_preset,
        qty=10.0,
        max_run_ms=50000,
        kill_file=tmp_path / "KILL",
        journal_path=tmp_path / "sol.jsonl",
        shock_lock_file=tmp_path / "shock.lock",
        shock_lock_cooldown_ms=15000,
    )
    assert sol_cmd[sol_cmd.index("--spot-product") + 1] == "SOL-USD"
    assert sol_cmd[sol_cmd.index("--reconcile-interval-ms") + 1] == "13700"
    assert sol_cmd[sol_cmd.index("--reconcile-timeout-ms") + 1] == "45000"
    assert "--enable-synthetic-l2-brti" not in sol_cmd
    assert sol_cmd[sol_cmd.index("--spot-impulse-delay-ms") + 1] == "25"
    assert sol_cmd[sol_cmd.index("--shock-lock-file") + 1] == str(tmp_path / "shock.lock")
    assert set(sniper.KALSHI_PRESETS.keys()) == {"kxbtc15m", "kxsol15m", "kxeth15m", "kxxrp15m"}

    with pytest.raises(ValueError):
        sniper.build_exec_command(
            binary=tmp_path / "bin",
            mode="live",
            window=win,
            preset=preset,
            qty=25.0,
            max_run_ms=5000,
            kill_file=tmp_path / "KILL",
            journal_path=tmp_path / "j.jsonl",
        )

    live_cmd = sniper.build_exec_command(
        binary=tmp_path / "bin",
        mode="live",
        window=win,
        preset=preset,
        qty=25.0,
        max_run_ms=5000,
        kill_file=tmp_path / "KILL",
        journal_path=tmp_path / "j.jsonl",
        arming_receipt=tmp_path / "arm.json",
        kalshi_signer_sock=tmp_path / "orders.sock",
    )
    assert "--arming" in live_cmd
    assert "--kalshi-signer-sock" in live_cmd


def test_summarize_kalshi_journal_shadow_and_live_settlement(tmp_path: Path) -> None:
    shadow_journal = tmp_path / "shadow.jsonl"
    shadow_journal.write_text(
        "\n".join([
            json.dumps({
                "mode": "shadow",
                "method": "POST",
                "path": "/trade-api/v2/portfolio/events/orders",
                "body": {"side": "bid", "count": 10, "price": "0.6000"},
            }),
            json.dumps({
                "mode": "shadow",
                "method": "POST",
                "path": "/trade-api/v2/portfolio/events/orders",
                "body": {"side": "ask", "count": 4, "price": "0.7000"},
            }),
        ]) + "\n",
        encoding="utf-8",
    )
    # Buy 10 YES @ 0.60 => fee ceil(0.07*10*0.6*0.4) = ceil(0.168) = 0.17, cost = 6.17
    # Sell 4 YES (Buy 4 NO @ 0.30) => fee ceil(0.07*4*0.3*0.7) = ceil(0.0588) = 0.06, cost = 1.26
    # Total cash spent = 7.43, net_pos_yes = +6
    # If result == "yes": settle = 6.00 => pnl = -1.43
    yes_sum = sniper.summarize_kalshi_journal(shadow_journal, result="yes")
    assert yes_sum["orders"] == 2
    assert yes_sum["fills"] == 2
    assert yes_sum["net_pos_yes"] == 6.0
    assert yes_sum["fees_usd"] == 0.23
    assert yes_sum["realized_pnl_usd"] == -1.43

    live_journal = tmp_path / "live.jsonl"
    live_journal.write_text(
        json.dumps({
            "mode": "live",
            "http_ms": 14.2,
            "method": "POST",
            "path": "/trade-api/v2/portfolio/events/orders",
            "body": {"side": "ask", "count": 10, "price": "0.6800"},
            "response": {"order": {"fill_count": 10, "average_fill_price": "0.68", "average_fee_paid": "0.015"}},
        }) + "\n",
        encoding="utf-8",
    )
    no_sum = sniper.summarize_kalshi_journal(live_journal, result="no")
    # Bought 10 NO @ 0.32 + 0.15 fee = 3.35 cost, settles @ 1.00 = 10.00 => +6.65
    assert no_sum["net_pos_yes"] == -10.0
    assert no_sum["fees_usd"] == 0.15
    assert no_sum["realized_pnl_usd"] == 6.65
    assert no_sum["http_ms_p50"] == 14.2


def test_run_supervisor_lifecycle_and_daily_loss_kill_latch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now_s = 1_700_000_000.0
    win = sniper.KalshiMarketWindow(ticker="KXBTC15M-TEST-1", floor_strike=64000.0, open_s=int(now_s) - 60, close_s=int(now_s) + 300)

    def _fake_run(cmd, check=False):
        jpath = Path(cmd[cmd.index("--journal") + 1])
        # Emit a losing shadow trade: buy 25 YES @ 0.80 (cost 20.28) that settles NO => -20.28
        jpath.write_text(
            json.dumps({
                "mode": "shadow",
                "method": "POST",
                "path": "/trade-api/v2/portfolio/events/orders",
                "body": {"side": "bid", "count": 25, "price": "0.8000"},
            }) + "\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", _fake_run)

    kill_file = tmp_path / "KILL"
    state_dir = tmp_path / "state"
    args = argparse.Namespace(
        preset="kxbtc15m",
        mode="shadow",
        qty=25.0,
        daily_loss_stop_usd=15.0,
        max_cash_drift_usd=35.0,
        binary=str(tmp_path / "doppel-core-exec"),
        state_dir=str(state_dir),
        kill_file=str(kill_file),
        arming=None,
        kalshi_signer_sock=None,
        kalshi_cred_file=None,
        stop_before_end_s=3.0,
        settle_timeout_s=10.0,
        max_windows=2,
    )

    rc = sniper.run_supervisor(
        args,
        market_fetcher=lambda _s, _n, _r: win,
        result_fetcher=lambda _t: ("no", 63990.0),
        sigma_fetcher=lambda _p, _f, _fl, _ce, _b: 2.4,
        clock=lambda: now_s,
        sleeper=lambda _sec: None,
    )
    assert rc == 10
    assert kill_file.exists()
    assert "daily_loss_stop_hit" in kill_file.read_text(encoding="utf-8")

    # Live mode without --arming / signer must refuse immediately with exit 2
    args.mode = "live"
    rc_live = sniper.run_supervisor(args, clock=lambda: now_s, sleeper=lambda _sec: None)
    assert rc_live == 2


def test_unsettled_window_not_booked_as_loss_and_backfills_across_modes(tmp_path: Path) -> None:
    utc_day = "20261202"
    state_root = tmp_path / "state"
    btc_dir = state_root / "kxbtc15m"
    sol_dir = state_root / "kxsol15m"
    (btc_dir / "journals").mkdir(parents=True)
    (sol_dir / "journals").mkdir(parents=True)

    # Filled live YES buy @ 75c (cost $7.64): when settlement result is still None,
    # realized_pnl_usd MUST remain 0.0 (never -7.64!).
    ticker = "KXBTC15M-26DEC021315-15"
    jpath = btc_dir / "journals" / f"{ticker}.jsonl"
    jpath.write_text(
        json.dumps({
            "mode": "live",
            "http_ms": 11.4,
            "method": "POST",
            "path": "/trade-api/v2/portfolio/events/orders",
            "body": {"side": "bid", "count": "10.00", "price": "0.7500"},
            "response": {"order": {"fill_count": "10.00", "avg_fill_price": "0.7500", "taker_fees_dollars": "0.1400"}},
        }) + "\n",
        encoding="utf-8",
    )
    unsettled = sniper.summarize_kalshi_journal(jpath, result=None)
    assert unsettled["fills"] == 1
    assert unsettled["settled"] is False
    assert unsettled["realized_pnl_usd"] == 0.0
    assert unsettled["cash_delta_usd"] == -7.64

    # Historical shadow loss on the same UTC day must NOT pollute live account PnL.
    sniper.record_window_summary(btc_dir, utc_day, {
        "preset": "kxbtc15m",
        "ticker": "KXBTC15M-SHADOW",
        "mode": "shadow",
        "fills": 1,
        "result": "no",
        "realized_pnl_usd": -19.50,
    })
    unsettled.update({"preset": "kxbtc15m", "ticker": ticker, "mode": "live", "result": None, "expiration_value": None})
    sniper.record_window_summary(btc_dir, utc_day, unsettled)

    assert sniper.load_daily_pnl(btc_dir, utc_day, mode="live") == 0.0
    assert sniper.load_daily_pnl(btc_dir, utc_day, mode="shadow") == -19.50
    assert sniper.load_account_daily_pnl(state_root, utc_day, mode="live") == 0.0

    # Once Kalshi posts official settlement ("yes"), deferred backfill updates live PnL to +2.36.
    updated = sniper.reconcile_unsettled_windows(btc_dir, utc_day, lambda tk: ("yes", 60120.0) if tk == ticker else (None, None))
    assert updated == 1
    assert sniper.load_daily_pnl(btc_dir, utc_day, mode="live") == 2.36

    # Combined live loss across kxbtc15m + kxsol15m aggregates in load_account_daily_pnl.
    sniper.record_window_summary(sol_dir, utc_day, {
        "preset": "kxsol15m",
        "ticker": "KXSOL15M-LOSS",
        "mode": "live",
        "fills": 1,
        "result": "yes",
        "realized_pnl_usd": -23.0,
    })
    assert sniper.load_account_daily_pnl(state_root, utc_day, mode="live") == -20.64


def test_supervisor_sigterm_exits_cleanly_without_kill_latch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    import signal

    now_s = 1_700_000_000.0
    win = sniper.KalshiMarketWindow(ticker="KXBTC15M-SIG-1", floor_strike=64000.0, open_s=int(now_s) - 60, close_s=int(now_s) + 300)

    def _fake_sigterm_run(cmd, check=False):
        os.kill(os.getpid(), signal.SIGTERM)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", _fake_sigterm_run)
    prev_term = signal.getsignal(signal.SIGTERM)
    prev_int = signal.getsignal(signal.SIGINT)
    kill_file = tmp_path / "KILL"
    args = argparse.Namespace(
        preset="kxbtc15m",
        mode="shadow",
        qty=10.0,
        daily_loss_stop_usd=20.0,
        max_cash_drift_usd=35.0,
        binary=str(tmp_path / "doppel-core-exec"),
        state_dir=str(tmp_path / "state"),
        kill_file=str(kill_file),
        arming=None,
        kalshi_signer_sock=None,
        kalshi_cred_file=None,
        stop_before_end_s=3.0,
        settle_timeout_s=10.0,
        max_windows=0,
    )
    try:
        rc = sniper.run_supervisor(
            args,
            market_fetcher=lambda _s, _n, _r: win,
            result_fetcher=lambda _t: (None, None),
            sigma_fetcher=lambda _p, _f, _fl, _ce, _b: 2.2,
            clock=lambda: now_s,
            sleeper=lambda _sec: None,
        )
    finally:
        signal.signal(signal.SIGTERM, prev_term)
        signal.signal(signal.SIGINT, prev_int)

    assert rc == 0
    assert not kill_file.exists()
