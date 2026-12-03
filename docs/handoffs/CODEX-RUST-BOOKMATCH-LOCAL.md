# Rust International book and matching draft

Worktree base `0f35c54`. Use `doppel-ordermatch --engine rust` or `DOPPEL_ENGINE=rust` for `ordermatch` and the `ordermatch-train` subprocess. Set `DOPPEL_RUST_BOOKMATCH_DIR` to the absolute directory containing both built artifacts. `--engine python` selects the Python reference path. The default remains Python when no engine or legacy native directory is configured.

The packed path reads and validates raw tape once per command. Rust decodes the venue messages, applies the order book, filters retained events by capture batch, and writes compressed blocks of 65,536 events. Fingerprint attribution and placement use the same event offsets with at most 12 decoded blocks cached in Python (42 MiB of payload). The spool and block index use temporary files under `TMPDIR` and close when the command exits. Reserve scratch space for the selected replay length. Python schedules placements, verifies signed allocations, and serializes the existing reports. The full and training commands each run their own scan. Packed replay requires one raw stream and positive `--slice-s`. The event buffer is independent of replay length. Order, market, and survey state still depend on the inputs, so record peak process RSS during the six-hour check.

```sh
cargo build --release --locked -p doppel-tape --bin intlbook_native
rustc --edition=2021 --crate-type cdylib -O crates/doppel-tape/src/ordermatch_native.rs -o target/release/libordermatch_native.so
```

On macOS use `libordermatch_native.dylib` for the second output. With `DOPPEL_RUST_BOOKMATCH_DIR` set, rerun `tests/test_native_intlbook.py`, `tests/test_ordermatch.py`, and `tests/test_orderreplay.py`. The GitHub workflow contains synthetic parity coverage for both native artifacts.

The recorded-data publication gate is the committed handoff `11bd4ea`. The comparison must preserve each output byte. Benchmark the same public tape and signed order files with the flag off and on, including the training split. Keep the replay input and output path strings fixed when an output embeds its own paths. The draft publication gate is the owner's local one-hour check on Nov 26 06:00–07:00 UTC. Opus owns the six-hour run and full-subject check after the active exam. Those remain prerequisites for leaving draft. The unseen rerun data is outside this work's scope.

## Sealed one-hour results

The instrumented previous implementation read the tape three times for the full command. It delivered 17,566,152 events through Python's filter, constructed 17.6 million Python event objects, and made 8.84 million JSON decode calls. The packed path removes those repeated tape and Python-object passes. The measurement below used the same simulated midpoint-maker subject, 06:00–07:00 UTC for the full command, 06:00–06:30 UTC for training, and 600-second slices. CPU is user plus system time. Peak RSS is the maximum of the two commands.

| Implementation | Full wall | Train wall | Total wall | Total CPU | Peak RSS |
| --- | ---: | ---: | ---: | ---: | ---: |
| Python reference | 518.11 s | 256.73 s | 774.84 s | 763.05 s | 203.5 MiB |
| Earlier Rust adapter | 369.62 s | 205.14 s | 574.76 s | 588.90 s | 196.4 MiB |
| Original packed Rust path | 38.57 s | 24.21 s | 62.78 s | 62.02 s | 735.1 MiB |
| Bounded packed Rust path | 43.71 s | 23.86 s | 67.57 s | 65.28 s | 188.2 MiB |

The bounded path retains an 11.47× wall-time speedup over Python. It trades the retained in-memory event stream for compressed scratch space that grows with replay duration. Build `intlbook_native` from the same revision as the Python matcher for the six-hour gate.

All six files matched byte-for-byte, including the training inputs to `rulefit`. The ordered raw replay matched 5,861,182 events with SHA-256 `db2d75d0c110ae1fba4b8f0003c16152f824a5e21995a5b0c94600fc48697006`.

| Output | SHA-256 |
| --- | --- |
| `ordermatch/ordermatch.json` | `67f2f581593b3422a5d26565d0897e94b9c6201a2b993dd15ccdf997a3544296` |
| `ordermatch/orders.jsonl` | `03d5e46704d591dac6dd65b5ed877f063599ad0d0f0269043e7d2d07e1bafd1d` |
| `ordermatch/quotes.jsonl` | `d1005250935396c8a94a828f2f6f8489741bfd9e230f87386e45ced60aaa55d7` |
| `ordermatch-train/ordermatch.json` | `c625d28cc2ddcf85950d8f7f1df923d6d4b7f18b1e7f2ced51e9b9e7016d5fb4` |
| `ordermatch-train/orders.jsonl` | `a2efa7ada36314655e2cdfde72bda9ea2e11fffe7e0b1abc0a88d8accf48f583` |
| `ordermatch-train/quotes.jsonl` | `09e12e494010e0889a3e75d4186539c6c383ae5e0890ad5afec5e3ee8a6c85f1` |
