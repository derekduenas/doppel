# Coin Race (KXCRYPTOLEAD15M): data split, written before any price or result is requested (2026-12-17)

## The market

Kalshi series KXCRYPTOLEAD15M, "Coin Race 15 minutes": every 15 minutes, five binary markets, one
each for BTC, ETH, SOL, XRP and HYPE, on which coin has the highest return over the window. Return
= ending price over starting price, each a 60-second average of the CF Benchmarks rate before the
start and the end of the window, rounded to three decimals of a percent. Ties split $1. Mutually
exclusive event. Whole-cent prices. Fee type quadratic, multiplier 1 (7 c x p x (1 - p) per
contract for a taker).

## Why it is a candidate

The single-coin 15-minute windows were mispriced against a spot-only model from May to August 2026
and repaired by November (`evidence/2026-12-16-mm-minute-model/RESULT.md`). This contract opened on
2026-08-20, needs the joint distribution of five coins, which a single-coin model does not give,
and trades 130,000 to 880,000 contracts a day. The same work has a chance here. It may equally be
priced by the same firms with a proper joint model: no result is assumed.

## What has been read so far

Close times and contract counts of market records (to learn the extent: 25,895 markets in the
historical tier from 2026-08-20, 32,825 in the live tier from 2026-10-10), the contracts traded
per day, the rules text and the titles of one open event. No price, quote, candle or result.

## Sets (window close, UTC)

- **PRE**, spot only: 2026-09-02 to 2026-10-10. The joint law is fitted here on synthetic windows
  cut from Binance 1-second prices. No Kalshi data from PRE is used until ARCHIVE is opened.
- **DISCOVERY**, free: after 2026-10-10 00:00 to 2026-11-03 00:00. Models and rules are chosen
  here. Everything reported from it is selected and will shrink.
- **TEST-RECENT**, sealed: after 2026-11-03 00:00 to 2026-11-25 22:00, and after 2026-12-08 12:00
  to 2026-12-12 00:00.
- **SPARE**, sealed, decides nothing: after 2026-11-28 03:00 to 2026-12-03 00:00.
- **ARCHIVE**, sealed reserve: 2026-08-20 to 2026-10-10 (historical tier).
- **Never requested:** 2026-11-25 22:00 to 2026-11-28 03:00 and 2026-12-03 00:00 to
  2026-12-08 12:00 (closed in earlier BTC work), and 2026-12-12 onward (kept for a forward test).

A sealed set is requested only after an amendment with frozen rules, a test statistic and pass
marks is committed and pushed. One look per set. Coverage counts may be printed first.

## Fixed in advance

- Cluster for every statistic: the 15-minute event (all five markets and all minutes together).
- The test statistic will be the mean result per contract after fee, raw, with a slot-cluster
  bootstrap-t p-value, as in the minute-model study.
- Spot is used with a 1-second lag and the spot-gap rule of the minute-model study.
- A rule must pass on TEST-RECENT to be called a finding. A pass on ARCHIVE alone is not one.
- A sum-of-prices rule (buy all five when the asks sum below 100 c less fees) needs no model; if
  DISCOVERY shows it, it is frozen and tested like any other rule.
