# Rust International book and matching draft

Worktree base `0f35c54`. Python remains the normal path. Set `DOPPEL_RUST_BOOKMATCH_DIR` to one directory containing the executables below to opt in. The Rust reader currently handles strict, raw, record-grouped replay. Permissive message-by-message playback and Parquet-cache input still use the Python reader. The native matching kernels use the same slice scheduler, signed allocation verifier, and serializer as Python.

```sh
cargo build --release --locked -p doppel-tape --bin intlbook_native
rustc --edition=2021 --crate-type cdylib -O crates/doppel-tape/src/ordermatch_native.rs -o target/release/libordermatch_native.so
```

On macOS use `libordermatch_native.dylib` for the second output. Set the environment variable to the absolute path of `target/release`, then rerun `tests/test_native_intlbook.py`, `tests/test_ordermatch.py`, and `tests/test_orderreplay.py`. The GitHub workflow contains synthetic parity coverage for both native artifacts.

The recorded-data publication gate is the committed handoff `11bd4ea`. The comparison must preserve each output byte. Benchmark the same public tape and signed order files with the flag off and on, including the training split. Keep the replay input and output path strings fixed when an output embeds its own paths. The draft publication gate is the owner's local one-hour check on Nov 26 06:00–07:00 UTC. Opus owns the six-hour run and full-subject check after the active exam. Those remain prerequisites for leaving draft. The unseen rerun data is outside this work's scope.
