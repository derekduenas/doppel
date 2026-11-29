"""Tests for real-time APEX LiveTapeFeed & Shadow edge evaluators."""

from __future__ import annotations

from pathlib import Path

import orjson
import zstandard as zstd

from doppel.desk.console import ControlPlaneState
from doppel.desk.live_tape import LiveTapeFeed


def _write_zst_lines(path: Path, lines: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cctx = zstd.ZstdCompressor()
    raw = b"\n".join(orjson.dumps(rec) for rec in lines) + b"\n"
    path.write_bytes(cctx.compress(raw))


def test_live_tape_feed_parses_real_apex_formats_and_evaluates_edges(tmp_path: Path) -> None:
    tape = tmp_path / "tape"
    tape.mkdir()
    (tape / "status.json").write_bytes(
        orjson.dumps({
            "sources": {
                "pmus_books": {"connected": True, "last_msg_age_s": 0.3, "msgs": 1000, "errors": 0},
                "kalshi_books": {"connected": True, "last_msg_age_s": 0.8, "msgs": 500, "errors": 0},
                "ref_brti_live": {"connected": True, "last_msg_age_s": 1.0, "msgs": 200, "errors": 0},
            }
        })
    )
    _write_zst_lines(
        tape / "ref_brti_live" / "20261129" / "23.dtape.zst",
        [{"raw": orjson.dumps({"data": {"payload": [{"value": "95000.00", "time": 1795994400000}]}}).decode()}],
    )
    _write_zst_lines(
        tape / "pmus_books" / "20261129" / "23.dtape.zst",
        [{
            "raw": orjson.dumps({
                "marketData": {
                    "marketSlug": "cpc-btc-updown-5m-2026-11-29-2320z",
                    "bids": [{"px": {"value": "0.4500"}, "qty": "150.0"}],
                    "offers": [{"px": {"value": "0.4700"}, "qty": "150.0"}],
                }
            }).decode()
        }],
    )
    _write_zst_lines(
        tape / "kalshi_books" / "20261129" / "23.dtape.zst",
        [{
            "raw": orjson.dumps({
                "orderbook_fp": {
                    "yes_dollars": [["0.5600", "200.0"]],
                    "no_dollars": [["0.4200", "200.0"]],
                }
            }).decode()
        }],
    )

    state = ControlPlaneState(kill_file=tmp_path / "KILL", arm_secret=b"sec", demo_mode=False)
    # Fresh non-demo console must never fabricate latency or ARMED reconcile status.
    init_snap = state.snapshot()
    assert init_snap["reconcile_status"] == "UNVERIFIED"
    assert init_snap["telemetry"]["latency_hist"]["p99_ns"] is None

    feed = LiveTapeFeed(state=state, tape_dir=tape)
    feed.poll()

    snap = state.snapshot()
    assert snap["recorders"]["pmus_books"]["connected"] is True
    assert snap["telemetry"]["market"]["brti_usd"] == 95000.0
    assert snap["telemetry"]["market"]["pmus_bid_c"] == 45.0
    assert snap["telemetry"]["market"]["pmus_ask_c"] == 47.0
    assert len(snap["telemetry"]["open_orders"]) >= 1
    fills_after_1 = snap["telemetry"]["pnl_summary"]["total_fills"]
    assert fills_after_1 >= 1
    # S6 arb must never credit phantom realized P&L without a crossing fill & settlement.
    assert snap["telemetry"]["pnl_summary"]["realized_usd"] == 0.0

    # Three repeated polls of unchanged files must be strict no-ops (zero fabricated fills or P&L).
    for _ in range(3):
        feed.poll()
    snap_repeat = state.snapshot()
    assert snap_repeat["telemetry"]["pnl_summary"]["total_fills"] == fills_after_1
    assert snap_repeat["telemetry"]["pnl_summary"]["realized_usd"] == 0.0
    names = {r["name"] for r in snap_repeat["ladder"]}
    assert "v4-worldclass-maker" in names
    assert "v4-predator-sweep-reload" in names
    assert "v4-endgame-brti-3x" in names
    assert "v4-donor-ratchet" in names
    assert "v4-s6-kalshi-arb" in names
