# Apex Storage Emergency Assessment & Offline Dry-Run Recovery Plan (Sprint 16)

- **Branch:** `feat/neon-storage-recovery-16`
- **Base deployment source SHA:** `2d384b0` (`ops(storage): classify paper-archive/control, 4d tape retention, and fast-list R2 audit (#66)`)
- **Read-only host snapshot:** `2026-12-14T03:03:09Z` (hostname `APEX`, `165.227.88.64`)
- **Host mutations performed:** **NONE** (strictly read-only metadata/manifest checks; zero blind-tape content reads).

---

## 1. Deployed vs. Repo Parity Audit

Every active storage script on Apex matches `derekduenas/doppel` commit `2d384b0` byte-for-byte:

| Deployed Path | SHA-256 | Matches `2d384b0` (`origin/main`) | Notes |
|---|---|---|---|
| `/opt/doppel-storage/archive_tape.py` | `6f81d959...` | YES | Exact match |
| `/opt/doppel-storage/cold_tape.py` | `411b3a5c...` | YES | Exact match |
| `/opt/doppel-storage/doppel-cold-tape.sh` | `6a00e220...` | YES | Exact match |
| `/opt/doppel-storage/storage-policy.toml` | `1931eab1...` | YES | `tape-lead` has `local_days = 0` on root `/` |
| `/opt/doppel-storage/storage.py` | `e3c5e295...` | YES | Size-audit only for `tape-lead` (no R2 SHA-256 readback in hourly copy/audit) |
| `/opt/doppel/ops/tape_janitor.py` | `69dfba64...` | YES | Sandboxed to `/mnt/volume_nyc1_1793485122853/doppel`; aborts on `disk below reserve` |
| `/opt/doppel-storage/COMMIT` | `d33f78dc...` | **DRIFT** | Still reads `be622f3` despite files matching `2d384b0` |

Policy coverage gaps discovered on `/` (root filesystem):
1. `tape-lead` (`/var/lib/doppel-lead/tape`, `55.34 GiB`) has `local_days = 0` assuming `~1.8 GB/day`, whereas actual observed growth is **`2.34–3.77 GiB/day`** (`3.27 GiB/day` 7-day mean; `3.59 GiB/day` over the last 3 hours).
2. `/var/backups/doppel-sealed-rerun-20261127` (`4.14 GiB`), `/var/lib/private/perelman` (`13.28 GiB`), and `/var/tmp/doppel-sbe-tape` (`1.83 GiB`) are on `/` and outside automated retention.

---

## 2. Observed Failure Chain (`2026-12-14T03:03:09Z`)

1. **`/dev/sda` (`/mnt/volume_nyc1_1793485122853`) is at `100%` (`0 B` non-root free, `16.0 MiB` above 5% ext4 root reserve).**
   - On `2026-12-08`, `ENOSPC` truncated `/mnt/volume_nyc1_1793485122853/doppel/tape/rtds_a/manifest.jsonl` (`86,016 B` = `21 x 4 KiB`) mid-JSON at line `313`, byte `111`.
   - `doppel-tape.service` crashes on startup in `_resume_seq()` (`orjson.JSONDecodeError`, `NRestarts = 121,428`).
   - `doppel-janitor.service` fails every 10 minutes (`disk below reserve`), deadlocking automated retention.
   - `doppel-archive.service` last uploaded & verified `461` segments (`120.07 MB`) at `2026-12-14T02:35:33Z`, then exited `1` with `471` pending segments and `20261208` local-vs-seal size/digest mismatches (`164` overdue in `doppel-storage-audit.json`).
2. **`/dev/vda1` (`/`) is at `91%` (`15.02 GiB` free, `0` reserved ext4 blocks — hard wall at `0 B`).**
   - Active writer `doppel-taped-lead.service` (`0` restarts) writes `2.34–3.77 GiB/day` (`~4.0–4.6 days` to hard exhaustion, or `~2.5–3.0 days` under a volatility spike).
   - **Earliest owner decision deadline:** **`<= 2026-12-16T03:00Z`** (`<= 48 hours`).

---

## 3. Proven Recoverable Bytes vs. Unknowns (Current Pre-Approval State)

