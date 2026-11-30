#!/usr/bin/env python3
"""Offline Ed25519 keygen & signing utility for DOPPEL riskd arming receipts.

Usage:
  python ops/sign_arming_receipt.py keygen --out-dir /path/to/offline-keys
  python ops/sign_arming_receipt.py sign --key /path/to/owner-arming.key \
      --venues pmus --ttl-hours 24 --max-capital-usd 250 --out /tmp/canary.json
  python ops/sign_arming_receipt.py verify --pub /path/to/owner-arming.pub --receipt /tmp/canary.json
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import time
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

SCHEMA = "doppel.riskd-arming/v1"
VALID_VENUES = ("pmus", "kalshi")


def cmd_keygen(out_dir: Path) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    key_path = out_dir / "owner-arming.key"
    pub_path = out_dir / "owner-arming.pub"
    if key_path.exists() or pub_path.exists():
        print(f"refused: key files already exist in {out_dir}", file=sys.stderr)
        return 2
    priv = Ed25519PrivateKey.generate()
    raw_priv = priv.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    raw_pub = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    key_path.write_text(raw_priv.hex() + "\n", encoding="ascii")
    os.chmod(key_path, stat.S_IRUSR | stat.S_IWUSR)
    pub_path.write_text(raw_pub.hex() + "\n", encoding="ascii")
    print(f"wrote offline private key: {key_path} (mode 0600)")
    print(f"wrote public key (deploy to /etc/doppel/riskd/owner-arming.pub): {pub_path}")
    return 0


def cmd_sign(key_path: Path, venues: list[str], ttl_hours: float, max_capital_usd: float, out_path: Path) -> int:
    if not venues or any(v not in VALID_VENUES for v in venues):
        print(f"refused: venues must be non-empty subset of {VALID_VENUES}", file=sys.stderr)
        return 2
    if ttl_hours <= 0 or ttl_hours > 168:
        print("refused: --ttl-hours must be in (0, 168]", file=sys.stderr)
        return 2
    if max_capital_usd <= 0:
        print("refused: --max-capital-usd must be positive", file=sys.stderr)
        return 2
    raw_priv = bytes.fromhex(key_path.read_text(encoding="ascii").strip())
    if len(raw_priv) != 32:
        print("refused: private key must be 32 raw bytes (64 hex chars)", file=sys.stderr)
        return 2
    priv = Ed25519PrivateKey.from_private_bytes(raw_priv)
    now_ns = time.time_ns()
    doc = {
        "schema": SCHEMA,
        "issued_ns": now_ns,
        "not_after_ns": now_ns + int(ttl_hours * 3600 * 1_000_000_000),
        "venues": sorted(set(venues)),
        "max_capital_usd": round(max_capital_usd, 2),
    }
    payload = (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    sig = priv.sign(payload)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(payload)
    sig_path = Path(f"{out_path}.sig")
    sig_path.write_text(sig.hex() + "\n", encoding="ascii")
    print(f"signed receipt: {out_path} (+ {sig_path})")
    return 0


def cmd_verify(pub_path: Path, receipt_path: Path) -> int:
    raw_pub = bytes.fromhex(pub_path.read_text(encoding="ascii").strip())
    pub = Ed25519PublicKey.from_public_bytes(raw_pub)
    payload = receipt_path.read_bytes()
    sig = bytes.fromhex(Path(f"{receipt_path}.sig").read_text(encoding="ascii").strip())
    pub.verify(sig, payload)
    doc = json.loads(payload)
    if doc.get("schema") != SCHEMA:
        print(f"FAIL: wrong schema {doc.get('schema')!r}", file=sys.stderr)
        return 2
    if int(doc.get("not_after_ns", 0)) <= time.time_ns():
        print("FAIL: receipt expired", file=sys.stderr)
        return 2
    print(f"OK: valid receipt for venues={doc['venues']} max_capital_usd=${doc.get('max_capital_usd')}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="DOPPEL Ed25519 riskd arming receipt tool")
    sub = ap.add_subparsers(dest="cmd", required=True)

    kg = sub.add_parser("keygen", help="Generate offline Ed25519 owner arming keypair")
    kg.add_argument("--out-dir", type=Path, required=True)

    sg = sub.add_parser("sign", help="Sign a time-bounded arming receipt")
    sg.add_argument("--key", type=Path, required=True)
    sg.add_argument("--venues", nargs="+", required=True, choices=VALID_VENUES)
    sg.add_argument("--ttl-hours", type=float, default=24.0)
    sg.add_argument("--max-capital-usd", type=float, default=250.0)
    sg.add_argument("--out", type=Path, required=True)

    vf = sub.add_parser("verify", help="Verify an arming receipt + .sig against public key")
    vf.add_argument("--pub", type=Path, required=True)
    vf.add_argument("--receipt", type=Path, required=True)

    args = ap.parse_args(argv)
    if args.cmd == "keygen":
        return cmd_keygen(args.out_dir)
    if args.cmd == "sign":
        return cmd_sign(args.key, args.venues, args.ttl_hours, args.max_capital_usd, args.out)
    return cmd_verify(args.pub, args.receipt)


if __name__ == "__main__":
    raise SystemExit(main())
