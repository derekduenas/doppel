"""Unit tests for ops/pmus_order_signer.py allowlist and Ed25519 signing."""
from __future__ import annotations

import base64
import json
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from ops import pmus_order_signer as signer


def test_pmus_order_signer_allowlist_and_signature(tmp_path: Path) -> None:
    priv = Ed25519PrivateKey.generate()
    raw_priv = priv.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    cred = tmp_path / "cred.json"
    cred.write_text(json.dumps({
        "access_key": "pmus-key-1",
        "private_key_b64": base64.b64encode(raw_priv).decode("ascii"),
    }))
    ak, key = signer.load_credential(cred)
    assert ak == "pmus-key-1"

    # Allowlisted POST /v1/orders signs cleanly and verifies with public key.
    reply = signer.sign_request_line(b"sign-rest\tPOST\t/v1/orders\n", ak, key, now_ms=1796000400000)
    assert reply is not None
    parts = reply.decode("ascii").strip().split("\t")
    assert len(parts) == 3 and parts[0] == "pmus-key-1" and parts[1] == "1796000400000"
    sig = base64.b64decode(parts[2])
    priv.public_key().verify(sig, b"1796000400000POST/v1/orders")

    # Non-allowlisted path / method must be refused.
    assert signer.sign_request_line(b"sign-rest\tPOST\t/v1/withdraw\n", ak, key, now_ms=1) is None
    assert signer.sign_request_line(b"sign-rest\tDELETE\t/v1/orders\n", ak, key, now_ms=1) is None
    assert signer.sign_request_line(b"sign-market-ws\n", ak, key, now_ms=1) is None

    # Portal alias keys (`key_id` + `secret_key`) must also load cleanly.
    cred_alias = tmp_path / "cred_alias.json"
    cred_alias.write_text(json.dumps({
        "key_id": "pmus-key-2",
        "secret_key": base64.b64encode(raw_priv).decode("ascii"),
    }))
    ak2, _ = signer.load_credential(cred_alias)
    assert ak2 == "pmus-key-2"
