"""Offline synthetic manifest-failure and storage-recovery tests (Sprint 16)."""

from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path

from ops.storage_recovery import (
    RemoteCheckResult,
    build_dry_run_recovery_plan,
    reconstruct_stream_manifest,
    sha256_bytes,
    verify_rollback_and_restoration,
)


def _write_seg(root: Path, stream: str, day: str, hour: int, payload: bytes, mtime: datetime) -> tuple[Path, int, str]:
    seg = root / stream / day / f"{hour:02d}.dtape.zst"
    seg.parent.mkdir(parents=True, exist_ok=True)
    seg.write_bytes(payload)
    ts = mtime.timestamp()
    os.utime(seg, (ts, ts))
    return seg, len(payload), sha256_bytes(payload)


def _write_receipt(root: Path, day: str, hour: int, streams: dict[str, dict]) -> Path:
    rpath = root / "receipts" / day / f"{hour:02d}.json"
    rpath.parent.mkdir(parents=True, exist_ok=True)
    doc = {"schema_version": 2, "day": day, "hour": hour, "streams": streams}
    rpath.write_text(json.dumps(doc, sort_keys=True) + "\n", encoding="utf-8")
    return rpath


def _manifest_line(day: str, hour: int, size: int, digest: str, last_seq: int, **extra) -> bytes:
    row = {"file": f"{day}/{hour:02d}.dtape.zst", "bytes": size, "sha256": digest, "last_seq": last_seq, **extra}
    return (json.dumps(row, separators=(",", ":")) + "\n").encode("utf-8")


def test_truncated_manifest_reconstruction_quarantine_and_lossless_rollback(tmp_path: Path):
    """Models the exact Apex rtds_a/manifest.jsonl ENOSPC mid-JSON line truncation."""
    tape_root = tmp_path / "tape"
    stage_dir = tmp_path / "recovery_stage"
    now = datetime(2026, 12, 14, 3, 0, tzinfo=UTC)

    old_t = now - timedelta(days=6)
    _, sz1, sha1 = _write_seg(tape_root, "rtds_a", "20261207", 22, b"seg-22-valid-bytes", old_t)
    _, sz2, sha2 = _write_seg(tape_root, "rtds_a", "20261207", 23, b"seg-23-valid-bytes", old_t)
    # Truncated segment from ENOSPC hour (20261208/11)
    _write_seg(tape_root, "rtds_a", "20261208", 11, b"partial-enospc", now - timedelta(days=5))

    mpath = tape_root / "rtds_a" / "manifest.jsonl"
    truncated_tail = (
        b'{"file":"20261208/11.dtape.zst","sha256":"e72d9ddf60ebc6d1296719865729850082d0608307cf1d829a820e8f03679daf","by'
    )
    orig_raw = _manifest_line("20261207", 22, sz1, sha1, 100) + _manifest_line("20261207", 23, sz2, sha2, 200) + truncated_tail
    mpath.write_bytes(orig_raw)
    orig_sha = sha256_bytes(orig_raw)

    rec = reconstruct_stream_manifest("rtds_a", mpath, stage_dir=stage_dir)

    # Original truncated manifest MUST remain completely untouched.
    assert mpath.read_bytes() == orig_raw
    assert sha256_bytes(mpath.read_bytes()) == orig_sha
    assert rec.valid_row_count == 2
    assert rec.corrupt_tail_line_number == 3
    assert rec.corrupt_tail_bytes_len == len(truncated_tail)
    assert rec.corrupt_middle_lines == []
    assert rec.last_valid_seq == 200
    assert rec.lossless_byte_split_verified is True
    assert rec.rollback_verified is True
    assert rec.reconstructed_path is not None
    assert rec.quarantined_tail_path is not None
    assert Path(rec.reconstructed_path) != mpath
    assert Path(rec.quarantined_tail_path).read_bytes() == truncated_tail

    rollback = verify_rollback_and_restoration(
        mpath, Path(rec.reconstructed_path), Path(rec.quarantined_tail_path), orig_sha
    )
    assert rollback["original_intact"] is True
    assert rollback["lossless_reassembly"] is True
    assert rollback["reconstructed_rows"] == 2
    assert rollback["monotonic_last_seq"] is True
    assert rollback["rollback_restores_exact_sha256"] is True


