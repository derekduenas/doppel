# Disclosure: reference data inside sealed period TEST2b was read

Date: 2026-12-15. Written by the research agent on `claude/mm-fresh`.

## What happened

The Ohio build (repo `atlas-omega`, commit `499f43a`) checked that its Rust trigger matches
`evidence/2026-12-15-mm-speed/jumpdef.py`. For that check it replayed Coinbase BTC-USD spot
trades from the Apex archive for 2026-12-07 00:00 to 2026-12-08 04:00 UTC. That span lies
inside TEST2b (2026-12-06 00:00 to 2026-12-08 12:00 UTC), which the mm-fresh
preregistrations list as sealed. The Ohio build had not been told which periods are sealed.

## What was seen

- Coinbase spot trades only: 2,892,667 trades, one gap of 63 minutes.
- Trigger counts on those trades: 24,955 at 1 bp, 7,543 at 2 bp, 2,987 at 3 bp.
- These counts were reported to the owner and to me.

## What was not seen

No PM US or Kalshi book, trade print, price or outcome from TEST2b was read, by that build or
by me. No profit, fill or win rate for any rule on TEST2b exists.

## Consequence for any later test on TEST2b

- The counts show how active BTC was on that day. A rule whose design or expected sample size
  could have been influenced by that must say so in its preregistration.
- Any preregistration that uses TEST2b must cite this file.
- TEST2b otherwise stays sealed. K-TEST and the rest of SEALED-A are unaffected.

## Prevention

Both builds have been given the closed list: 2026-11-27 01:00 to 2026-11-28 03:00 UTC and
2026-12-03 00:00 to 2026-12-08 12:00 UTC. Offline checks use 2026-11-28 03:00 to
2026-12-03 00:00 UTC (DESIGN2) or data recorded from 2026-12-15 onward.
