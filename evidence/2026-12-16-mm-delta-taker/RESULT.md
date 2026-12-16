# Delta-gated latency taker on PM US BTC windows: DEAD at our speed

Date: 2026-12-16. Simulation on recorded design data (DESIGN2, 61 hours). No orders were sent.
No sealed period was opened.

## Verdict after the red team (same day)

The first write-up below reported +$2,114 a day at the upper bound and +$125 at the lower
bound for an order arriving 95 ms after the Binance trade. **Both numbers were wrong in our
favour. The rule earns nothing at our arrival time.**

What broke it:

1. **The PM US book feed is a roughly 100 ms snapshot, stamped when it is published.** After a
   trade, the next book stamp follows a median 43 ms later (5th-95th percentile 0-94 ms), and
   only 5% of book stamps coincide with a trade. So "the book in effect at arrival" is a
   picture up to 100 ms old. The upper bound was filling against quotes that had already gone.
2. **Exact-instant estimator** (`instant.py`, `instant-binance.txt`): take only orders that
   would arrive exactly at a book stamp, where the book is known, and pool by time since the
   Binance trade.

   | Arrive after the Binance trade | Signals with anything to take | $/day at 60 s | $/day at settlement |
   |---|---|---|---|
   | 0-20 ms | 39% | +1,720 | -305 |
   | 20-40 ms | 26% | +1,107 | +2,765 |
   | 40-60 ms | 11% | +1,188 | +1,878 |
   | 60-80 ms | 2% | -349 | -271 |
   | 80-100 ms | 2% | 0 | -627 |
   | 100-120 ms | 1% | +187 | -21 |

   The stale quotes are gone within about 60 ms. We arrive at 79-111 ms.
3. **Lower bound** (`redteam-strict.txt`): with the venue clock taken from the exchange stamp
   and no 100 ms clip, the lower bound at 95 ms is -$74 a day at 5 s and -$291 at settlement.
   The independent review also found the lower bound counted better prices and new size in the
   next snapshot (7.2% of events), which flattered it further.
4. **The 5 s mark flattered everything.** Upper-bound profit fell from +2,114 at 5 s to +1,443
   at 30 s and +1,206 at settlement.
5. **Vanished quotes were cancelled, not taken.** PM US trade prints after our arrival add 10
   orders to the lower bound's 310 (`redteam-base.txt`, "prints").
6. **The quoted setting was the best of six** on the lower bound (review, item 1).

Checks that passed: flipping the sign loses heavily; acting 5 s late loses the fee and spread
with no drift; no look-ahead was found in the signal. The model's predicted shift is right in
size (realised 5 s move = 1.4 x predicted, 1.0 x for a Coinbase trigger).

The same stale-snapshot flaw is in the "high bound" of the 2026-12-15 speed study
(`jumptake.py`) and in any shadow test that fills against the displayed book. Low bounds and
the trade-print race table in that study are not affected.

## Other ideas tested the same day (all design data, all fail)

- **Final-minute extension** (T = s/3 inside the last 60 s; `redteam-last60.txt`): the formula
  holds there (realised 1.66 x predicted) but it is the same race.
- **Coinbase trigger** (`instant-coinbase*.txt`): negative at every arrival time from 0 ms.
  By the time Coinbase prints, PM US has repriced.
- **Re-quote after the move** (`requote.py`, `requote-110ms.txt`): post inside the gap makers
  leave, maker fee 0. About 50 quotes a day find room; -$28 to +$56 a day, t below 1.

The review is in `adversary-review.md`.

---

## Original write-up (superseded)

## The rule

A window pays 1 if the 60 s index average before the end beats the 60 s average before the
start. With p the market's own price, s the per-second volatility and T the effective seconds
left, a log move r in Binance shifts fair value by

    dP = phi(Phi^-1(p)) * r / (s * sqrt(T)),    T = max(seconds_left - 40, 10)

The taker fires when the predicted shift pays for the trade, and sends one immediate-or-cancel
limit order that takes every level passing

    kappa * |dP| - fee(price) - |price - mid| >= margin

- r: trade price against the last price 50 ms earlier, after 500 ms of quiet (as jumpdef.py),
  with no fixed bp threshold; moves under 0.5 bp ignored; one order per window per second.
- p: PM US mid 200 ms before the move. s: std of 1 s Binance returns over the trailing 900 s.
- Fee: full 2027 rate, 0.0695 p (1-p). Windows priced 5-95c, from 20 s after the start to
  60 s before the end.

Two differences from the fixed 3 bp rule (S1): the trigger is in cents of predicted repricing,
so a small move near the strike late in a window counts and a large move in a decided window
does not; and the order carries a price limit, so a quote that has already repriced is not
bought.

## Result at our arrival time (kappa 1, margin 2c, cap 100, 15m + 5m, 5 s mark, full fee)

| Arrival after the Binance trade | Upper bound $/day | Lower bound $/day |
|---|---|---|
| 80 ms | +2,718 | +145 |
| 95 ms | +2,114 | +125 |
| 110 ms | +1,457 | +117 |
| 135 ms | +713 | +80 |

Fixed 3 bp rule at 95 ms on the same data: upper +512, lower -42.

- Upper bound: fill against the book in effect at arrival in venue time. t = +6.6 (15m),
  +10.2 (5m) at 95 ms; positive on 4 of 5 and 5 of 5 days.
- Lower bound: fill only against what the next snapshot (about 100 ms later) still offers.
  t = +0.7 (15m), +2.1 (5m); positive on 3 of 5 days each.
- About 11% of upper-bound orders have anything left in the next snapshot. The truth is
  between the bounds and this data cannot say where.
- Edge per contract is steady across arrival times (about 2-3c at the upper bound). What
  falls with delay is the quantity still there.

All six settings (kappa 1 or 0.5, margin 1, 2 or 3c) and both caps are in
`delta-taker-cap100.txt` and `delta-taker-cap500.txt`. Every setting has a positive upper
bound at every arrival time; lower bounds at 95 ms range from -$5 to +$96 a day per window
type at cap 100. At cap 500 the upper bound is about $7,900 a day and the lower about $310.

## What is not established

- Selection: six settings were run and one is quoted. They agree in sign, but the data had
  already been used for this family.
- Clocks: the upper bound trusts Binance and PM US exchange timestamps to a few ms.
- Settlement P&L agrees in sign at the upper bound but is noisy (t 0.8 to 2.7).
- 61 hours. No out-of-sample look yet.
