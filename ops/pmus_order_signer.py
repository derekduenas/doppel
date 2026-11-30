#!/usr/bin/env python3
"""Host-isolated Polymarket US REST order signer daemon for DOPPEL live execution.

Listens on a root/group-restricted Unix domain socket (/run/pmus-riskd-order-signer/orders.sock)
and signs ONLY allowlisted PM US trading & reconciliation REST endpoints:
  - POST /v1/orders
  - POST /v1/orders/open/cancel
  - GET  /v1/portfolio/positions
  - GET  /v1/account/balances

Protocol (matches crates/doppel-core/src/auth_feeds.rs::fetch_pmus_rest_headers):
  Request:  sign-rest\t<METHOD>\t<PATH>\n
  Response: <access_key>\t<ts_ms>\t<base64_ed25519_sig>\n

Credential format (loaded via systemd LoadCredential -> $CREDENTIALS_DIRECTORY/pmus-trading-key):
  JSON object: {"access_key": "...", "private_key_b64": "..."} (32-byte raw or 64-byte Ed25519 key in base64)
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import stat
import sys
import time
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ALLOWLIST: frozenset[tuple[str, str]] = frozenset({
    ("POST", "/v1/orders"),
    ("POST", "/v1/orders/open/cancel"),
    ("GET", "/v1/portfolio/positions"),
    ("GET", "/v1/account/balances"),
})


def load_credential(cred_path: Path) -> tuple[str, Ed25519PrivateKey]:
    doc = json.loads(cred_path.read_text(encoding="utf-8"))
    access_key = str(doc.get("access_key") or doc.get("key_id") or "").strip()
    priv_b64 = str(doc.get("private_key_b64") or doc.get("secret_key") or "").strip()
    if not priv_b64:
        raise ValueError("credential JSON must contain private_key_b64 (or secret_key)")
    raw = base64.b64decode(priv_b64)
    if len(raw) == 64:
        raw = raw[:32]
    if len(raw) != 32:
        raise ValueError("Ed25519 private key must decode to 32 (or 64) bytes")
    if not access_key or not access_key.isascii():
        raise ValueError("access_key must be non-empty ASCII")
    return access_key, Ed25519PrivateKey.from_private_bytes(raw)


def sign_request_line(line: bytes, access_key: str, key: Ed25519PrivateKey, now_ms: int | None = None) -> bytes | None:
    if not line.endswith(b"\n"):
        return None
    parts = line[:-1].rstrip(b"\r").split(b"\t")
    if len(parts) != 3 or parts[0] != b"sign-rest":
        return None
    try:
        method = parts[1].decode("ascii")
        path = parts[2].decode("ascii")
    except UnicodeDecodeError:
        return None
    if (method, path) not in ALLOWLIST:
        return None
    ts_ms = str(int(time.time() * 1000) if now_ms is None else now_ms)
    msg = f"{ts_ms}{method}{path}".encode("ascii")
    sig_b64 = base64.b64encode(key.sign(msg)).decode("ascii")
    return f"{access_key}\t{ts_ms}\t{sig_b64}\n".encode("ascii")


def serve(sock_path: Path, access_key: str, key: Ed25519PrivateKey) -> None:
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    if sock_path.exists():
        sock_path.unlink()
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    os.chmod(sock_path, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IWGRP)
    srv.listen(32)
    while True:
        conn, _ = srv.accept()
        with conn:
            conn.settimeout(1.0)
            try:
                data = conn.recv(512)
                reply = sign_request_line(data, access_key, key)
                if reply is not None:
                    conn.sendall(reply)
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="DOPPEL host-isolated PM US REST order signer")
    ap.add_argument("--socket", type=Path, default=Path("/run/pmus-riskd-order-signer/orders.sock"))
    ap.add_argument("--credential", type=Path, help="Path to JSON credential (default: $CREDENTIALS_DIRECTORY/pmus-trading-key)")
    args = ap.parse_args(argv)
    cred_path = args.credential
    if cred_path is None:
        cdir = os.environ.get("CREDENTIALS_DIRECTORY")
        if not cdir:
            print("refused: CREDENTIALS_DIRECTORY not set and --credential omitted", file=sys.stderr)
            return 2
        cred_path = Path(cdir) / "pmus-retail-trading-key"
        if not cred_path.exists():
            cred_path = Path(cdir) / "pmus-trading-key"
    access_key, key = load_credential(cred_path)
    serve(args.socket, access_key, key)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
