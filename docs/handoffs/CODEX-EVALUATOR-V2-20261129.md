# Codex: evaluator v2, receipt-time settlement (draft branch only until H4 is scored)

Owner-approved 2026-11-29. The rules are in `evidence/prereg/2026-11-28-evaluator-v2-receipt-settlement.md`. That
prereg governs, and this note adds only how to work.

## Guardrails
- Work on a local branch `feat/evaluator-v2` off current `main`. **Do not push, and do not open a PR, until the lead
  confirms the H4 scoring receipt is committed** (on or after 2026-12-01).
- The change touches frozen files (`src/doppel/twin/engine.py` and possibly `evaluate.py` and `cli.py`). Nothing
  under `twin/` may change on `main` before that receipt, because H1–H4 must stay scorable under hash `c2d01f50…`.
- No Apex access. All runs and tests are local.

## What to build
1. **Settlement at receipt.** Window settlement and slot release move from `wt.end` (`engine.py:695`) to the `tw` of
   the first recorded boundary observation that resolves the window. This covers the day-loss sum and the open span.
2. **No receipt.** The window stays open until the end of the run and is `UNMEASURED`. Every statistic that needs it
   propagates `UNMEASURED`.
3. **Corrections.** A later boundary revision is a new cash event at its own `tw`. It never rewrites an earlier
   decision.
4. **Versioning.** v2 is protocol `received-raw-opening` v2 with its own code hash. v1 stays callable and unchanged,
   bound to H1–H4.
5. **Admission.** `admit_shadow()` refuses a bundle whose statistics were produced by v1.

## Tests (hand back with the branch)
- **Zero-delay equivalence.** With every settlement `tw` forced to `wt.end`, v2 is byte-identical to v1 on every
  existing twin and paper fixture. This includes registry result digests.
- Codex's two-window fixture (one-position limit, 10 s receipt delay): v1 fills 10 then 10; v2 fills 10 then 0.
- A missing receipt holds the slot and is `UNMEASURED`. A later correction posts at its own `tw`.
- `admit_shadow()` refuses statistics produced by v1.
- Report the new code hash and the unchanged v1 hash `c2d01f50…`.

**Not in scope:** rescoring anything under v2, and the H1–H4 results.