def test_corrupt_middle_line_fails_closed(tmp_path: Path):
    tape_root = tmp_path / "tape"
    stage_dir = tmp_path / "stage"
    now = datetime(2026, 12, 14, 3, 0, tzinfo=UTC)
    old_t = now - timedelta(days=7)

    _, sz1, sha1 = _write_seg(tape_root, "spot_coinbase", "20261206", 10, b"ok-10", old_t)
    _, sz2, sha2 = _write_seg(tape_root, "spot_coinbase", "20261206", 11, b"ok-11", old_t)
    _write_receipt(tape_root, "20261206", 10, {"spot_coinbase": {"crc_ok": True, "bytes": sz1, "sha256": sha1}})
    _write_receipt(tape_root, "20261206", 11, {"spot_coinbase": {"crc_ok": True, "bytes": sz2, "sha256": sha2}})

    mpath = tape_root / "spot_coinbase" / "manifest.jsonl"
    mpath.write_bytes(
        _manifest_line("20261206", 10, sz1, sha1, 10)
        + b"{corrupt middle line\n"
        + _manifest_line("20261206", 11, sz2, sha2, 20)
    )

    def all_verified(stream, rel, size, digest):
        return RemoteCheckResult(True, "OK", f"data/{stream}/{rel}/{digest}", size, digest)

    plan = build_dry_run_recovery_plan(
        tape_root,
        storage_class="tape",
        source_commit_sha="2d384b0",
        now_utc=now,
        retain_days=4,
        stage_dir=stage_dir,
        remote_verifier=all_verified,
    )
    assert plan["corrupt_middle_streams"] == ["spot_coinbase"]
    assert plan["proven_recoverable_bytes"] == 0
    assert plan["unknown_or_held_bytes"] == sz1 + sz2
    assert plan["unknown_or_held_by_reason"]["CORRUPT_MANIFEST_MIDDLE"]["files"] == 2


