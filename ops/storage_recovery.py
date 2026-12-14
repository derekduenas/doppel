#!/usr/bin/env python3
"""Offline dry-run storage recovery planner for truncated manifests and tape retention.

Safety invariants:
1. NEVER mutates original manifests or deletes any tape segment.
2. Proposes a separate reconstructed manifest and quarantines corrupt tail bytes
   with exact lossless byte-for-byte rollback verification.
3. Verifies native seals, hourly receipts, and exact remote SHA-256 byte hashes
   by (stream, hour). Size-only audits are explicitly rejected as proof.
4. Excludes active/unclosed hours, protected days, retention windows, and any
   file with seal/receipt/remote mismatches.
5. Reports ONLY cryptographically proven recoverable bytes separately from
   unknowns/held bytes.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import stat
from typing import Callable, Optional

if __package__:
    from . import cold_tape as cold
else:
    import cold_tape as cold

RECOVERY_SCHEMA = "doppel.storage-recovery-plan/v1"


@dataclass(frozen=True)
class RemoteCheckResult:
    """Exact remote verification outcome for a single segment."""

    verified_sha256: bool
    reason: str
    remote_key: str
    remote_bytes: Optional[int] = None
    remote_sha256: Optional[str] = None


RemoteVerifier = Callable[[str, str, int, str], RemoteCheckResult]


@dataclass
class ManifestReconstruction:
    stream: str
    original_path: str
    original_bytes: int
    original_sha256: str
    valid_row_count: int
    corrupt_tail_bytes_len: int
    corrupt_tail_line_number: Optional[int]
    corrupt_tail_sha256: Optional[str]
    corrupt_middle_lines: list[int] = field(default_factory=list)
    last_valid_seq: int = 0
    reconstructed_path: Optional[str] = None
    reconstructed_sha256: Optional[str] = None
    quarantined_tail_path: Optional[str] = None
    lossless_byte_split_verified: bool = False
    rollback_verified: bool = False
    valid_rows: list[dict] = field(default_factory=list, repr=False)
    reconstructed_raw: bytes = field(default=b"", repr=False)
    corrupt_tail_raw: bytes = field(default=b"", repr=False)

    def to_report_dict(self) -> dict:
        return {
            "stream": self.stream,
            "original_path": self.original_path,
            "original_bytes": self.original_bytes,
            "original_sha256": self.original_sha256,
            "valid_row_count": self.valid_row_count,
            "corrupt_tail_bytes_len": self.corrupt_tail_bytes_len,
            "corrupt_tail_line_number": self.corrupt_tail_line_number,
            "corrupt_tail_sha256": self.corrupt_tail_sha256,
            "corrupt_middle_lines": self.corrupt_middle_lines,
            "last_valid_seq": self.last_valid_seq,
            "reconstructed_path": self.reconstructed_path,
            "reconstructed_sha256": self.reconstructed_sha256,
            "quarantined_tail_path": self.quarantined_tail_path,
            "lossless_byte_split_verified": self.lossless_byte_split_verified,
            "rollback_verified": self.rollback_verified,
        }


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def sha256_file(path: Path) -> tuple[int, str]:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            total += len(chunk)
            h.update(chunk)
    return total, h.hexdigest()


def load_protected_days(root: Path, extra_protected_days: Optional[set[str]] = None) -> set[str]:
    days: set[str] = set(extra_protected_days or ())
    protect_file = root / "janitor-protect.txt"
    if protect_file.is_symlink() or (protect_file.exists() and not protect_file.is_file()):
        raise ValueError("invalid protected-day register")
    if protect_file.is_file():
        for raw_line in protect_file.read_text(encoding="utf-8").splitlines():
            token = raw_line.strip()
            if token and not token.startswith("#"):
                if len(token) != 8 or not token.isascii() or not token.isdigit():
                    raise ValueError("malformed protected day")
                datetime.strptime(token, "%Y%m%d")
                days.add(token)
    return days


def reconstruct_stream_manifest(
    stream: str,
    manifest_path: Path,
    *,
    stage_dir: Optional[Path] = None,
) -> ManifestReconstruction:
    """Analyze a stream manifest non-destructively and optionally stage separate artifacts.

    Never writes to `manifest_path`. Only valid JSON lines terminated by `\n`
    before the first corrupt line are accepted into the reconstructed manifest.
    If corruption occurs at the final line (truncated write under ENOSPC), the
    corrupt tail bytes are isolated separately and verified to concatenate back
    to the exact original manifest bytes. If corruption occurs in the middle of
    the file, `corrupt_middle_lines` is populated and the stream is failed closed.
    """
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError(f"manifest must be a regular non-symlink file: {manifest_path}")

    original_raw = manifest_path.read_bytes()
    orig_sha = sha256_bytes(original_raw)

    lines = original_raw.splitlines(keepends=True)
    valid_rows: list[dict] = []
    valid_chunks: list[bytes] = []
    corrupt_tail_chunks: list[bytes] = []
    corrupt_tail_line_number: Optional[int] = None
    corrupt_middle_lines: list[int] = []
    last_seq = 0
    sequence_ok = True

    for idx, raw_line in enumerate(lines, start=1):
        is_last = idx == len(lines)
        stripped = raw_line.strip()
        if not stripped:
            if not corrupt_tail_chunks:
                valid_chunks.append(raw_line)
            else:
                corrupt_tail_chunks.append(raw_line)
            continue

        # A published JSONL row must be newline-terminated and valid JSON object.
        if not raw_line.endswith(b"\n"):
            if is_last:
                corrupt_tail_line_number = idx
                corrupt_tail_chunks.append(raw_line)
                continue
            corrupt_middle_lines.append(idx)
            corrupt_tail_chunks.append(raw_line)
            continue

        try:
            row = json.loads(raw_line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            if is_last and not corrupt_tail_chunks:
                corrupt_tail_line_number = idx
                corrupt_tail_chunks.append(raw_line)
            else:
                if corrupt_tail_line_number is None:
                    corrupt_tail_line_number = idx
                corrupt_middle_lines.append(idx)
                corrupt_tail_chunks.append(raw_line)
            continue

        if not isinstance(row, dict) or not isinstance(row.get("file"), str):
            if is_last and not corrupt_tail_chunks:
                corrupt_tail_line_number = idx
                corrupt_tail_chunks.append(raw_line)
            else:
                if corrupt_tail_line_number is None:
                    corrupt_tail_line_number = idx
                corrupt_middle_lines.append(idx)
                corrupt_tail_chunks.append(raw_line)
            continue

        if corrupt_tail_chunks:
            # Valid line appeared *after* a corrupt line -> middle corruption!
            corrupt_middle_lines.append(corrupt_tail_line_number or idx)
            corrupt_tail_chunks.append(raw_line)
            continue

        valid_rows.append(row)
        valid_chunks.append(raw_line)
        seq = row.get("last_seq")
        if type(seq) is not int or seq < last_seq:
            sequence_ok = False
        else:
            last_seq = seq

    reconstructed_raw = b"".join(valid_chunks)
    corrupt_tail_raw = b"".join(corrupt_tail_chunks)

    # Lossless byte-split proof: reconstructed + quarantined tail == original byte-for-byte.
    lossless_split = (reconstructed_raw + corrupt_tail_raw == original_raw) and (
        sha256_bytes(reconstructed_raw + corrupt_tail_raw) == orig_sha
    )

    reconstructed_path: Optional[str] = None
    quarantined_tail_path: Optional[str] = None
    reconstructed_sha = sha256_bytes(reconstructed_raw)
    corrupt_tail_sha = sha256_bytes(corrupt_tail_raw) if corrupt_tail_raw else None

    if stage_dir is not None and (corrupt_tail_raw or corrupt_middle_lines):
        if not stream or stream in {".", ".."} or Path(stream).name != stream:
            raise ValueError("invalid stream name")
        tape = manifest_path.resolve().parent.parent
        if tape == stage_dir.resolve() or tape in stage_dir.resolve().parents:
            raise ValueError("stage outside tape")
        stream_stage = stage_dir / stream
        # Never reuse a prior recovery, including a symlink or a stale partial run.
        stream_stage.mkdir(mode=0o700, parents=True, exist_ok=False)
        rec_file = stream_stage / "manifest.reconstructed.jsonl"
        tail_file = stream_stage / "manifest.corrupt_tail.bin"
        meta_file = stream_stage / "manifest.recovery.meta.json"
        if rec_file.resolve() == manifest_path.resolve():
            raise ValueError("staging directory must be separate from live manifest path")

        def new_file(dest, raw):
            with dest.open("xb") as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            if dest.read_bytes() != raw:
                raise ValueError("staged readback mismatch")

        new_file(rec_file, reconstructed_raw)
        new_file(tail_file, corrupt_tail_raw)
        new_file(
            meta_file,
            (
                json.dumps(
                    {
                        "schema": RECOVERY_SCHEMA,
                        "stream": stream,
                        "original_path": str(manifest_path),
                        "original_sha256": orig_sha,
                        "original_bytes": len(original_raw),
                        "reconstructed_sha256": reconstructed_sha,
                        "corrupt_tail_sha256": corrupt_tail_sha,
                        "corrupt_tail_line_number": corrupt_tail_line_number,
                        "corrupt_middle_lines": corrupt_middle_lines,
                    },
                    indent=2,
                    sort_keys=True,
                )
                + "\n"
            ).encode("utf-8"),
        )
        reconstructed_path = str(rec_file)
        quarantined_tail_path = str(tail_file)

    # Rollback check: confirm original manifest on disk is untouched and reassembly matches.
    after_size, after_sha = sha256_file(manifest_path)
    rollback_ok = (
        lossless_split
        and after_size == len(original_raw)
        and after_sha == orig_sha
        and sequence_ok
        and not corrupt_middle_lines
    )

    return ManifestReconstruction(
        stream=stream,
        original_path=str(manifest_path),
        original_bytes=len(original_raw),
        original_sha256=orig_sha,
        valid_row_count=len(valid_rows),
        corrupt_tail_bytes_len=len(corrupt_tail_raw),
        corrupt_tail_line_number=corrupt_tail_line_number,
        corrupt_tail_sha256=corrupt_tail_sha,
        corrupt_middle_lines=corrupt_middle_lines,
        last_valid_seq=last_seq,
        reconstructed_path=reconstructed_path,
        reconstructed_sha256=reconstructed_sha,
        quarantined_tail_path=quarantined_tail_path,
        lossless_byte_split_verified=lossless_split,
        rollback_verified=rollback_ok,
        valid_rows=valid_rows,
        reconstructed_raw=reconstructed_raw,
        corrupt_tail_raw=corrupt_tail_raw,
    )


def verify_rollback_and_restoration(
    original_manifest: Path,
    reconstructed_manifest: Path,
    quarantined_tail: Path,
    expected_original_sha256: str,
) -> dict:
    """Prove exact bit-for-bit restoration and rollback invariance."""
    orig_bytes = original_manifest.read_bytes()
    rec_bytes = reconstructed_manifest.read_bytes()
    tail_bytes = quarantined_tail.read_bytes()

    orig_sha = sha256_bytes(orig_bytes)
    reassembled = rec_bytes + tail_bytes
    reassembled_sha = sha256_bytes(reassembled)

    parsed_rows = 0
    prev_seq = -1
    monotonic_seq = True
    for raw_line in rec_bytes.splitlines():
        if not raw_line.strip():
            continue
        row = json.loads(raw_line.decode("utf-8"))
        parsed_rows += 1
        seq = row.get("last_seq")
        if type(seq) is not int or seq < 0:
            monotonic_seq = False
        else:
            if seq < prev_seq:
                monotonic_seq = False
            prev_seq = seq

    return {
        "original_intact": orig_sha == expected_original_sha256,
        "lossless_reassembly": (reassembled == orig_bytes) and (reassembled_sha == expected_original_sha256),
        "reconstructed_valid_jsonl": True,
        "reconstructed_rows": parsed_rows,
        "monotonic_last_seq": monotonic_seq,
        "rollback_restores_exact_sha256": reassembled_sha == orig_sha == expected_original_sha256,
    }


def _parse_segment_hour(day: str, filename: str) -> Optional[datetime]:
    if not filename.endswith(".dtape.zst"):
        return None
    try:
        return datetime.strptime(f"{day}/{filename}", "%Y%m%d/%H.dtape.zst").replace(tzinfo=UTC)
    except ValueError:
        return None


def _verify_hourly_receipt(
    root: Path,
    stream: str,
    day: str,
    hour_str: str,
    local_bytes: int,
    seal_sha: str,
    *,
    require_receipt: bool,
) -> tuple[bool, str, Optional[str]]:
    receipt_path = root / "receipts" / day / f"{hour_str}.json"
    if not receipt_path.is_file():
        if require_receipt:
            return False, "MISSING_RECEIPT", None
        return True, "RECEIPT_NOT_REQUIRED", None
    if receipt_path.is_symlink():
        return False, "SYMLINK_RECEIPT", None
    raw = receipt_path.read_bytes()
    receipt_sha = sha256_bytes(raw)
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False, "CORRUPT_RECEIPT_JSON", receipt_sha

    if not isinstance(doc, dict) or type(doc.get("schema_version")) is not int or doc["schema_version"] != 2:
        return False, "UNSUPPORTED_RECEIPT", receipt_sha
    if doc.get("day") != day or type(doc.get("hour")) is not int or doc["hour"] != int(hour_str):
        return False, "RECEIPT_HOUR_MISMATCH", receipt_sha

    streams_map = doc.get("streams")
    if isinstance(streams_map, dict) and stream in streams_map:
        att = streams_map[stream]
        if not isinstance(att, dict):
            return False, "MALFORMED_RECEIPT_ATTESTATION", receipt_sha
        if att.get("crc_ok") is not True:
            return False, "RECEIPT_CRC_NOT_OK", receipt_sha
        if att.get("bytes") != local_bytes:
            return False, "RECEIPT_BYTES_MISMATCH", receipt_sha
        if att.get("sha256") != seal_sha:
            return False, "RECEIPT_SHA256_MISMATCH", receipt_sha
        return True, "RECEIPT_VERIFIED", receipt_sha

    if require_receipt:
        return False, "STREAM_ABSENT_FROM_RECEIPT", receipt_sha
    return True, "RECEIPT_NO_STREAM_ENTRY", receipt_sha


def build_dry_run_recovery_plan(
    root: Path,
    *,
    storage_class: str,
    source_commit_sha: str,
    now_utc: datetime,
    retain_days: int,
    min_age_seconds: int = 7200,
    require_receipts: bool = True,
    policy_local_days: int = 4,
    extra_protected_days: Optional[set[str]] = None,
    stage_dir: Optional[Path] = None,
    remote_verifier: Optional[RemoteVerifier] = None,
) -> dict:
    """Produce a read-only dry-run recovery plan separating proven recoverable bytes from unknowns.

    NEVER deletes or modifies any file under `root`.
    If `remote_verifier` is None (offline without R2 readback), ZERO bytes are
    classified as proven recoverable; every candidate stays in `unknown_or_held`
    with reason `UNVERIFIED_REMOTE_SHA256`.
    """
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"tape root must be a real directory: {root}")
    if stage_dir is not None:
        if stage_dir.resolve() == root.resolve() or root.resolve() in stage_dir.resolve().parents:
            raise ValueError("stage_dir must be strictly outside tape root")

    closed_cutoff = now_utc.replace(minute=0, second=0, microsecond=0)
    if min(retain_days, policy_local_days, min_age_seconds) < 0:
        raise ValueError("negative retention")
    retain_cutoff = closed_cutoff - timedelta(days=max(4, retain_days, policy_local_days))
    min_age_seconds = max(min_age_seconds, 7200)
    mtime_cutoff_ns = int((now_utc - timedelta(seconds=min_age_seconds)).timestamp()) * 1_000_000_000
    protected = load_protected_days(root, extra_protected_days=extra_protected_days)

    manifest_reports: dict[str, dict] = {}
    seals_by_stream: dict[str, dict[str, list[dict]]] = {}
    corrupt_streams: set[str] = set()
    corrupt_middle_streams: set[str] = set()

    for child in sorted(root.iterdir()):
        if child.is_symlink() or not child.is_dir() or child.name == "receipts":
            continue
        mpath = child / "manifest.jsonl"
        if not mpath.is_file():
            continue
        rec = reconstruct_stream_manifest(child.name, mpath, stage_dir=stage_dir)
        manifest_reports[child.name] = rec.to_report_dict()
        if rec.corrupt_tail_bytes_len > 0:
            corrupt_streams.add(child.name)
        if rec.corrupt_middle_lines:
            corrupt_middle_streams.add(child.name)
        by_file: dict[str, list[dict]] = {}
        for row in rec.valid_rows:
            by_file.setdefault(row["file"], []).append(row)
        seals_by_stream[child.name] = by_file

    proven_recoverable_files: list[dict] = []
    unknown_or_held_files: list[dict] = []
    by_stream_hour: dict[str, dict] = {}
    proven_recoverable_bytes = 0
    unknown_or_held_bytes = 0
    reason_totals: dict[str, dict[str, int]] = {}

    def record_held(entry: dict, reason: str) -> None:
        nonlocal unknown_or_held_bytes
        entry["classification"] = "UNKNOWN_OR_HELD"
        entry["reason"] = reason
        unknown_or_held_files.append(entry)
        unknown_or_held_bytes += entry["bytes"]
        bucket = reason_totals.setdefault(reason, {"files": 0, "bytes": 0})
        bucket["files"] += 1
        bucket["bytes"] += entry["bytes"]
        by_stream_hour[entry["stream_hour"]] = {
            "classification": "UNKNOWN_OR_HELD",
            "reason": reason,
            "bytes": entry["bytes"],
        }

    for child in sorted(root.iterdir()):
        if child.is_symlink() or not child.is_dir() or child.name == "receipts":
            continue
        stream = child.name
        for day_dir in sorted(child.iterdir()):
            if day_dir.is_symlink() or not day_dir.is_dir():
                continue
            day = day_dir.name
            for seg in sorted(day_dir.iterdir()):
                if not seg.name.endswith(".dtape.zst"):
                    continue
                st = seg.lstat()
                rel = f"{stream}/{day}/{seg.name}"
                hour_str = seg.name[:2]
                stream_hour = f"{stream}/{day}/{hour_str}"
                entry: dict = {
                    "path": rel,
                    "stream": stream,
                    "day": day,
                    "hour": hour_str,
                    "stream_hour": stream_hour,
                    "bytes": st.st_size,
                    "mtime_ns": st.st_mtime_ns,
                }

                if not stat.S_ISREG(st.st_mode):
                    record_held(entry, "NON_REGULAR_OR_SYMLINK")
                    continue

                seg_dt = _parse_segment_hour(day, seg.name)
                if seg_dt is None:
                    record_held(entry, "UNPARSEABLE_SEGMENT_HOUR")
                    continue

                # 1. Exclude active / unclosed / too-recent segments.
                if seg_dt >= closed_cutoff or st.st_mtime_ns > mtime_cutoff_ns:
                    record_held(entry, "ACTIVE_OR_UNCLOSED")
                    continue

                # 2. Exclude explicitly protected days (including blind-period / janitor-protect.txt).
                if day in protected:
                    record_held(entry, "PROTECTED_DAY")
                    continue

                # 3. Respect policy hold when local_days == 0 (owner-only pruning class like tape-lead).
                if policy_local_days == 0:
                    record_held(entry, "POLICY_HOLD_LOCAL_DAYS_ZERO")
                    continue

                # 4. Exclude segments inside the active local retention window.
                if seg_dt >= retain_cutoff:
                    record_held(entry, "WITHIN_RETENTION_WINDOW")
                    continue

                # 5. Fail closed if the stream manifest had middle corruption.
                if stream in corrupt_middle_streams:
                    record_held(entry, "CORRUPT_MANIFEST_MIDDLE")
                    continue

                if stream in manifest_reports and not manifest_reports[stream]["rollback_verified"]:
                    record_held(entry, "UNVERIFIED_MANIFEST")
                    continue
                if remote_verifier is not None and (storage_class != "tape" or not require_receipts):
                    # This offline review handles the Python tape layout only.
                    record_held(entry, "INELIGIBLE_STORAGE_OR_RECEIPT_POLICY")
                    continue

                # 6. Verify native seal exists and matches exact local size + SHA-256.
                history = seals_by_stream.get(stream, {}).get(f"{day}/{seg.name}")
                if not history:
                    reason = (
                        "UNSEALED_AFTER_TRUNCATED_MANIFEST"
                        if stream in corrupt_streams
                        else "MISSING_NATIVE_SEAL"
                    )
                    record_held(entry, reason)
                    continue

                latest_seal = history[-1]
                if latest_seal.get("evidence_use") == "diagnostic_only":
                    record_held(entry, "DIAGNOSTIC_ONLY_SEGMENT")
                    continue

                seal_bytes = latest_seal.get("bytes")
                seal_sha = latest_seal.get("sha256")
                if (
                    type(seal_bytes) is not int
                    or not isinstance(seal_sha, str)
                    or not cold.SHA256.fullmatch(seal_sha)
                ):
                    record_held(entry, "MALFORMED_NATIVE_SEAL")
                    continue

                local_bytes, local_sha = sha256_file(seg)
                entry["local_sha256"] = local_sha
                entry["seal_sha256"] = seal_sha
                if local_bytes != seal_bytes or local_sha != seal_sha:
                    record_held(entry, "SEAL_MISMATCH")
                    continue

                # 7. Verify hourly receipt attestation.
                receipt_ok, receipt_reason, receipt_sha = _verify_hourly_receipt(
                    root, stream, day, hour_str, local_bytes, seal_sha, require_receipt=require_receipts
                )
                entry["receipt_status"] = receipt_reason
                entry["receipt_sha256"] = receipt_sha
                if not receipt_ok:
                    record_held(entry, receipt_reason)
                    continue

                # 8. Verify exact remote byte hash (size-only audit is NEVER sufficient).
                if remote_verifier is None:
                    record_held(entry, "UNVERIFIED_REMOTE_SHA256")
                    continue

                remote_res = remote_verifier(stream, f"{day}/{seg.name}", local_bytes, seal_sha)
                entry["remote_key"] = remote_res.remote_key
                entry["remote_reason"] = remote_res.reason
                entry["remote_sha256"] = remote_res.remote_sha256
                if (
                    not remote_res.verified_sha256
                    or remote_res.remote_bytes != local_bytes
                    or remote_res.remote_sha256 != seal_sha
                ):
                    record_held(entry, f"REMOTE_VERIFY_FAILED:{remote_res.reason}")
                    continue

                # 9. Confirm file did not mutate during hashing.
                st_after = seg.lstat()
                if (
                    st_after.st_ino != st.st_ino
                    or st_after.st_size != st.st_size
                    or st_after.st_mtime_ns != st.st_mtime_ns
                ):
                    record_held(entry, "CHANGED_DURING_VERIFICATION")
                    continue

                if not remote_res.remote_key or day in load_protected_days(root, extra_protected_days):
                    record_held(entry, "MISSING_KEY_OR_NEW_PROTECTION")
                    continue
                if sha256_file(child / "manifest.jsonl")[1] != manifest_reports[stream]["original_sha256"]:
                    record_held(entry, "CHANGED_MANIFEST")
                    continue
                ok, _, current_sha = _verify_hourly_receipt(
                    root, stream, day, hour_str, local_bytes, seal_sha, require_receipt=True
                )
                if not ok or current_sha != receipt_sha:
                    record_held(entry, "CHANGED_RECEIPT")
                    continue
                entry["classification"] = "PROVEN_RECOVERABLE"
                entry["reason"] = "VERIFIED_SEAL_RECEIPT_AND_REMOTE_SHA256"
                proven_recoverable_files.append(entry)
                proven_recoverable_bytes += local_bytes
                by_stream_hour[stream_hour] = {
                    "classification": "PROVEN_RECOVERABLE",
                    "reason": entry["reason"],
                    "bytes": local_bytes,
                    "sha256": seal_sha,
                    "remote_key": remote_res.remote_key,
                }

    if protected != load_protected_days(root, extra_protected_days=extra_protected_days):
        for item in proven_recoverable_files:
            record_held(item, "PROTECTION_REGISTER_CHANGED")
        proven_recoverable_files.clear()
        proven_recoverable_bytes = 0
    return {
        "schema": RECOVERY_SCHEMA,
        "dry_run": True,
        "original_files_preserved": True,
        "storage_class": storage_class,
        "source_commit_sha": source_commit_sha,
        "evaluated_at_utc": now_utc.isoformat(),
        "retain_days": retain_days,
        "policy_local_days": policy_local_days,
        "protected_days": sorted(protected),
        "manifests": manifest_reports,
        "corrupt_tail_streams": sorted(corrupt_streams),
        "corrupt_middle_streams": sorted(corrupt_middle_streams),
        "proven_recoverable_bytes": proven_recoverable_bytes,
        "proven_recoverable_file_count": len(proven_recoverable_files),
        "unknown_or_held_bytes": unknown_or_held_bytes,
        "unknown_or_held_file_count": len(unknown_or_held_files),
        "unknown_or_held_by_reason": reason_totals,
        "proven_recoverable_files": proven_recoverable_files,
        "unknown_or_held_files": unknown_or_held_files,
        "by_stream_hour": by_stream_hour,
        "owner_decision_required": True,
    }


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, required=True, help="tape root directory to inspect (read-only)")
    ap.add_argument("--storage-class", default="tape")
    ap.add_argument("--source-commit-sha", default="2d384b0")
    ap.add_argument("--retain-days", type=int, default=4)
    ap.add_argument("--policy-local-days", type=int, default=4)
    ap.add_argument("--min-age-seconds", type=int, default=7200)
    ap.add_argument("--no-require-receipts", action="store_true")
    ap.add_argument("--protect-day", action="append", default=[])
    ap.add_argument(
        "--stage-dir", type=Path, default=None, help="separate staging dir for reconstructed manifests"
    )
    args = ap.parse_args(argv)

    plan = build_dry_run_recovery_plan(
        args.root,
        storage_class=args.storage_class,
        source_commit_sha=args.source_commit_sha,
        now_utc=datetime.now(UTC),
        retain_days=args.retain_days,
        min_age_seconds=args.min_age_seconds,
        require_receipts=not args.no_require_receipts,
        policy_local_days=args.policy_local_days,
        extra_protected_days=set(args.protect_day),
        stage_dir=args.stage_dir,
        remote_verifier=None,  # Dry-run offline mode never claims unverified bytes recoverable.
    )
    print(json.dumps(plan, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
