"""Unit tests for ops/sign_arming_receipt.py Ed25519 keygen/sign/verify round-trip."""
from __future__ import annotations

import json
from pathlib import Path

from ops import sign_arming_receipt as arming


def test_arming_keygen_sign_verify_roundtrip(tmp_path: Path) -> None:
    keys_dir = tmp_path / "keys"
    assert arming.main(["keygen", "--out-dir", str(keys_dir)]) == 0
    key_path = keys_dir / "owner-arming.key"
    pub_path = keys_dir / "owner-arming.pub"
    assert len(key_path.read_text().strip()) == 64
    assert len(pub_path.read_text().strip()) == 64

    receipt = tmp_path / "canary.json"
    assert arming.main([
        "sign",
        "--key", str(key_path),
        "--venues", "pmus",
        "--ttl-hours", "24",
        "--max-capital-usd", "250",
        "--out", str(receipt),
    ]) == 0
    assert (tmp_path / "canary.json.sig").exists()
    assert len((tmp_path / "canary.json.sig").read_text().strip()) == 128
    assert arming.main(["verify", "--pub", str(pub_path), "--receipt", str(receipt)]) == 0

    # Tampered receipt must fail verification.
    doc = json.loads(receipt.read_text())
    doc["max_capital_usd"] = 999999.0
    receipt.write_text(json.dumps(doc))
    try:
        arming.main(["verify", "--pub", str(pub_path), "--receipt", str(receipt)])
        assert False, "tampered receipt should fail Ed25519 verification"
    except Exception:
        pass
