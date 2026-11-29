"""Tests for DOPPEL v4 Unified Control Plane & Command Center v2 (SSE + Granular Controls)."""

from __future__ import annotations

import hashlib
import hmac
import http.client
import threading
from pathlib import Path

import orjson

from doppel.desk.console import ControlPlaneState, make_console_server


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
