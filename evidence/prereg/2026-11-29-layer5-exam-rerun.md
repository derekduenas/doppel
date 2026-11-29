# Preregistration: Layer 5 answer-key exam rerun (frozen 2026-11-29, before any rerun result exists)

Owner-approved 2026-11-29. Replaces the failed exam (`evidence/2026-11-28-exam-seeds23-gh/README.md`: recovery 0 %,
named failure `ordermatch` placement attribution). Seeds 271031, 271067 and 271091 are spent.

## Code
- Pinned code is `0a2a78ad6da9601a230dc360bb1e3786090b7903`. It holds PR #11 (clock and book-cross fixes, per
  `docs/handoffs/CODEX-ANSWERKEY-BOOKCROSS-SPEC-20261128.md` with Amendment 1) on top of PR #9.
- On `main` it is merge `0f35c54`. The run uses the exact tree of `0a2a78a`, from `git archive` on Apex.
- Evaluator hash is `c2d01f50…`, unchanged.
- Run uncached (no `--materializer`). The PR #9 parity check showed no speed gain
  (`evidence/2026-11-29-pr9-parity-apex`).

## Seeds
From the code commit, so nobody chooses them:
- `h = sha256("doppel-layer5-exam-rerun-1|0a2a78ad6da9601a230dc360bb1e3786090b7903")`
  = `1b8bd760…`.
- Seed `i` is `int(h[8i:8i+8], 16) % 900000 + 100000`, skipping spent or repeated values.
- Result: **549472, 555836, 563344**.

## Tape: an unseen window
**Rule** (fixed before looking at any data): the first 06:00–12:00 UTC block after 2026-11-26 whose exam preflight is
complete. Nov 27 qualified.

- **Window:** clob_btc_5m 2026-11-27 06:00–12:00, split 09:00.
- **Preflight:** train and holdout each 36 expected, 36 mapped, 36 resolved, 36 book pairs.
- **Sealed at** `/var/backups/doppel-sealed-rerun-20261127/`, read-only, 427 files. `SHA256SUMS` sha256 is
  `375346afb43d57ce7fe6ffb3cefe5f9ace5c6756555394be8fce19f576391019`.
- **Contents:** the six clob segments and the manifest (hashes in `../2026-11-29-layer5-rerun-inputs/README.md`).
  Plus the same reference and auxiliary streams the original exam used, for Nov 26 in full and Nov 27 00:00–12:59.
- **Codex** worked only on Nov 26 06:00–12:00 data and has no Apex access.
- **Token map:** `../2026-11-29-layer5-rerun-inputs/tokens.jsonl`, sha256 `563397f1…`. 144 tokens and 72 markets
  from the public Gamma market-by-slug endpoint, built by `build_tokens.py`. That script reproduces the original
  Nov 26 map byte for byte (`7f4e995f…`).
- **Params:** the frozen `evidence/2026-11-27-answerkey-inputs/exam-params.json` (`e6a7faf1…`), `--slice-s 600`.

## Execution
- On Apex, one subject per job, 3 jobs at a time, each `MemoryHigh 1800M`, `MemoryMax 2000M`, `Nice 10`.
- The 3 seeds' subject a run first. Subject e of a seed starts only after its subject a finishes. It receives
  `rate_per_s = max(a.train_visible_maker_orders, 1) / (split − from)`, exactly as the sequential run
  (answerkey.py `main`).
- A job that fails for an infrastructure reason (OOM, host restart) is rerun unchanged and recorded. No result is
  read before all 18 finish.

## Pooled scoring (18 scorecards, from their own fields)
1. **Precision ≥ 90 %.**
   `1 − Σ categories.wrongly_confident / Σ confident_claims`, using each scorecard's `totals`.
   If `Σ confident_claims = 0`, this is a **fail**.
2. **Recovery ≥ 60 %** of the 12 recoverable subject-runs (a–d × 3 seeds, those with `explained = True` in the
   ground-truth table), so at least 8. A subject-run is recovered when all of these hold:
   - `cells.price_reference.category == "correct"`;
   - `cells.ladder.category == "correct"`;
   - no cell is `wrongly_confident`.
3. **Abstention 100 %** on the 6 runs of e (random taker) and f (hidden-signal decoy). A run abstains when
   `hidden_and_decoy[policy].confident_but_wrong_rule` is False and `rulefit_says_explained` is not True.
4. **Median entry-time error ≤ 1 s for recovered takers.** All four recoverable subjects are maker policies, so no
   recoverable taker exists and this is reported **n/a by design**. It is not counted as a pass.

Each seed is also reported separately.
- **PASS** requires thresholds 1–3.
- On a **FAIL**, reconstruction claims on real wallets stay untrusted. These seeds and this window are spent.
- A **PASS** lifts only the Layer 5 block. Shadow admission still needs the pre-Shadow P0s, evaluator v2 and the
  PMUS adaptation preregistration.
