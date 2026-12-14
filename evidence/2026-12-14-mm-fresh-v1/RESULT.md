# Fresh market maker v1: holdout result (one look) — KILL

Prereg: `evidence/prereg/2026-12-14-mm-fresh-v1.md` (commit ff79410, pushed before the run).
Code: `mm/mmx/*.py`, `code_sha256()` = `f2d7dd40279ef415a7df7097a77bc5f56bbb29d159f4915261cdebb49b6dbbcf`,
working tree clean at ff79410 when run. (The runner's JSON output omits the hash field: an edit meant to
add it did not apply. The hash above was computed from the files that ran.)

Holdout = BTC 5m and 15m windows fully inside [2026-11-26T10:00Z, 2026-11-26T20:00Z): 160 windows, 0 excluded.

| run | P&L | 90% CI (window bootstrap) | contracts | c/contract | without best 5 | 30-s markout |
|---|---|---|---|---|---|---|
| headline (100 ms, fee 0) | **-$97.0** | [-$190.8, -$5.9] | 8,424 | -1.15 | -$139.2 | -$41.9 |
| combined stress (250 ms, fee 0.5 c, cross needs print) | -$117.0 | [-$218.5, -$15.2] | 9,481 | -1.23 | -$167.9 | -$69.6 |
| DEV, same frozen point (for reference) | +$294.9 | [+$154, +$434] | 8,308 | +3.55 | +$164 | +$173 |

Fills by source, headline (contracts, edge vs settlement c/ct): prints at our price 1,315 (+0.41),
prints through 2,899 (-1.54), book-through 4,211 (-1.37). Mean |end inventory| 6.8 contracts.

## Verdict

Rule 1 applies: headline P&L <= 0, so **KILL**. The 90% interval also excludes zero on the losing side.
No parameter is changed on the holdout and no re-run is reported as a test.

## What this says

- The DEV edge (model tilt with a wide, volatility-scaled spread) was a fit to DEV, about 115 configurations
  deep, and did not carry to the next 10 hours. DEV P&L leaned on a few big-move windows
  (the top 10 gave 95% of the gross for an earlier variant); the holdout had no such windows (best window +$11).
- Facts that stand (they do not depend on the quoter): the settlement rule (60-s averages, 160/160),
  index-feed timing, spot-index alignment, and that the book mid beats the spot model on outcomes.
- The holdout hours are now spent for this family. Any new quoter idea needs DEV-only design and
  tape recorded after 2026-12-14 for its test.
