# Prereg: delta-gated taker, one look on fresh days

Written 2026-12-16, before any data from 2026-12-16 onward has been read by me.

## Frozen rule
`evidence/2026-12-16-mm-delta-taker/deltatake.py` as committed with this file: kappa 1,
margin 2c, cap 100, moves >= 0.5 bp, PM US 5m and 15m, Binance USDT-M perp trades, full 2027
fee. Only the data paths and the date range change.

## Data
Full UTC days 2026-12-16 to 2026-12-20 from the Apex export (PM US 5m/15m books, Binance perp
trades, index for settlement). A day missing more than 2 hours of any stream is dropped and
named. No other period is opened.

## Primary measure
15m and 5m together, order arriving 95 ms after the Binance trade on its exchange clock,
P&L marked to the mid 5 s later, per 15-minute block.

## Pass (all three)
1. Lower bound: mean per block > 0 with t >= 1.65.
2. Upper bound: t >= 3 and positive on at least 4 of the 5 days.
3. At least 300 upper-bound orders.

## Fail
Lower-bound mean <= 0, or upper-bound t < 2. Anything else is "inconclusive".

## Secondary (reported, not decisive)
80 and 110 ms; settlement P&L; cap 500; 15m and 5m apart; the fixed 3 bp rule on the same days.

## What a pass unlocks
A request to the owner for a tiny live test, and a shadow run of this rule on Ohio. Nothing
else. No retuning after the look.
