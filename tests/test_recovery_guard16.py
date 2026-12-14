"""Adversarial synthetic-only checks. Never access a bucket or a real tape."""

import hashlib
import json
import os
from datetime import datetime, UTC
import pytest
from ops import storage_recovery as rec


def create(root):
    d = root / "spot_a" / "20261001"
    d.mkdir(parents=True)
    f = d / "10.dtape.zst"
    f.write_bytes(b"fake")
    os.utime(f, (1, 1))
    digest = hashlib.sha256(f.read_bytes()).hexdigest()
    seal = {
        "file": "20261001/10.dtape.zst",
        "bytes": 4,
        "sha256": digest,
        "last_seq": 10,
    }
    m = d.parent / "manifest.jsonl"
    m.write_text(json.dumps(seal) + "\n")
    r = root / "receipts" / "20261001" / "10.json"
    r.parent.mkdir(parents=True)
    r.write_text(
        json.dumps(
            dict(
                schema_version=2,
                day="20261001",
                hour=10,
                streams={"spot_a": dict(bytes=4, crc_ok=True, sha256=digest)},
            )
        )
    )
    return r, m


def check(root, **kw):
    return rec.build_dry_run_recovery_plan(
        root,
        now_utc=datetime(2026, 10, 18, tzinfo=UTC),
        storage_class=kw.pop("storage_class", "tape"),
        source_commit_sha="synthetic",
        retain_days=kw.pop("retain_days", 4),
        remote_verifier=kw.pop(
            "remote_verifier",
            lambda s, k, n, h: rec.RemoteCheckResult(True, "EXACT_SHA256_MATCH", f"data/{s}/{k}/{h}", n, h),
        ),
        **kw,
    )


@pytest.mark.parametrize(
    "case",
    [
        "no_digest",
        "unknown_schema",
        "protection_change",
        "short_retention",
        "lead_default",
        "sequence_regression",
        "no_receipts",
    ],
)
def test_guard(tmp_path, case):
    root = tmp_path / "fixture"
    receipt, manifest = create(root)
    opt = {}
    doc = json.loads(receipt.read_bytes())
    if case == "no_digest":
        del doc["streams"]["spot_a"]["sha256"]
    if case == "unknown_schema":
        doc["schema_version"] = 3
    if case == "protection_change":

        def change(s, k, n, h):
            (root / "janitor-protect.txt").write_text("20261001\n")
            return rec.RemoteCheckResult(True, "EXACT_SHA256_MATCH", f"data/{s}/{k}/{h}", n, h)

        opt["remote_verifier"] = change
    if case == "short_retention":
        opt.update(retain_days=4, policy_local_days=25)
    if case == "lead_default":
        opt["storage_class"] = "tape-lead"
    if case == "sequence_regression":
        first = json.loads(manifest.read_bytes())
        first.update(file="20261001/09.dtape.zst", last_seq=20)
        manifest.write_text(json.dumps(first) + "\n" + manifest.read_text())
    if case == "no_receipts":
        opt["require_receipts"] = False
    receipt.write_text(json.dumps(doc))
    if case == "no_receipts":
        receipt.unlink()
    assert check(root, **opt)["proven_recoverable_bytes"] == 0


def test_stage_does_not_overwrite(tmp_path):
    _, m = create(tmp_path / "fixture")
    m.write_bytes(m.read_bytes() + b"{")
    stage = tmp_path / "stage"
    tail = stage / "spot_a" / "manifest.corrupt_tail.bin"
    tail.parent.mkdir(parents=True)
    tail.write_bytes(b"earlier evidence")
    try:
        rec.reconstruct_stream_manifest("spot_a", m, stage_dir=stage)
    except FileExistsError:
        pass
    assert tail.read_bytes() == b"earlier evidence"


@pytest.mark.parametrize("which", ["receipt", "manifest"])
def test_recheck_evidence_after_readback(tmp_path, which):
    root = tmp_path / "fixture"
    receipt, manifest = create(root)

    def mutate(s, k, n, h):
        (receipt if which == "receipt" else manifest).write_text("{}\n")
        return rec.RemoteCheckResult(True, "EXACT_SHA256_MATCH", f"data/{s}/{k}/{h}", n, h)

    assert check(root, remote_verifier=mutate)["proven_recoverable_bytes"] == 0


def test_recheck_protection_symlink(tmp_path):
    root = tmp_path / "fixture"
    create(root)
    (root / "janitor-protect.txt").symlink_to(tmp_path / "absent")
    with pytest.raises(ValueError, match="protected-day"):
        check(root)


def test_stage_alias_is_refused(tmp_path):
    root = tmp_path / "fixture"
    _, m = create(root)
    original = m.read_bytes() + b"{"
    m.write_bytes(original)
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "spot_a").symlink_to(m.parent, target_is_directory=True)
    with pytest.raises(FileExistsError):
        rec.reconstruct_stream_manifest("spot_a", m, stage_dir=stage)
    assert sorted(p.name for p in m.parent.iterdir()) == ["20261001", "manifest.jsonl"]
    assert m.read_bytes() == original
