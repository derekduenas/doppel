# PR #9 book cache: 1-hour real-data parity and speed on Apex (2026-11-29)

- Code: PR #9 at `83b01a6`.
- Materializer: built by CI run 46208034649 from the PR merge commit, which has the same Rust as the branch.
  sha256 `c2352f45…`, verified on Apex.
- Workload: `doppel.lab.answerkey` subject a (midpoint_maker), sealed tape `/var/backups/doppel-sealed-20261126`,
  clob_btc_5m 2026-11-26 06:00–07:00 (split 06:30), seed 271031, frozen exam params, `--slice-s 600`.
  This is a parity and speed check, not an exam run.
- Arms: raw, and `--materializer` (the tools read the verified book cache). The two ran on the same host with partial
  overlap.

## Parity: PASS
Of 36 output files outside the cache, 24 are byte-identical, including truth, every `ordermatch`, `ordermatch-train`
and `rulefit` output, and the decision table. The 12 that differ, differ only in:
- **Public CLOB tape** (2,993,955 records): only `tm`, the writer's monotonic clock, in 5,252 records. Every other
  field is identical.
- **Goldsky segment and fill-store parquet**: named by, and stamped with, the wall-clock hour the run happened
  (`20261129-00` vs `-01`).
- **`orderreplay.json` and the profile ledger**: only absolute paths (`raw/` vs `cached/`).
- **`tool-status.json` and `scorecard.json`**: only RSS and timings.

`raw.sums` and `cached.sums` hold the per-file hashes.

## Speed: no gain on this workload
| | raw | cached |
|---|---|---|
| Wall (s) | 2,261 | 2,375 |
| CPU (s, unit total) | 2,155 | 2,280 (includes materializing) |
| Simulation (s) | 691 | 765 |
| ordermatch / orderreplay / ordermatch-train | about 8 / 9 / 5.6 min | about 8 / 10 / 4 min |
| Tool peak RSS (MB) | 215 | 478 |

The tools do read the cache (RSS doubles, and the cache holds `06.parquet` and `06.replay.parquet`). But the cost is
in the simulation and in per-message book application in Python. The cache removes only zstd and JSON decoding. The
PR's 15.36× is a CI-fixture figure, where decoding dominates. It does not carry over here.

At this rate, one exam subject (6 h of tape) takes about 3.8 h on Apex, consistent with the 4–5 h seen before.
