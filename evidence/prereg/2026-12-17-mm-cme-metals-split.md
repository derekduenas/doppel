# Pre-registration: data split for Kalshi 15-minute gold and silver markets

Date: 2026-12-17 (written before any price, strike or result of these series was requested).
Scope: KXGOLD15M and KXSILVER15M ("price up in next 15 mins?"). Research and paper only; no orders.

## Why
Kalshi lists 15-minute up/down markets on gold, silver, oil, natural gas, copper, FX pairs,
Treasury yields and the S&P 500. Their underlyings are priced on CME Globex, which our Ohio host
now receives about 6 ms after the exchange. Gold alone traded 33 to 48 million contracts a day
on the eight days sampled. None of these series has been studied by me.

## What I have read so far (all of it)
- The series list for the Financials and Commodities categories (ticker, title, frequency, fee).
- Contracts traded and number of markets per series on 2026-12-16, and for seven series on
  seven other days (2026-10-12, 11-02, 11-16, 12-01, 12-08, 12-12, 12-15).
- Rules text, price-level structure and open/close time of one open market each for gold,
  EUR/USD and WTI. Settlement: Pyth 1-minute candle close at the window end against the close
  at the window start; point prices, not averages. Fee type quadratic, multiplier 1.
- One close time from the historical tier per series (2026-10-16).
No price, strike, settlement value or result has been requested.

## Sets (by window close time, UTC)
| Set | Dates | Status |
|---|---|---|
| DISCOVERY | 2026-10-12 00:00 to 2026-11-03 00:00 | free for exploration |
| TEST-A | 2026-11-03 00:00 to 2026-11-24 00:00 | sealed |
| TEST-B | 2026-11-24 00:00 to 2026-12-17 00:00 | sealed |
| ARCHIVE | before 2026-10-12 00:00 | sealed |
| FORWARD | from 2026-12-17 00:00 | sealed; live paper only |
PRE (underlying price only, for fitting a price law): the 38 days before DISCOVERY.

Underlying price for modelling: Binance USD-M XAUUSDT and XAGUSDT perpetual trades (free public
files), used as returns since the window start. The settlement source itself (Pyth) is not free
at history resolution; Kalshi's own settlement values give it at 15-minute marks.

## Rules of the study
- Nothing from a sealed set is downloaded, decoded, counted or plotted until a rule is frozen
  in a committed and pushed amendment. Code refuses sealed sets without an explicit flag.
- At most two rules are frozen. Each is scored at one contract, at the quoted price of the
  signal minute, after the taker fee 7c x p x (1-p).
- Cluster = 15-minute slot across both metals. Test statistic: studentized slot bootstrap,
  one-sided, 200,000 resamples, seed 1.
- A rule is a finding only if it passes TEST-A at p <= 0.0025 and has the same sign with
  p <= 0.05 on TEST-B. Every look is reported, pass or fail.
- Always reported beside the headline: entry one minute later, entry at the next whole cent,
  first signal per window only, by series, by week.
- All other CME-linked series stay untouched until an amendment names their free price source.
- Fill size cannot be known from candles. A pass here is a paper result at one contract.
