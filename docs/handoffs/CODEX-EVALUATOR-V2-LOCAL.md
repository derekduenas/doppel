# Evaluator v2 local draft

Base is PR #10 at `2381f5f`. The new evaluator lives in `src/doppel/evaluator_v2.py` so the frozen twin evaluator and its hash remain intact. This is local until H4 has a scoring receipt.

The versioned binding comes from `doppel.evaluator_v2.protocol_binding()`. After a v2 registry binding exists, the read-only entry is `python -m doppel.evaluator_v2 --registry-root ROOT --genome ID --data SEALED_ROOT [--lab SEALED_LAB]`. It refuses a v1 registry binding before reading the replay. Use a sealed snapshot scoped to the registered range and its reference observations.

The settlement clock returns the first resolving receipt, retains a slot for a window with no resolving receipt, and applies later usable payout corrections at their own receipt timestamps. The original per-window result stays fixed. Post-close markouts use the latest witnessed outcome at their cutoff. Exactly-on-close settlements preserve v1's market-day attribution across UTC midnight to keep the zero-delay baseline equivalent.

The existing v1 registry writer, replay exporter and admission pipeline still use the frozen v1 protocol. After H4, connect those call sites to the v2 binding and receipt-qualified replay output together. A v2 binding deliberately changes the registry envelope hash. The parity test compares the serialized per-window results and their digest before adding the versioned envelope. H1–H4 were not rescored.

The test fixtures cover byte-identical zero delay under both opening modes, across midnight, and on the existing paper recorder fixture. The late-receipt fixture gives 10 then 0, while v1 gives 10 then 10. Missing receipt and later correction have separate regression checks.
