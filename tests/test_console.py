"""Tests for DOPPEL v4 Unified Control Plane & Command Center v2 (SSE + Granular Controls)."""

from __future__ import annotations

import hashlib
import hmac
import http.client
import threading
from pathlib import Path

import orjson

from doppel.desk.console import ControlPlaneState, JournalTailer, make_console_server


def test_console_command_center_sse_engine_toggles_hmac_arm_and_kill(tmp_path: Path) -> None:
    secret = b"owner-ed25519-test-secret"
    kill_file = tmp_path / "KILL"
    state = ControlPlaneState(
        kill_file=kill_file,
        arm_secret=secret,
        operator_cluster_count=12,
        donor_radar_count=5,
        meta_oracle_weights={"op_1": 0.6, "op_2": 0.4},
        ladder=[{"genome_id": "g1", "name": "g1", "mode": "MAKER", "venue": "PMUS", "horizons": "5m", "tier": "SHADOW", "watchdog": "UNARMED", "e_value": 24.5, "allocation_usd": 0.0, "owner_armed": False}],
    )
    server = make_console_server(state, host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)

        # Dashboard HTML renders cleanly.
        conn.request("GET", "/")
        resp = conn.getresponse()
        assert resp.status == 200
        assert b"DOPPEL v4" in resp.read()

        # Granular Engine A/B/C circuit-breaker toggle works.
        conn.request(
            "POST",
            "/api/engine/toggle",
            body=orjson.dumps({"engine": "engine_c", "enabled": True}),
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        assert resp.status == 200
        assert orjson.loads(resp.read())["state"]["engines"]["engine_c"] is True

        # Per-genome demote control works.
        conn.request(
            "POST",
            "/api/genome/action",
            body=orjson.dumps({"genome_id": "g1", "action": "demote"}),
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        assert resp.status == 200
        assert orjson.loads(resp.read())["state"]["ladder"][0]["tier"] == "DEMOTED"

        # Invalid arm token is rejected (403).
        conn.request(
            "POST",
            "/api/arm",
            body=orjson.dumps({"nonce": "n1", "token": "bad"}),
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        assert resp.status == 403
        resp.read()

        # Valid HMAC arm token arms the control plane.
        good_token = hmac.new(secret, b"ARM:n2", hashlib.sha256).hexdigest()
        conn.request(
            "POST",
            "/api/arm",
            body=orjson.dumps({"nonce": "n2", "token": good_token}),
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        assert resp.status == 200
        arm_doc = orjson.loads(resp.read())
        assert arm_doc["ok"] is True
        assert arm_doc["state"]["owner_armed"] is True

        # SSE /api/stream emits a valid event-stream frame immediately.
        sse_conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        sse_conn.request("GET", "/api/stream")
        sse_resp = sse_conn.getresponse()
        assert sse_resp.status == 200
        line = sse_resp.fp.readline()
        assert line.startswith(b"data: ")
        frame = orjson.loads(line[6:])
        assert frame["owner_armed"] is True
        sse_conn.close()

        # One-click KILL writes KILL latch file, disarms, and disables all engines.
        conn.request(
            "POST",
            "/api/kill",
            body=orjson.dumps({"reason": "drill"}),
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        assert resp.status == 200
        kill_doc = orjson.loads(resp.read())
        assert kill_doc["kill_active"] is True
        assert kill_doc["owner_armed"] is False
        assert not any(kill_doc["engines"].values())
        assert kill_file.exists()

        # Re-arming while KILL latch exists is forbidden (403).
        conn.request(
            "POST",
            "/api/arm",
            body=orjson.dumps({"nonce": "n2", "token": good_token}),
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        assert resp.status == 403
        resp.read()
        conn.close()
    finally:
        server.shutdown()
        server.server_close()


def test_journal_tailer_ingests_paper_and_shadow_jsonl_incrementally(tmp_path: Path) -> None:
    state = ControlPlaneState(kill_file=tmp_path / "KILL", arm_secret=b"sec", demo_mode=False)
    jdir = tmp_path / "journals"
    run_dir = jdir / "v4-predator"
    run_dir.mkdir(parents=True)
    paper_file = run_dir / "journal.jsonl"
    shadow_file = jdir / "shadow.jsonl"

    tailer = JournalTailer(state, jdir)
    assert tailer.poll() == 0

    # Write run + fill + settle records from doppel-paper.
    lines = [
        orjson.dumps({"k": "run", "genome": {"name": "v4-predator-sweep-reload-meta", "mode": "hybrid"}}),
        orjson.dumps({
            "k": "fill",
            "side": "buy",
            "price": 0.48,
            "qty": 25.0,
            "fee_usd": 0.13,
            "maker": False,
            "markout_2s_c": 2.4,
        }),
        orjson.dumps({"k": "settle", "slug": "btc-5m-1", "net_usd": 12.87, "fees_usd": 0.13}),
    ]
    paper_file.write_bytes(b"\n".join(lines) + b"\n")
    assert tailer.poll() == 3

    snap = state.snapshot()
    assert snap["demo_mode"] is False
    assert snap["telemetry"]["pnl_summary"]["total_net_usd"] == 12.87
    assert snap["telemetry"]["pnl_summary"]["total_fills"] == 1
    assert snap["telemetry"]["pnl_summary"]["win_rate_pct"] == 100.0
    assert len(snap["telemetry"]["recent_fills"]) == 1
    assert snap["telemetry"]["recent_fills"][0]["strategy"] == "v4-predator-sweep-reload-meta"
    assert snap["ladder"][0]["realized_pnl_usd"] == 12.87

    # Appending a shadow POST maker order with real PM US price dict & heartbeat (ignored) works.
    hb_rec = orjson.dumps({
        "mode": "shadow",
        "ts_ns": 123456780,
        "venue": "Pmus",
        "method": "POST",
        "path": "/v1/heartbeat",
        "body": {"ttlMs": 5000},
    })
    shadow_rec = orjson.dumps({
        "mode": "shadow",
        "ts_ns": 123456789,
        "venue": "Pmus",
        "method": "POST",
        "path": "/v1/orders",
        "body": {
            "clientOrderId": "dpl-1",
            "intent": "ORDER_INTENT_SELL_LONG",
            "price": {"value": "0.4700", "currency": "USD"},
            "quantity": 30,
            "postOnly": True,
        },
    })
    shadow_file.write_bytes(hb_rec + b"\n" + shadow_rec + b"\n")
    assert tailer.poll() == 2
    snap2 = state.snapshot()
    assert len(snap2["telemetry"]["open_orders"]) == 1
    assert snap2["telemetry"]["open_orders"][0]["order_id"] == "dpl-1"
    assert snap2["telemetry"]["open_orders"][0]["side"] == "SELL UP"
    assert snap2["telemetry"]["open_orders"][0]["price_c"] == 47.0
    assert snap2["recorders"]["doppel-core-exec"]["status"] == "SHADOW_LIVE"

    # Rotated doppel-paper journal-YYYYMMDD.jsonl with real px/fee/side="up" schema ingests cleanly.
    rot_file = run_dir / "journal-20261129.jsonl"
    rot_file.write_bytes(
        orjson.dumps({"k": "fill", "side": "up", "px": 0.52, "qty": 10.0, "fee": 0.05, "inv": 10.0}) + b"\n"
    )
    assert tailer.poll() == 1
    snap3 = state.snapshot()
    assert snap3["telemetry"]["recent_fills"][0]["side"] == "BUY UP"
    assert snap3["telemetry"]["recent_fills"][0]["price_c"] == 52.0
    assert snap3["telemetry"]["recent_fills"][0]["fee_usd"] == 0.05

    # Re-polling with no new bytes is a no-op.
    assert tailer.poll() == 0

