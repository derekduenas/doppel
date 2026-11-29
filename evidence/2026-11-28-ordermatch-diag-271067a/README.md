# ordermatch diagnostic slice: exam seed 271067, subject a (midpoint_maker)

From GitHub run 46198969733 (code 9eac081). Full outputs are on Apex: `/var/tmp/doppel-exam/gh-seeds23/exam-271067-a/`.
The rewritten public tape was not uploaded. Regenerate it by running the exam step locally from release
`exam-input-20261126` (see `.github/workflows/exam-matrix.yml`).

- `ordermatch.json`, `ordermatch.log`, `tool-status.json`: the tool's own summary and status.
- `truth-first20-maker.jsonl`: the subject's first 20 simulated maker orders, 06:00:00–06:01:19 UTC.
- `ordermatch-rows-same-span.jsonl`: ordermatch's order rows in the same span. **There is 1.**
- `public-order-rows-same-span.jsonl`: the public (Goldsky-shaped) fill rows in that span.

## Symptom
Over the run, 3,070 maker orders gave `observable` 0 and `matched` 0. Placement evidence:

| Evidence | Orders |
|---|---|
| no_candidate | 1,746 |
| fill_time_unknown | 868 |
| coverage_incomplete | 376 |
| ambiguous | 51 |
| chronology_conflict | 28 |
| unique_candidate | 1 |

`fills_located` is 0 on every order row. All 18 exam runs show the same picture.

## Leads (unconfirmed, start here)
1. **Tape counters.**
   - `reset:asset_venue_time_reversal` = 25,959 and `price_change_unknown_state` = 5,172,262. These suggest per-asset book state is repeatedly reset in the tape ordermatch reads.
   - Compare these counters for the same hours on the original sealed tape, without the harness rewrite. If they are much smaller, the harness's public-tape writer is creating the reversals, for example by inserting the simulated orders' events out of venue-time order.
2. **`orders: rows_not_verified` = 6,098.** That is every public fill row of the subject. Check whether the harness's public Goldsky rows carry what ordermatch's verification expects.
3. **Clock offset.** In truth orders, `land_ms − created_ms` is negative in 1.4% of orders (p50 +218 ms), and `placed_tw_ns` runs about 4.5 s after `placed_venue_ms` on the first matched row. This is probably minor, but confirm that the simulated venue clock and receive clock are consistent.

## Rules for the fix
- Fix the cause, not the counters. Add a regression test that fails at 9eac081 and shows ordermatch observing a simulated maker order that the truth says landed.
- **Do not read or run anything on tape outside 2026-11-26 06:00–12:00.** The rerun's tape window is chosen and sealed by the lead and must stay unseen.
- Frozen files (CLAUDE.md scoring freeze) stay untouched. Build on top of PR #9 (`1071908`): it also edits `ordermatch.py`.
