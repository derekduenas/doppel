"""Tests for DOPPEL v4 Unified Control Plane & Live Ops Console."""

from __future__ import annotations

import hashlib
import hmac
import http.client
import threading
from pathlib import Path

import orjson

from doppel.desk.console import ControlPlaneState, make_console_server


def test_console_state_api_hmac_arm_and_atomic_kill_latch(tmp_path: Path) -> None:
    secret = b"owner-ed25519-test-secret"
    kill_file = tmp_path / "KILL"
    state = ControlPlaneState(
        kill_file=kill_file,
        arm_secret=secret,
        operator_cluster_count=12,
        donor_radar_count=5,
        meta_oracle_weights={"op_1": 0.6, "op_2": 0.4},
        ladder=[{"genome_id": "g1", "tier": "SHADOW", "e_value": 24.5, "owner_armed": False}],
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

        # One-click KILL writes KILL latch file and disarms permanently.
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
