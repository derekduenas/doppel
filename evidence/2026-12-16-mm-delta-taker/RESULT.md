# Delta-gated latency taker on PM US BTC windows (design data only)

Date: 2026-12-16. Simulation on recorded data (DESIGN2, 61 hours, 2026-11-28 to 12-02).
No orders were sent. No sealed period was opened. DESIGN2 was already used to design the
fixed 3 bp trigger, so nothing here is out-of-sample.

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