def test_dry_run_separates_proven_recoverable_from_unknowns_and_excludes_protected(tmp_path: Path):
    """End-to-end synthetic recovery matrix covering every exclusion and verification gate."""
    tape_root = tmp_path / "tape"
    stage_dir = tmp_path / "stage"
    now = datetime(2026, 12, 14, 3, 15, tzinfo=UTC)
    old_t = now - timedelta(days=7)

    # Protected blind/exam day via janitor-protect.txt
    tape_root.mkdir(parents=True)
    (tape_root / "janitor-protect.txt").write_text("20261205\n", encoding="utf-8")

    # 1. PROVEN RECOVERABLE: closed, old, sealed, receipt ok, remote SHA-256 ok
    seg_ok, sz_ok, sha_ok = _write_seg(tape_root, "rtds_a", "20261206", 10, b"A" * 1000, old_t)
    _write_receipt(tape_root, "20261206", 10, {"rtds_a": {"crc_ok": True, "bytes": sz_ok, "sha256": sha_ok}})

    # 2. PROTECTED DAY: even if verified remotely, MUST be excluded
    seg_prot, sz_prot, sha_prot = _write_seg(tape_root, "rtds_a", "20261205", 10, b"P" * 500, old_t)
    _write_receipt(tape_root, "20261205", 10, {"rtds_a": {"crc_ok": True, "bytes": sz_prot, "sha256": sha_prot}})

    # 3. WITHIN RETENTION WINDOW (< 4 days old)
    seg_ret, sz_ret, sha_ret = _write_seg(tape_root, "rtds_a", "20261212", 10, b"R" * 400, now - timedelta(days=1))
    _write_receipt(tape_root, "20261212", 10, {"rtds_a": {"crc_ok": True, "bytes": sz_ret, "sha256": sha_ret}})

    # 4. ACTIVE CURRENT HOUR
    seg_act, sz_act, sha_act = _write_seg(tape_root, "rtds_a", "20261214", 3, b"W" * 300, now)

    # 5. SEAL MISMATCH (20261208 ENOSPC corruption)
    seg_bad, sz_bad, sha_bad = _write_seg(tape_root, "rtds_a", "20261208", 4, b"CORRUPT-DATA", old_t)
    fake_seal_sha = hashlib.sha256(b"EXPECTED-DATA").hexdigest()
    _write_receipt(tape_root, "20261208", 4, {"rtds_a": {"crc_ok": True, "bytes": sz_bad, "sha256": fake_seal_sha}})

    # 6. RECEIPT MISSING
    seg_norec, sz_norec, sha_norec = _write_seg(tape_root, "rtds_a", "20261206", 11, b"N" * 200, old_t)

    # 7. SIZE-ONLY REMOTE MATCH (NO SHA-256 VERIFICATION -> MUST NOT BE RECOVERABLE)
    seg_sizeonly, sz_so, sha_so = _write_seg(tape_root, "rtds_a", "20261206", 12, b"S" * 250, old_t)
    _write_receipt(tape_root, "20261206", 12, {"rtds_a": {"crc_ok": True, "bytes": sz_so, "sha256": sha_so}})

    # 8. REMOTE SHA-256 MISMATCH
    seg_rmis, sz_rmis, sha_rmis = _write_seg(tape_root, "rtds_a", "20261206", 13, b"M" * 260, old_t)
    _write_receipt(tape_root, "20261206", 13, {"rtds_a": {"crc_ok": True, "bytes": sz_rmis, "sha256": sha_rmis}})

    # 9. UNSEALED AFTER TRUNCATED MANIFEST TAIL
    seg_unsealed, sz_uns, _ = _write_seg(tape_root, "rtds_a", "20261208", 11, b"U" * 150, old_t)

    manifest_path = tape_root / "rtds_a" / "manifest.jsonl"
    manifest_bytes = (
        _manifest_line("20261205", 10, sz_prot, sha_prot, 1)
        + _manifest_line("20261206", 10, sz_ok, sha_ok, 2)
        + _manifest_line("20261206", 11, sz_norec, sha_norec, 3)
        + _manifest_line("20261206", 12, sz_so, sha_so, 4)
        + _manifest_line("20261206", 13, sz_rmis, sha_rmis, 5)
        + _manifest_line("20261208", 4, sz_bad, fake_seal_sha, 6)
        + _manifest_line("20261212", 10, sz_ret, sha_ret, 7)
        + b'{"file":"20261208/11.dtape.zst","sha256":"truncated'
    )
    manifest_path.write_bytes(manifest_bytes)
    orig_manifest_sha = sha256_bytes(manifest_bytes)

    def mock_remote(stream: str, rel: str, expected_bytes: int, expected_sha: str) -> RemoteCheckResult:
        if rel == "20261206/10.dtape.zst":
            return RemoteCheckResult(True, "EXACT_SHA256_MATCH", f"data/{stream}/{rel}/{expected_sha}", expected_bytes, expected_sha)
        if rel == "20261206/12.dtape.zst":
            return RemoteCheckResult(False, "SIZE_ONLY_NOT_SUFFICIENT", f"data/{stream}/{rel}", expected_bytes, None)
        if rel == "20261206/13.dtape.zst":
            return RemoteCheckResult(True, "SHA256_MISMATCH", f"data/{stream}/{rel}", expected_bytes, "0" * 64)
        return RemoteCheckResult(False, "NOT_FOUND", f"data/{stream}/{rel}", None, None)

    plan = build_dry_run_recovery_plan(
        tape_root,
        storage_class="tape",
        source_commit_sha="2d384b0",
        now_utc=now,
        retain_days=4,
        policy_local_days=4,
        stage_dir=stage_dir,
        remote_verifier=mock_remote,
    )

    assert plan["dry_run"] is True
    assert plan["original_files_preserved"] is True
    # ONLY seg_ok (1000 bytes) is proven recoverable!
    assert plan["proven_recoverable_bytes"] == sz_ok
    assert plan["proven_recoverable_file_count"] == 1
    assert [f["path"] for f in plan["proven_recoverable_files"]] == ["rtds_a/20261206/10.dtape.zst"]

    expected_held_bytes = sz_prot + sz_ret + sz_act + sz_bad + sz_norec + sz_so + sz_rmis + sz_uns
    assert plan["unknown_or_held_bytes"] == expected_held_bytes
    assert plan["unknown_or_held_file_count"] == 8

    reasons = plan["unknown_or_held_by_reason"]
    assert reasons["PROTECTED_DAY"]["bytes"] == sz_prot
    assert reasons["WITHIN_RETENTION_WINDOW"]["bytes"] == sz_ret
    assert reasons["ACTIVE_OR_UNCLOSED"]["bytes"] == sz_act
    assert reasons["SEAL_MISMATCH"]["bytes"] == sz_bad
    assert reasons["MISSING_RECEIPT"]["bytes"] == sz_norec
    assert reasons["REMOTE_VERIFY_FAILED:SIZE_ONLY_NOT_SUFFICIENT"]["bytes"] == sz_so
    assert reasons["REMOTE_VERIFY_FAILED:SHA256_MISMATCH"]["bytes"] == sz_rmis
    assert reasons["UNSEALED_AFTER_TRUNCATED_MANIFEST"]["bytes"] == sz_uns

    # Verify ZERO files were deleted or mutated under tape_root!
    assert sha256_bytes(manifest_path.read_bytes()) == orig_manifest_sha
    for seg in [seg_ok, seg_prot, seg_ret, seg_act, seg_bad, seg_norec, seg_sizeonly, seg_rmis, seg_unsealed]:
        assert seg.is_file()


