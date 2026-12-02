#!/usr/bin/env python3
"""Host-isolated Kalshi REST & WebSocket order signer daemon for DOPPEL live execution.

Listens on a root/group-restricted Unix domain socket (/run/kalshi-riskd-order-signer/orders.sock)
and signs ONLY allowlisted Kalshi V2 trading, reconciliation, BRTI, and market-data WS endpoints:
  - POST   /trade-api/v2/portfolio/events/orders
  - DELETE /trade-api/v2/portfolio/events/orders
  - GET    /trade-api/v2/portfolio/events/orders
  - GET    /trade-api/v2/portfolio/orders
  - GET    /trade-api/v2/portfolio/positions
  - GET    /trade-api/v2/portfolio/balance
  - GET    /trade-api/v2/cfbenchmarks/values
  - GET    /trade-api/ws/v2

Wire protocol (matches crates/doppel-core/src/auth_feeds.rs::fetch_kalshi_rest_headers):
  Request:  sign-rest\t<METHOD>\t<PATH>\n
  Response: <key_id>\t<ts_ms>\t<base64_sig>\n

Credential format (loaded via systemd LoadCredential -> $CREDENTIALS_DIRECTORY/kalshi-trading-key):
  JSON object: {"key_id": "...", "private_key_pem": "..."} (Ed25519 or RSA PKCS#8 / PKCS#1 PEM)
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

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

SigningPrivKey = ed25519.Ed25519PrivateKey | rsa.RSAPrivateKey

ALLOWLIST: frozenset[tuple[str, str]] = frozenset({
    ("POST", "/trade-api/v2/portfolio/events/orders"),
    ("DELETE", "/trade-api/v2/portfolio/events/orders"),
    ("GET", "/trade-api/v2/portfolio/events/orders"),
    ("GET", "/trade-api/v2/portfolio/orders"),
    ("GET", "/trade-api/v2/portfolio/positions"),
    ("GET", "/trade-api/v2/portfolio/balance"),
    ("GET", "/trade-api/v2/cfbenchmarks/values"),
    ("GET", "/trade-api/ws/v2"),
})


def load_credential(cred_path: Path) -> tuple[str, SigningPrivKey]:
    raw_text = cred_path.read_text(encoding="utf-8")
    try:
        doc = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError("kalshi credential file must be JSON {key_id, private_key_pem}") from exc
    key_id = str(doc.get("key_id") or doc.get("api_key_id") or "").strip()
    pem = str(doc.get("private_key_pem") or doc.get("private_key") or "").strip()
    if not key_id or not key_id.isascii():
        raise ValueError("key_id must be non-empty ASCII")
    if not pem:
        raise ValueError("private_key_pem is required")
    key = serialization.load_pem_private_key(pem.encode("utf-8"), password=None)
    if not isinstance(key, (ed25519.Ed25519PrivateKey, rsa.RSAPrivateKey)):
        raise ValueError("Kalshi key must be Ed25519 or RSA")
    return key_id, key


def sign_message(key: SigningPrivKey, msg: bytes) -> bytes:
    if isinstance(key, ed25519.Ed25519PrivateKey):
        return key.sign(msg)
    return key.sign(
        msg,
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=hashes.SHA256().digest_size),
        hashes.SHA256(),
    )


def sign_request_line(line: bytes, key_id: str, key: SigningPrivKey, now_ms: int | None = None) -> bytes | None:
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
    clean_path = path.split("?", 1)[0]
    if (method, clean_path) not in ALLOWLIST:
        return None
    ts_ms = str(int(time.time() * 1000) if now_ms is None else now_ms)
    msg = f"{ts_ms}{method}{clean_path}".encode("ascii")
    sig_b64 = base64.b64encode(sign_message(key, msg)).decode("ascii")
    return f"{key_id}\t{ts_ms}\t{sig_b64}\n".encode("ascii")


def serve(sock_path: Path, key_id: str, key: SigningPrivKey) -> None:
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
                reply = sign_request_line(data, key_id, key)
                if reply is not None:
                    conn.sendall(reply)
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="DOPPEL host-isolated Kalshi REST/WS signer")
    ap.add_argument("--socket", type=Path, default=Path("/run/kalshi-riskd-order-signer/orders.sock"))
    ap.add_argument("--credential", type=Path, help="Path to JSON credential (default: $CREDENTIALS_DIRECTORY/kalshi-trading-key)")
    args = ap.parse_args(argv)
    cred_path = args.credential
    if cred_path is None:
        cdir = os.environ.get("CREDENTIALS_DIRECTORY")
        if not cdir:
            print("refused: CREDENTIALS_DIRECTORY not set and --credential omitted", file=sys.stderr)
            return 2
        cred_path = Path(cdir) / "kalshi-trading-key"
    key_id, key = load_credential(cred_path)
    serve(args.socket, key_id, key)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
