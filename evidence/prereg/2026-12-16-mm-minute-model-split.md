# Split: Kalshi 15-minute coin windows, minute-level outcome model (2026-12-16)

Written before any quote, price or result from the periods below is read. Counts of markets per
day were read to find which series exist and how far back (ETH, SOL, XRP, DOGE, BNB, HYPE; first
full day 2026-10-10). Nothing else.

## Question

Using everything public at a decision minute (Kalshi quotes, volume and open interest, strike,
time left, spot price, volatility, order flow on Binance, other coins), is there a rule that
earns money after fees as a taker or as a maker on Kalshi 15-minute windows, and does it hold on
a period it was not built on?

Where the idea came from: on ETH trades for 2026-12-09 to 12-12 (already seen) an all-variable
model did not beat the market price (Brier difference t -0.8) and YES settled 3.73 c below its
price (t -1.3). Neither is a finding.

## Data

- Kalshi public market records and 1-minute candlesticks (bid, ask and trade price per minute,
  volume, open interest) for KXETH15M, KXSOL15M, KXXRP15M, KXDOGE15M, KXBNB15M, KXHYPE15M.
  BTC windows are not tested here; BTC spot is used only as an input.
- Binance public archive: spot 1-second klines, and anything else public from the same archive.

## Sets (by window close time, UTC)

| Set | Period | Use |
|---|---|---|
| DISCOVERY | after 2026-10-10 00:00, to 2026-11-03 00:00 | free: any number of looks |
| VALIDATION | after 2026-11-03 00:00, to 2026-11-27 00:00 | not requested until rules are frozen in an amendment in this folder; one look |
| SPARE | after 2026-11-28 03:00, to 2026-12-03 00:00 | not requested; only under a further amendment |

Never requested for these series: 2026-11-27T00:00Z to 2026-11-28T03:00Z, 2026-12-03T00:00Z to
2026-12-08T12:00Z, 2026-12-12 to 2026-12-15 (reserved by the small-coin delay study), 2026-12-16
onward. The download script refuses VALIDATION and SPARE without an explicit flag.

## How a trade is priced (fixed now)

- Decision at the end of a 1-minute candle. Inputs: Kalshi fields of candles that have ended;
  outside data stamped at least 1 second before the decision.
- Taker: buy yes at that candle's closing ask, or sell yes at its closing bid. Fee
  7 c x p x (1 - p) per contract (orders of 100 or more; one-contract rounding is ignored).
- Maker: rest at that candle's closing bid (to buy yes) or ask (to sell yes) for the next minute
  only. Filled only if the next candle's lowest trade is strictly below the bid (highest strictly
  above the ask). Queue position is not modelled; fee 0 (series fee type `quadratic`).
- Held to settlement. One contract per signal.

## Test on VALIDATION (fixed now)

- At most 3 rules are frozen, each fully specified (inputs, weights, thresholds, side).
- Statistic: mean result per contract, standard error clustered by 15-minute slot across coins.
  Reported two ways: raw, and with the spot return from entry to settlement subtracted with a
  coefficient frozen in the amendment (a control that has zero mean and removes market direction).
- Pass: controlled mean above zero with t of 3.3 or more (3 rules, one-sided 0.0005 each), and
  raw mean above zero. Anything else is a fail and is reported as such.
- Expected result, stated now: fail. Earlier tests of this kind on BTC windows failed.

## Limits

- Candle closing quotes are a snapshot; size on offer is unknown.
- The maker fill rule is conservative on fills and blind to queue.
- Six coins move together; clustering by slot is the guard, and effective sample is smaller than
  the count of windows.