def test_offline_mode_and_policy_local_days_zero_report_zero_proven_recoverable(tmp_path: Path):
    """Without remote SHA-256 readback, or when local_days==0 (tape-lead), proven recoverable MUST be 0."""
    tape_root = tmp_path / "tape_lead"
    now = datetime(2026, 12, 14, 3, 15, tzinfo=UTC)
    old_t = now - timedelta(days=10)

    _, sz1, sha1 = _write_seg(tape_root, "spot_l2_coinbase", "20261201", 10, b"L" * 777, old_t)
    (tape_root / "spot_l2_coinbase" / "manifest.jsonl").write_bytes(_manifest_line("20261201", 10, sz1, sha1, 50))

    # Case A: tape-lead policy_local_days=0 -> held under POLICY_HOLD_LOCAL_DAYS_ZERO
    plan_lead = build_dry_run_recovery_plan(
        tape_root,
        storage_class="tape-lead",
        source_commit_sha="2d384b0",
        now_utc=now,
        retain_days=4,
        policy_local_days=0,
        require_receipts=False,
        remote_verifier=lambda s, r, b, h: RemoteCheckResult(True, "OK", "k", b, h),
    )
    assert plan_lead["proven_recoverable_bytes"] == 0
    assert plan_lead["unknown_or_held_bytes"] == sz1
    assert plan_lead["unknown_or_held_by_reason"]["POLICY_HOLD_LOCAL_DAYS_ZERO"]["files"] == 1

    # Case B: no remote_verifier -> held under UNVERIFIED_REMOTE_SHA256
    plan_offline = build_dry_run_recovery_plan(
        tape_root,
        storage_class="tape-lead",
        source_commit_sha="2d384b0",
        now_utc=now,
        retain_days=4,
        policy_local_days=4,
        require_receipts=False,
        remote_verifier=None,
    )
    assert plan_offline["proven_recoverable_bytes"] == 0
    assert plan_offline["unknown_or_held_bytes"] == sz1
    assert plan_offline["unknown_or_held_by_reason"]["UNVERIFIED_REMOTE_SHA256"]["files"] == 1
