# Absorption of the 4 v2 snipers in the triage top 15 (2026-11-28)

Wallets: triage ranks 1, 2, 6, 14 (`evidence/2026-11-28-cohort-triage`). Window: the v1 absorption window, Nov 26 UTC
[1795651200, 1795737600). Cohort file sha256 (scan digest) `48ddbaaa…`.

1. `doppel-goldsky cohort --execute --max-rows-per-wallet 40000`: 6,081 / 274 / 135 / 3,539 rows, none truncated.
   Ledger total after the pull: 2,965,980 of the 7M self-cap.
2. First absorption (`run-1-nofillstore.log`): 0 fills, all `not_reconciled`, because the fill store had not been
   recompacted after the pull. Operator error, not data. Kept for the record.
3. `fillstore.compact` (2 segments, +25,970 rows), then `doppel-absorb-cohort` again: **4/4 reconciled**, zero
   residuals, recomputed from the chain cache (0 new RPC requests).

The compaction changed the fill store's `state.json`, so the v1 `done.jsonl` bindings would recompute from cache on any
v1 rerun. Their status is a property of their unchanged rows.
