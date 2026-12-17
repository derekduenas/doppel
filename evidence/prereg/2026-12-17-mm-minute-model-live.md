# Live paper test of the minute-level rule with order-book depth (2026-12-17)

Follows `2026-12-16-mm-minute-model-amendment-1.md`. Written after the ARCHIVE-B look
(`evidence/2026-12-16-mm-minute-model/archive-b/test-ARCHIVE-B.txt`, commit `0d13501`) and before
the FORWARD and SPARE looks of that amendment were run. Nothing here changes those looks.

## Why

The archive result is a statement about one contract bought at the closing quote of a one-minute
candle. A candle carries no size. 58% of R1's entries were at sub-penny prices, and the same
trades entered at the worst quote of the following minute lose 0.79 c. Whether the quote can be
hit for real size a fraction of a second after the minute mark is not known and cannot be learned
from any data Kalshi serves after the fact. Only a recording of the live book answers it.

## Data

- Kalshi order book for every open market of KXETH15M, KXSOL15M, KXXRP15M, KXDOGE15M, KXBNB15M,
  KXHYPE15M: `orderbook_snapshot` and `orderbook_delta` messages and the `trade` channel, raw,
  with the recorder's receive time in nanoseconds, sequence-checked per subscription (a gap means
  resubscribe for a fresh snapshot). Recorded by the Ohio host. Record only: no orders, no order
  transport in the process.
- Spot: Binance 1-second closes from the public archive, the same source and code as the study
  (HYPE from futures trades), used with a 1-second lag.
- Outcomes and strikes: Kalshi market records (`result`, `floor_strike`).

## Period

LIVE = the first 28 complete UTC days after the recorder's first complete day. The start date is
written into an addendum to this file, with the recorder's commit, before any recorded price is
read. Until a look, only health counts are read from the recording: messages and bytes per hour,
gaps, resubscribes, markets seen. No price, size or outcome.

A depth survey may be run before LIVE starts or on days outside it: sizes resting at the best bid
and ask from public book snapshots, without outcomes and without any rule result. It decides
nothing.

## Law

`law.py fit` on the 38 days of spot ending the day before LIVE starts (the archive procedure,
unchanged). Its sha256 goes in the same addendum.

## Rules (numbers unchanged from amendment 1)

Decision at each minute mark T with 180 to 840 s left. The book is the last state received at or
before T. Mid, bid and ask are the best prices in that state.

- **R1 (primary):** `{"name":"fav","lo":0.90,"hi":0.98,"gap":0.0,"tmin":180,"tmax":840}`.
- **R2 (secondary):** `{"name":"blend","c":[-0.0218,0.7226,0.3344],"margin":0.01,"tmin":180,"tmax":840}`.

## Paper order

For each signal, an immediate-or-cancel limit order for N contracts at the signal's taker price q
(the price seen at T), assumed to reach the book 250 ms after T. It fills against the size
resting at q or better in the last book state received at or before T + 250 ms, best price first,
and the rest is cancelled. No fill if nothing rests at q or better by then. Fee: 7 c x p x (1 - p)
per contract at each fill price, summed over the order and rounded up to a whole cent. Result of
a signal in dollars: filled contracts x (settlement - price) - fee; zero if unfilled.

Primary size N = 100. Sizes 10 and 500, and arrival at 50 ms, 1 s and 5 s, are description.

## Test

Statistic: mean dollars per R1 signal at N = 100, unfilled signals counted as zero. Slot-cluster
bootstrap-t, one-sided, 200,000 resamples, seed 1 (`rules.boot`).

Two looks, both fixed in advance:

1. After day 14: **pass** if the mean is above zero with p <= 0.003. **Stop and fail** if the
   mean is at or below zero. Otherwise continue.
2. After day 28, on all 28 days: **pass** if the mean is above zero with p <= 0.009. Otherwise
   **fail**.

Chance of a false pass over both looks: at most 0.012.

Power, from the archive (about 79 slots with an R1 trade per day, t 9.0 on 9,677 slots): if the
full archive edge survives at 100 contracts with every signal filled, the expected t is about 3.0
at day 14 and 4.3 at day 28. At half the edge, 1.5 and 2.1: a fail. So this test can confirm an
edge close to the archive's and cannot confirm a much smaller one. A fail labelled "underpowered"
is written if fewer than 1,500 slots have a signal over 28 days.

## What a pass means and does not mean

A pass is the label "paper pass at 100 contracts with recorded depth". It is still paper: a
recorded book does not react to our order, and other takers who fire on the same quote are in the
recording only if they were faster than 250 ms. After a pass, the next step is a founder decision
on a small real-money pilot within written limits. No order of any kind is placed by this test.

A fail ends R1 and R2 as taker rules. Nothing is re-fitted on LIVE and re-tested on LIVE.

## Description lines (not tests)

Share of signals filled in full, in part, not at all; size resting at q at T and at T + 250 ms;
result per filled contract; result by coin, by time left, by spread, by sub-penny or whole-cent
entry; R2 scored the same way; how long the signal quote lived after T; the same signals scored
the candle way (one contract at the quote seen at T) for comparison with the archive.

## Code

`live.py`, committed before the day-14 look and run first on a synthetic recording with a known
answer. The scoring path for signals is `rules.signals`, unchanged.
