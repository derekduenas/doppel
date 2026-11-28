# Layer 5 exam, seed 271031: GitHub Actions run 46182895416

- Code: 9eac081.
- Inputs: release `exam-input-20261126`, with six sealed clob_btc_5m segments, the manifest, and the 12 reference streams (all hash-verified).
- All six subjects exited 0. Wall time was about 35–50 min per subject.

**Cross-host check (preregistered in the execution addendum): PASS**
- `midpoint_maker/truth/orders.jsonl` sha256 is `3f46076ca2fc63046da7ec5dd653300fef55644c736514892b4e176af9a3fa33`.
- That equals the Apex simulation of the same seed and subject, recorded before the matrix ran.

**Subject e:** received subject a's rate exactly, `rate_per_s = max(1631, 1) / 10800 = 0.15101851851851852` (see `e/params-e.json`).

**Where the files are**
- Here: per-subject `scorecard.json`, `run.log`, and `out-sha256.txt` (hashes of every output file).
- On Apex: full small outputs (truth, tool JSON and logs) in `/var/tmp/doppel-exam/gh-271031/`.
- The 3.4 GB artifacts, which held the rewritten tape, were deleted after extraction to stay inside free artifact storage.

The pooled exam verdict needs seeds 271067 and 271091 too.
