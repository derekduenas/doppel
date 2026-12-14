# Apex recovery review · offline only

**Decision pending.** No live operations, deletion or recovery authorization. The host figures below come from [Neon's assessment](APEX_STORAGE_RECOVERY_PLAN_16.md) at 2026-12-14 03:03 UTC. No direct host or remote archive checks were performed in this review.

## Separate the two failure modes

* The data volume reported zero user space. A crash loop and a torn manifest are separate problems. New capacity alone cannot make the old JSON valid. A snapshot alone cannot create free space.
* The root filesystem had 15.02 GiB free. Seven days at the observed mean would require 22.89 GiB for the lead writer alone. At the reported seven-day high it would need 26.39 GiB. Other growth is additional. Preserve root headroom separately. Recheck both filesystems before choosing a plan.
* The decision target in the source report is December 15 at 7 PM Pacific. This is an escalation target, not a prediction of the exact failure time. There is no confirmed reclaimable capacity yet.

## Review changes

On parent ceae311 the original 26 storage tests passed. Eight more synthetic tests exposed false positives or loss of earlier staging evidence. The review adds those regressions and four more, all passing with the existing 26. Run from the DOPPEL root.

```bash
python3 -m pytest -q tests/test_storage_recovery.py tests/test_recovery_guard16.py tests/test_tape_janitor.py tests/test_archive_tape.py tests/test_storage_policy.py
```

The planner now requires a v2 receipt with matching digest for a positive mock result, applies the longer retention period with a four-day minimum for Python tape, holds other classes and missing receipts, rejects invalid sequence history and unsafe staging reuse, and checks the evidence and day protections again after readback. Staged files are created exclusively and read back. A new staging directory is needed for each run. It keeps lossless reassembly distinct from whether the reconstructed prefix can be used.

The command-line tool still has no R2 verifier. It cannot return any proven recoverable bytes. Mock readback tests exercise an interface, not R2. A report is advisory only. It does not lock live writers, bind a caller's root to deployed policy, certify remote receipt paths or authorize removal. Use disposable copies only. No protected data needs to be interpreted.

## Next decision

Prepare a reviewed plan for both filesystems. Model redirecting future lead writes to separate capacity with safeguards for mount failure, without removing prior files. Size the destination for the lead stream, resumed recorder growth, retained data, backlogs, peak rates and a reserve. Prepare a separate review of a metadata-only R2 readback against canonical keys and receipts. Do not infer permission to use credentials. Keep immutable backups, zero-day classes and protected or ambiguous hours held. Preserve all originals. Before any manifest cutover, reconcile the last complete sequence with the actual sealed and orphaned segments so resuming cannot reuse sequence numbers. Require explicit owner and lead decisions for any host changes or paid actions.
