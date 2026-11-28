# Layer 5 exam: execution addendum (2026-11-28, written before any exam result exists)

The rules, code (9eac081), inputs, seeds and pass thresholds of `2026-11-28-layer5-exam.md` are unchanged. Only where and how the subjects are run changes.

**Change**
- The exam runs in GitHub Actions (`.github/workflows/exam-matrix.yml`) as 18 parallel jobs, one subject × seed each, instead of three sequential seeds on Apex.
- Reason: Apex has 4 cores, and the sequential run would take until about Nov 30. The owner decided no new server.

**Why it is the same experiment**
- Every subject builds its own seeded policy and simulator (`run_strategy`, seed per subject), so a one-subject run reproduces that subject's part of the sequential run.
- The one coupling is subject e's rate. In the sequential run it comes from subject a of the same seed (`answerkey.py:1384`). The e job reads that value from the a job's scorecard and passes it as `rate_per_s`, computed by the same expression: `max(train_visible_maker_orders, 1) / (split - from)`.
- Consequently e's card records the sha256 of the derived parameter file, not `e6a7faf1`. The derived file is uploaded with e's artifact.
- The tape is the six sealed segments, verified against the `input-preflight.json` hashes before each run.

**Cross-host check, recorded before reading any verdict**
- On Apex, seed 271031's subject a simulation finished before this change. Its `truth/orders.jsonl` must hash-equal the GitHub job's.
- A mismatch means the hosts are not interchangeable. The matrix result is then not used, and the exam reruns sequentially on Apex.

**Scoring**
- The pooled 3 seeds × 6 subjects scorecard is assembled from the 18 job scorecards with answerkey's own `totals` function.

## Update, 2026-11-28 ~18:50 UTC (still before any exam result)
- Owner rule: zero extra spend, so GitHub Actions must stay inside the free minutes.
- Seed 271031 (all six subjects plus the cross-host hash check) runs in GitHub Actions.
- Seeds 271067 and 271091 run sequentially on Apex with the original command, after the cohort v2 freeze and the exploratory studies finish.
- The first matrix run (46175984503, all three seeds) was cancelled before any job finished. Nothing from it is used.

## Update, 2026-11-28 ~19:30 UTC (still before any exam result)
- A read-only audit found that the GitHub jobs staged only the clob_btc_5m segments.
  - `Fair` reads `ref_prices`, `ref_brti_raw` and `ref_brti_live` from the tape root.
  - `write_public` links every non-clob, rtds or goldsky stream into the public tape the tools read.
  - `rulefit` adds `--brti-lab` only when `ref_brti_raw` exists.
  - So run 46177005739 did not reproduce the Apex inputs for any subject. Subject b stopped with "fair_maker produced zero fills". The run was cancelled and nothing from it is used.
- Fix: the 12 reference stream directories from the sealed root ship byte-for-byte in release asset `exam-refs.tar` (sha256 6970497c…).
  - All 307 files are verified against Apex's sha256 list.
  - The job fails before the exam if the staged stream set differs from the expected one.

## Update 2026-11-28 ~22:58 UTC: seeds 2 and 3 move to GitHub

On the owner's instruction, seeds 271067 and 271091 run on GitHub Actions (run 46198969733, same workflow, same pinned
code 9eac081, tape and reference inputs as seed 1). The Apex seed 271067 run, started after the cohort freeze, was
stopped about 20 minutes in, before it produced any result. Its partial output is kept at
`/var/tmp/doppel-exam/apex-stopped-271067-b` and is not used. Seed 271091 never started on Apex.
