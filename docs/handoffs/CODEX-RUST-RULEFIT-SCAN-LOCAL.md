# Rust rulefit decision scan

Base `dcf88bb` (Draft PR #12). Use `doppel-rulefit --engine rust` or `DOPPEL_ENGINE=rust` with `DOPPEL_RUST_BOOKMATCH_DIR` pointing at a build of `intlbook_native` from this branch. Python remains the default. The switch covers the normal rulefit decision-table scan.

The native executable verifies and decodes the raw envelopes on a bounded reader queue and applies book messages in their original order. It retains only current book state, market metadata, requested observations, matching cancellation witnesses and transaction prints. It neither holds the input event stream in memory nor writes a tape-sized spool. Returned observation tables and market identities still scale with the requested window and order inventory.

The sealed-hour parity gate uses the locally staged midpoint-maker overlay, its byte-verified `ordermatch` files, and its published token map. It compares stdout, the complete collected decision-state tables (including order, grid, cancel, print and mate witnesses), and the emitted `decision_table.jsonl`, `fit_report.json`, and `rule.md`. Both paths abstain on the same unmeasured timing gate and emit no genome.

## Local Nov 26 06:00–07:00 UTC gate

| Build | Wall | User + system CPU | Peak RSS |
| --- | ---: | ---: | ---: |
| Python prior profile, same fixture | 144.71 s | 143.28 s | 117.7 MiB |
| Rust standard release | 27.18 s | 40.34 s | 108.3 MiB |
| Rust host-tuned release | 21.15 s | 30.29 s | 113.6 MiB |

The host-tuned binary used `cargo rustc --locked --release -p doppel-tape --bin intlbook_native -- -C target-cpu=native`. Build it on the intended host. The comparison harness captures the full collected state as well as CLI outputs. The host-tuned run is 6.84× faster than the prior Python profile and remains above the 20-second target. The standard and host-tuned runs both match below.

| Compared bytes | SHA-256 |
| --- | --- |
| Complete decision scan | `05797087e7ccde4ab7f721e7573b481617062ae5eeb765b9407c2ed6db0887ca` |
| `decision_table.jsonl` | `33f7f55272271fbd61c7183e19ccd670cb92a15479b185d5cdc4d2ce8f52e926` |
| `fit_report.json` | `8bf959997acc4a3d3b0de1d498c548c6dcd32db043824ca9c823410106a573a9` |
| `rule.md` | `5d1368684064cd924dad05eda42dcd9b81b9330d875bcec1dc3bc4025b6c5165` |
| CLI stdout | `4ae354d1a8d9f6731a1854432dddf3341a12de145012211105fa2e494250bac9` |

## Exam preflight and memory measurement

The exam preflight records the requested and effective engines before starting any subject. A requested Rust run with a verified Parquet cache uses cache-backed Python order matching and raw Rust rulefit. For the native matcher plus native decision scan, omit `--materializer` and use a positive slice length.

Tool RSS is the maximum sampled sum of RSS across the tool's process group. The sampler polls at 50 ms and uses the single-process wait4 peak as a floor. This includes the tool's Python process and its Rust child when both are resident. The measurement can miss a shorter transient and can count shared pages in both processes.

Rulefit's default scan starts at `--from`. To use earlier book updates, supply `--warmup-manifest` with schema `doppel.rulefit-warmup/v1`, the exact `range` array of start/end Unix seconds, `warmup_from` in Unix seconds, and a `segments` map of relative tape paths to SHA-256 digests. Include each closed hour intersecting the warm-up for every scanned stream.
