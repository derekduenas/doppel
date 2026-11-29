# PM US adaptation draft

This branch implements the preregistration at `ce0a3a6:evidence/prereg/2026-11-28-pmus-adaptation.md` from PR #8 at `2381f5f`.

- `adapt_genome` and `project_action` apply the fixed contract map, passive-direction tick, lot and minimum, received latency bound and `xvenue.pmus_fee` schedules. Obtain `VenueTerms` from operator-verified venue metadata and passing Layer 5 and Layer 5b receipts. The signed executable commits the three receipt digests and the bound. A missing contract yields no action.
- `freeze_candidate` accepts Intl development rows only. It writes canonical `genome.json`, `probability.json`, `fit.json` and a detached Ed25519 `fit.sig`, using the shadow-bundle key. The signed manifest binds both exact artifact hashes, the intervals and the adapted genome ID.
- `validate_holdout` verifies the freeze against the separately configured operator key, checks the preregistered trial identity and durably marks the attempt before invoking the holdout reader. Use one durable operator-owned journal for the run. A failed or interrupted attempt remains consumed. A successful result requires the exact signed window grid, the existing complete trial ledger and shadow gates, and a strictly positive lower bound on the per-window log-loss advantage. Validation issues no admission receipt. The existing v1 admission entry refuses these adapted genomes.
- `observe_pmus_window` can build the holdout sample from a single evaluator window. It uses a strictly prior WS book, the same prior-second reference cutoff as paper Shadow, and a separate settlement receipt.

## Remaining production wiring

PR #8 does not include the separate Evaluator v2 draft (PR #13). The operator's holdout reader must drive the fixed action projection inside the receipt-clock replay and produce the canonical v2 registry result and replay. These call sites are not wired by either draft. Do not certify a v1 replay or attach the adaptation digests to an untransformed v2 replay. When the evaluator and exporter are wired, their evaluation evidence must bind `pmus_adaptation_freeze_sha256` to the exact `fit.json` bytes and `pmus_observations_sha256` to the canonical time-ordered scored sample. The v2 bundle uses that evaluator's protocol and code digest with the existing approval and ledger checks. Use `doppel promote bundle --evaluator-v2 ...` for that bundle. The eventual operator admission entry must also verify the successful one-shot receipt before activating an adapted genome. A failed, missing or interrupted validation cannot clear that gate, and its planned trial remains in the inventory.

Verification uses synthetic panels and the existing admission suite. Real PM US holdout evidence and the measured latency receipt remain unverified here.
