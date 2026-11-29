"""DOPPEL v4 Unified Control Plane Daemon & Live Ops Console.

Lightweight zero-dependency HTTP server exposing:
- ``GET /``          : Real-time dark-mode Live Ops Console dashboard.
- ``GET /api/state`` : Live JSON telemetry (recorders, operator clusters, Donor Radar,
                       Meta-Oracle weights, Toxicity Shield vetoes, Capital Ladder P&L,
                       and 5s venue reconciliation status).
- ``POST /api/kill`` : Atomic one-click ``riskd`` KILL switch (writes ``KILL`` latch file
                       and disarms all genomes immediately).
- ``POST /api/arm``  : Authenticated owner cryptographic arming gate (HMAC-SHA256 verified;
                       refuses to arm while a ``KILL`` latch file exists).
"""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import orjson

SCHEMA = "doppel.control-plane/v1"


@dataclass
class ControlPlaneState:
    kill_file: Path
    arm_secret: bytes
    recorders: dict[str, dict[str, Any]] = field(default_factory=dict)
    reconcile_status: str = "ARMED"
    toxicity_regime: str = "Normal"
    toxicity_vpin: float = 0.0
    toxicity_veto_count: int = 0
    operator_cluster_count: int = 0
    donor_radar_count: int = 0
    upgrade_alerts: list[dict[str, Any]] = field(default_factory=list)
    meta_oracle_weights: dict[str, float] = field(default_factory=dict)
    ladder: list[dict[str, Any]] = field(default_factory=list)
    owner_armed: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def kill_active(self) -> bool:
        return self.kill_file.exists()

    def trigger_kill(self, reason: str = "console_manual_kill") -> dict[str, Any]:
        with self._lock:
            self.owner_armed = False
            self.reconcile_status = "KILLED_MANUAL"
            for row in self.ladder:
                row["owner_armed"] = False
            self.kill_file.parent.mkdir(parents=True, exist_ok=True)
            payload = orjson.dumps(
                {"reason": reason, "ts_ns": time.time_ns()}, option=orjson.OPT_SORT_KEYS
            ) + b"\n"
            tmp = self.kill_file.with_suffix(".tmp")
            tmp.write_bytes(payload)
            tmp.replace(self.kill_file)
            return self.snapshot_unlocked()

    def verify_arm_token(self, token_hex: str, nonce: str) -> bool:
        if not token_hex or not nonce:
            return False
        expected = hmac.new(
            self.arm_secret, f"ARM:{nonce}".encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected, token_hex.strip().lower())

    def arm(self, token_hex: str, nonce: str) -> tuple[bool, str, dict[str, Any]]:
        with self._lock:
            if self.kill_active():
                return False, "kill_latch_present", self.snapshot_unlocked()
            if not self.verify_arm_token(token_hex, nonce):
                return False, "invalid_arm_signature", self.snapshot_unlocked()
            self.owner_armed = True
            return True, "armed", self.snapshot_unlocked()

    def snapshot_unlocked(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "ts_ns": time.time_ns(),
            "kill_active": self.kill_active(),
            "owner_armed": self.owner_armed and not self.kill_active(),
            "reconcile_status": self.reconcile_status,
            "recorders": dict(self.recorders),
            "toxicity": {
                "regime": self.toxicity_regime,
                "vpin": round(self.toxicity_vpin, 4),
                "veto_count": self.toxicity_veto_count,
            },
            "intake": {
                "operator_clusters": self.operator_cluster_count,
                "donor_radar_count": self.donor_radar_count,
                "upgrade_alerts": list(self.upgrade_alerts[-20:]),
            },
            "meta_oracle_weights": dict(self.meta_oracle_weights),
            "ladder": list(self.ladder),
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self.snapshot_unlocked()


_DASHBOARD_HTML = b"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>DOPPEL v4 Live Ops Console</title>
<style>
  body { background:#0b0f14; color:#e6edf3; font-family:ui-monospace,SFMono-Regular,Menlo,monospace; margin:24px; }
  h1 { font-size:20px; margin:0 0 16px; color:#58a6ff; }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); gap:14px; }
  .card { background:#161b22; border:1px solid #30363d; border-radius:8px; padding:14px; }
  .card h2 { font-size:13px; text-transform:uppercase; color:#8b949e; margin:0 0 10px; }
  .pill { display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:700; }
  .ok { background:#1f6feb33; color:#58a6ff; }
  .warn { background:#d2992233; color:#e3b341; }
  .kill { background:#f8514933; color:#ff7b72; }
  button.killbtn { background:#da3633; color:#fff; border:none; padding:10px 16px; border-radius:6px; font-weight:700; cursor:pointer; }
  pre { margin:0; font-size:12px; white-space:pre-wrap; color:#c9d1d9; }
</style>
</head>
<body>
<h1>DOPPEL v4 &mdash; Frontier Intelligence &amp; Execution Console</h1>
<div style="margin-bottom:16px;">
  <button class="killbtn" onclick="triggerKill()">EMERGENCY riskd KILL</button>
  <span id="status-pill" class="pill warn" style="margin-left:12px;">LOADING</span>
</div>
<div class="grid">
  <div class="card"><h2>Toxicity Shield &amp; Reconcile</h2><pre id="tox"></pre></div>
  <div class="card"><h2>Intake &amp; Meta-Oracle</h2><pre id="intake"></pre></div>
  <div class="card"><h2>Capital Ladder &amp; Bandit</h2><pre id="ladder"></pre></div>
  <div class="card"><h2>Recorders</h2><pre id="rec"></pre></div>
</div>
<script>
async function refresh() {
  const r = await fetch('/api/state');
  const s = await r.json();
  const pill = document.getElementById('status-pill');
  pill.textContent = s.kill_active ? 'KILLED' : (s.owner_armed ? 'ARMED LIVE' : 'SHADOW / UNARMED');
  pill.className = 'pill ' + (s.kill_active ? 'kill' : (s.owner_armed ? 'ok' : 'warn'));
  document.getElementById('tox').textContent = JSON.stringify({reconcile: s.reconcile_status, ...s.toxicity}, null, 2);
  document.getElementById('intake').textContent = JSON.stringify({...s.intake, meta_oracle_weights: s.meta_oracle_weights}, null, 2);
  document.getElementById('ladder').textContent = JSON.stringify(s.ladder, null, 2);
  document.getElementById('rec').textContent = JSON.stringify(s.recorders, null, 2);
}
async function triggerKill() {
  await fetch('/api/kill', {method:'POST', body: JSON.stringify({reason:'console_button'})});
  await refresh();
}
refresh();
setInterval(refresh, 2000);
</script>
</body>
</html>
"""


def make_console_server(
    state: ControlPlaneState, host: str = "127.0.0.1", port: int = 8787
) -> ThreadingHTTPServer:
    """Create a bound ``ThreadingHTTPServer`` serving the DOPPEL v4 Live Ops Console."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, obj: dict[str, Any]) -> None:
            body = orjson.dumps(obj, option=orjson.OPT_SORT_KEYS)
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(_DASHBOARD_HTML)))
                self.end_headers()
                self.wfile.write(_DASHBOARD_HTML)
                return
            if self.path == "/api/state":
                self._send_json(HTTPStatus.OK, state.snapshot())
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(min(length, 65_536)) if length > 0 else b"{}"
            try:
                body = orjson.loads(raw) if raw else {}
            except orjson.JSONDecodeError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
                return
            if not isinstance(body, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "expected_object"})
                return

            if self.path == "/api/kill":
                reason = str(body.get("reason", "api_kill"))
                snap = state.trigger_kill(reason=reason)
                self._send_json(HTTPStatus.OK, snap)
                return
            if self.path == "/api/arm":
                ok, msg, snap = state.arm(
                    str(body.get("token", "")), str(body.get("nonce", ""))
                )
                code = HTTPStatus.OK if ok else HTTPStatus.FORBIDDEN
                self._send_json(code, {"ok": ok, "message": msg, "state": snap})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    return ThreadingHTTPServer((host, port), Handler)


def _load_arm_secret(secret_file: Path | None) -> bytes:
    import os

    if secret_file is not None and secret_file.exists():
        return secret_file.read_bytes().strip()
    cred_dir = os.environ.get("CREDENTIALS_DIRECTORY")
    if cred_dir:
        cred_path = Path(cred_dir) / "arm-secret"
        if cred_path.exists():
            return cred_path.read_bytes().strip()
    env_val = os.environ.get("DOPPEL_ARM_SECRET", "")
    if env_val:
        return env_val.encode("utf-8")
    raise RuntimeError(
        "arm secret missing: provide --arm-secret-file, CREDENTIALS_DIRECTORY/arm-secret, or DOPPEL_ARM_SECRET"
    )


def main(argv: list[str] | None = None) -> int:
    import argparse
    import signal

    parser = argparse.ArgumentParser(description="DOPPEL v4 Unified Control Plane & Live Ops Console")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--kill-file", type=Path, default=Path("/var/lib/doppel-console/KILL"))
    parser.add_argument("--arm-secret-file", type=Path, default=None)
    args = parser.parse_args(argv)

    secret = _load_arm_secret(args.arm_secret_file)
    state = ControlPlaneState(kill_file=args.kill_file, arm_secret=secret)
    server = make_console_server(state, host=args.host, port=args.port)

    def _stop(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
