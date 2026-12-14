# Who earns as a maker on PM US BTC Up/Down windows? (public prints, no strategy)

Code: `mm/mmx/pie.py`. Every print has a resting maker on the other side of the taker. Per contract,
qty-weighted, cents:
- `spread` = side x (mid before - price);
- `mkH` = side x (mid H seconds later - price);
- `settle` = side x (settlement - price).

Prints are placed at their execution time, min(tradeTime, receive), because PM US delivers some prints
seconds late (doppel probe E33). The mid before is the last book received strictly before that time.
CIs resample whole windows. The PM US maker fee is 0 per the repo's venue notes (not reconciled to statements).
About a quarter of executions never print (E31); they are not in these tables.

| | DEV (179 windows) | spent v1 holdout (160 windows, diagnosis only) |
|---|---|---|
| contracts printed | 21.8 M | 13.0 M |
| maker gross vs settlement | +0.91 c/ct, CI [+0.28, +1.47], ~$198k | +0.55 c/ct, CI [-0.42, +1.48], ~$71k |
| maker 30-s markout | +1.32 c/ct | +0.88 c/ct |

By distance of the fill from the mid before it (c/ct, 30-s markout / settlement):

| distance | DEV | spent holdout |
|---|---|---|
| 0.5 (touch, 1-tick book) | +0.54 / -0.52 | +0.17 / -0.67 |
| 1.0 | +1.07 / +0.88 | +0.48 / +0.99 |
| 1.5 | +0.92 / +0.14 | +1.28 / +1.56 |
| 2-2.5 | +2.00 / +2.03 | +1.26 / +0.94 |
| 3-4 | +2.76 / +2.96 | +1.61 / +1.50 |
| >4 | +7.65 / +7.47 | +2.03 / +1.98 |

## What it says

- There is a maker pie, and it sits behind the touch, paid by takers who sweep the book. At the
  touch on a 1-tick book, makers lose against settlement.
- **We could not capture it in replay** (`evidence/2026-12-14-mm-v2-design/RESULT.md`). A resting
  quote is also filled when the whole market moves, and the incumbents pull first. The money goes to
  whoever sees the move first and cancels fastest.
- The spent-holdout column is diagnosis only. Those hours cannot test anything designed after this note.
