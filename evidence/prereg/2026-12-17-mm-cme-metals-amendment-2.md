# Amendment 2: is there a maker pool at the open of gold windows? One look on the TEST tape

Date: 2026-12-17. Written before any trade of the TEST period was requested.

## Where the hypothesis came from (DISCOVERY tape, every third window; `mtape-DISCOVERY.txt`, `mtape-checks.txt`)
On 2.9 million October trades, takers lost 0.30c a contract before fees against settlement
(t -2.1), so resting orders as a group earned about $115,000 a day. The loss was concentrated in
the first minute of each window: -2.26c a contract (t -2.7; -3.7 clustered by trading day), on
about 18,500 contracts a window at a median price of 49c. This was found by exploration.

## Frozen hypothesis H-OPEN
Statistic: sum over trades of (taker's settlement value - price the taker paid) x contracts,
divided by the sum of contracts, over all public trades of KXGOLD15M windows with more than 840
and at most 900 seconds left at the trade's `created_time`. Before fees.
Sample: TEST (window close 2026-11-03 00:00 to 2026-12-17 00:00 UTC), every third window in
close-time order starting with the first (`mtape.py`, STEP 3).
Test: window-clustered studentized bootstrap of that ratio, one-sided for "takers lose",
200,000 resamples, seed 1. Pass: p <= 0.005.

## What a pass would and would not mean
- A pass shows that orders resting at the open of gold windows were still paid as a group in
  November and December. It is a statement about all makers together.
- It does not show that we could earn any of it. A new maker joins the back of the queue and is
  filled more when the price is about to move. That needs a replay on the recorded order book
  (Ohio records it from 2026-12-17) and its own frozen test.

## Disclosure
The TEST candles were opened once for rules G1 and G2 (signals with 180 to 840 seconds left on
90-98c favourites). No trade record and no first-minute figure of TEST has been seen.

## Reported beside it
Whole-tape taker result; after the first minute; the two halves of TEST; fees paid.