> **CRITICAL RULE:** A size-only `storage.py audit` or release upload proves **zero** local files safe to delete.

- **Proven recoverable bytes right now (before exact SHA-256 readback runs):** **`0 B`** (`0` files).
- **Unknown / held bytes awaiting exact verification & owner decision:**
  - `/mnt/volume_nyc1_1793485122853/doppel/tape`: `92.64 GiB` (`3,602` size-audited in R2 + `166` missing/`20261208` seal-mismatched).
  - `/var/lib/doppel-lead/tape`: `55.34 GiB` (`4,927` size-audited in R2, `local_days = 0`, **0** SHA-256 readback proofs).
  - `/var/backups/doppel-sealed-20261126`: `21.81 GiB` (owner-only immutable class, size-audited in R2, **0** SHA-256 readback proofs).
  - `/var/backups/doppel-tape-rust-moved-20261127`: `15.66 GiB` (owner-only immutable class, size-audited in R2, **0** SHA-256 readback proofs).
  - `/var/backups/doppel-sealed-rerun-20261127`: `4.14 GiB` (**unclassified** — unknown R2 parity).
  - `/var/backups/doppel-perelman-offshore-hold-20261128`: `2.56 GiB` (owner-only hold, size-audited in R2).

---

## 4. Non-Destructive Dry-Run Recovery Procedure & Rollback Checks

Implemented and tested offline in `ops/storage_recovery.py` + `tests/test_storage_recovery.py`:

1. **Preserve originals untouched:** Never overwrite `/mnt/volume_nyc1_1793485122853/doppel/tape/rtds_a/manifest.jsonl` or any `.dtape.zst` segment in place. Record original SHA-256 before & after.
2. **Stage separate reconstructed manifest & quarantined tail:** Write `manifest.reconstructed.jsonl` (lines `1..312`, all valid newline-terminated JSON objects) and `manifest.corrupt_tail.bin` (truncated line `313`, `111` bytes) into a separate staging directory outside the tape root.
3. **Verify lossless byte-split & rollback invariance:** Assert `sha256(reconstructed + corrupt_tail) == sha256(original_manifest)` and monotonic `last_seq`. Rollback is exact bit-for-bit restoration of the preserved original manifest.
4. **Quarantine corrupt/mismatched `20261208` segments (do not delete):** Any segment whose local size/SHA-256 disagrees with its native seal stays in `UNKNOWN_OR_HELD` (`SEAL_MISMATCH` / `UNSEALED_AFTER_TRUNCATED_MANIFEST`).
5. **Verify by `(stream, hour)` before any deletion:** Only files that pass ALL of: closed hour (`>= 2h` old), not in `janitor-protect.txt` / protected days, older than `retain_days`, native seal size+SHA-256 match, hourly receipt attestation match, AND exact R2 byte-stream SHA-256 readback match are counted in `proven_recoverable_bytes`.

---

## 5. Exact Recovery Decision for Owner & Lead Review

Please choose one of the following before any host action is authorized:

- **Option A (Safest, Zero-Deletion First Step):** Expand DigitalOcean NYC1 block volume `/dev/sda` from `100 GiB` -> `200 GiB` (`~$10/mo` at standard `$0.10/GiB-mo` DO block storage pricing) to immediately eliminate `/dev/sda` `ENOSPC`, then run `storage.py verify` (exact R2 SHA-256 readback) on `tape-lead` / `/var/backups/*` before authorizing any root-disk pruning.
- **Option B (Zero-Cost, Strict SHA-256 Verified Recovery):** Keep `doppel-tape.service` stopped; run `ops/storage_recovery.py` dry-run + exact R2 SHA-256 readback (`storage.py verify` + cold-receipt proof check) against pre-`20261208` `tape` (`>4d` old) and owner-selected `/var/backups/*` or old `tape-lead` days (`>7d` old); review exact `proven_recoverable_bytes` manifest with Derek & Astra; only then authorize targeted pruning and separate-manifest cutover.
- **Option C (Hold / Manual Snapshot First):** Take a DigitalOcean snapshot before either Option A or Option B (note: DO snapshot pricing `$0.06/GiB-mo` of stored snapshot size).
