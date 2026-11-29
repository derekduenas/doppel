# Codex: Rust port of the intlbook / ordermatch inner loops (gated on byte-identical parity)

Owner-approved 2026-11-29. Zero spend, local only, no external compute.

## Why
The PR #9 real-data check (`evidence/2026-11-29-pr9-parity-apex`) found that time goes to per-message book
application and matching in Python, not decoding. One exam hour is 2,261 s on Apex: about 691 s in the simulator and
the rest in the tools.

- The simulator (`twin/engine.py`) is frozen until Dec 1 and is **out of scope**.
- So this port caps at roughly 3× per exam subject. Report what it achieves; do not promise or target a number.

## Scope
- Port the per-message International L2 book state of `src/doppel/lab/intlbook.py`: application of `book` and
  `price_change`, resets, and the observation and level events the readers yield.
- Port the placement and fill matching loop in `src/doppel/lab/ordermatch.py` that consumes them.
- Use a PyO3 extension or a native binary in `crates/`, whichever keeps the Python interface unchanged.
- **The Python implementation stays and remains the default.** Rust is opt-in behind one explicit flag or env var.
  Switching the default needs the lead's sign-off after parity.
- Do not change any frozen file (CLAUDE.md list) or any acceptance rule, threshold or output schema.

## Parity gate (required before any PR leaves draft)
- **Data: Nov 26 only.** Use the six `clob_btc_5m` hours 06:00–11:59 and the reference streams from GitHub release
  `exam-input-20261126`. **Read no other tape.** The Nov 27 rerun window is sealed and must stay unseen.
- For each of the six hours, run Python and Rust on the same inputs. Byte-identical means `sha256` equal for:
  - `ordermatch.json`, `orders.jsonl` and `quotes.jsonl` (both `ordermatch` and `ordermatch-train`);
  - `orderreplay.json` and `orderreplay.jsonl`;
  - every per-hour counter the readers report (resets, `price_change_unknown_state`, `malformed_prints`, and so on).
- Also check one full answerkey subject run (subject a, seed 1, Nov 26 06:00–12:00) Python vs Rust: every output
  file is byte-identical except timings, RSS and absolute paths.
- Any difference blocks the PR until explained and fixed. Do not relax a comparison to make it pass.

## Hand-back
- The branch, with native tests plus cross-language parity tests in CI. Use small committed fixtures; the full
  Nov 26 check runs locally.
- The parity table (file × hour × sha256 Python/Rust), and local wall and CPU time for both on the same hours.
- Open the PR as a draft, and keep it draft until the lead reviews the parity table. Exam results carry over to the
  Rust path only on full byte-identical parity.
