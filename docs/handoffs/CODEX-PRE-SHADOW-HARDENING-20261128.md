# Codex: pre-Shadow hardening (5 P0 + 3 tied P1)

Owner spec, 2026-11-28, with lead amendments below. **Amendments take precedence where they conflict.**

## Base and rules

- Branch `fix/pre-shadow-hardening` off PR #8 head `f1ebd73` (`feat/replay-exporter-trial-runner`, draft).
- Run `uv run pytest` and `cargo test` locally only. **No `git push` until the lead confirms GitHub run 46198969733
  (exam seeds 271067/271091) has finished**, so it keeps the free Actions minutes to itself.
- No Apex access. Do not touch `cohort-v1.json`, Layer 5a artifacts or anything under `evidence/`.
- **Scoring freeze (to 2026-12-01).** Do not edit any file covered by `twin.cli.code_sha256()`: `src/doppel/twin/*.py`,
  `strategy/{genome,registry,sequential}.py`, `lab/{fair,flow,ledger,brti_import,dossier,census,scan,refprice}.py`,
  `tape/{segment,universe}.py`. Before handing back, check that
  `uv run python -c "from doppel.twin.cli import code_sha256; print(code_sha256())"` still prints
  `c2d01f506f6dcb32ab935df3632e500b798bab5444779c910a7a683e0f3d25e4`. If a fix appears to need a frozen file
  (for example a genome schema change in `strategy/genome.py`), stop and report it. Do not work around it.

## P0 (all five required before the first real Shadow admission)

1. **Holdout leakage in `lab/inversion.py:invert`** (confirmed at `f1ebd73`). `present` (feature eligibility),
   `sample_passes`, `ref_q` (reference order size) and the window ordering are all computed over every window before
   the `FIT_SHARE` split. Split windows into development and holdout first. Then derive feature eligibility, pass
   sampling, `ref_q`, position limits and filters from development windows only.
   *Test:* permute or perturb every holdout-window row. All development-side outputs (features, `ref_q`, limits,
   sampled development passes, fitted parameters) must be bit-identical.
2. **Fitter output to an executable PMUS genome plus a signed `probability.json` scorer** (`rulefit.py:2098,2442`,
   `shadow_replay_export.py:118`, `strategy/shadow_admission.py:578`, `paper/shadow.py:133`).
   **Blocked on a prereg.** No registered rule for "PMUS adaptation + held-out validation" exists. The lead writes
   `evidence/prereg/2026-11-29-pmus-adaptation.md` first; implement against that, not an invented rule. Until it
   lands, do only the non-rule part: `admit_shadow()` hard-refuses `SHADOW_ACTIVE` unless both the executable genome
   and the signed scorer are present and verify, with a test. Genome emission uses the existing genome schema
   (`strategy/genome.py` is frozen).
3. **Genome-bound taker timing** (`strategy/shadow_admission.py:417,458`). Layer 5b stays a system prerequisite. A
   taker candidate also needs genome-bound held-out timing evidence. Where the wallet's execution time cannot be
   bounded, the verdict is `UNMEASURED` and admission is refused. Follow
   `evidence/prereg/2026-11-28-layer5b-taker-timing.md` for definitions.
4. **Settlement lookahead** (`lab/shadow_scenarios.py:319`). Credit outcomes and release exposure at the recorded
   boundary receipt time, never at scheduled close. A market with no recorded boundary receipt stays open (exposure
   held) and is reported, not settled.
5. **Watchdog `UNARMED`** (`paper/watchdog.py:59,198,222`). Report `UNARMED`, never `HEALTHY`, until every required
   detector has calibrated, with a test. The coverage-aware aggregation that replaces the all-or-nothing 100-market
   block discard is **blocked on a prereg** (`evidence/prereg/2026-11-29-watchdog-coverage.md`, lead). Then add the
   99/100-markout test.

## Tied P1

6. **One fee module** (`shadow_scenarios.py:299`, `paper/watchdog.py:78`, `paper/epoch.py:140`). The canonical PM US
   fee is `lab/markout.py`'s scenario table and `pmus_fee`. `api_live_rebated` is coefficient 0.0695 with 70% of the
   *cent-rounded* fee rebated. 0.02085·p(1−p) is only its unrounded approximation, so the hard-coded
   `PROMO_FEE = 0.02085` in `watchdog.py:28` and `taker_entries.py:33` must not be the definition. Keep every
   existing scenario, including `api_base_0695` and the `gateway_0095` bound, and passive maker at 0. Kalshi:
   reuse the formula already in the repo (`lab/xvenue.py`); do not re-derive it. The spec's "cumulative per-order
   cap" has no cited source in the repo. Implement it only with a citation to the venue's fee schedule; otherwise
   leave it out and list it as open. Regression: every former call site returns the same value as `pmus_fee` on a
   grid of prices and sizes.
7. **No-entry variants and PBO** (`shadow_replay_export.py:241,275`, `lab/promotion.py:201,221`). Count verified
   no-entry trials from replay at p=1 in `M_trials` for DSR and FDR. Exclude fixed zero controls and non-executable
   no-entry variants from PBO's selectable set. Test both directions.
8. **Taker execution-time cells** (`rulefit.py:545,877`, `lab/decision_book.py:12`). Label taker decision cells by
   validated venue execution time. Keep receive time for data availability, so no post-trade book state can fall
   into a "prior" cell. Test with a fill whose receive time is after a later book update.

## Hand-back

For each of the 8 items: a test that fails on `f1ebd73` and passes on the branch (name both commits). Full local
`uv run pytest` and `cargo test` output, the unchanged evaluator hash, and `git diff --stat f1ebd73...HEAD`. Items 2 and
5 come back as partial (refusal paths and tests only) until their preregs exist.
