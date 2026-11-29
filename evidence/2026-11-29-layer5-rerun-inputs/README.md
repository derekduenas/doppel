# Layer 5 rerun inputs (prereg `../prereg/2026-11-29-layer5-exam-rerun.md`)

- `tokens.jsonl` (sha256 `563397f14dcfed456448f39f9442d9aafe3b4c431b0082569e8b5bdbf4189ff4`) and
  `gamma-provenance.json`. These hold the 72 BTC 5m markets from 2026-11-27 06:00–12:00 UTC, all resolved, with
  per-response digests.
- `build_tokens.py` builds them. It reproduced the original Nov 26 map (`7f4e995f…`) byte for byte before it was used.
- `sealed-clob-SHA256SUMS.txt` holds the six clob_btc_5m segments, the manifest and the token map, as they are in
  the sealed directory.
- The full sealed inventory is in `/var/backups/doppel-sealed-rerun-20261127/SHA256SUMS` on Apex (427 files,
  sha256 `375346af…`).
- `rerun_runner.py` is the Apex scheduler (3 slots, a first, e after its a, one recorded retry on infrastructure failure).
  It started 2026-11-29 02:04:38 UTC as unit `doppel-rerun-sched`, with output in `/var/tmp/doppel-rerun/`.
- `pool_scores.py` is the preregistered pooled verdict, committed before any rerun result. Checked on the failed
  exam's 18 scorecards (mapped to the new seed names), it reproduces that verdict exactly: precision 1.0 (18/0),
  recovery 0/12, abstention 6/6, FAIL.
