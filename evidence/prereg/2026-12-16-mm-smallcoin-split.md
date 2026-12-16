# Split: Kalshi small-coin 15-minute windows, taker pay by delay (2026-12-16)

Written before any trade history for these series is downloaded.

## Question

On Kalshi 15-minute windows for ETH, SOL and XRP, are takers who trade in the direction of a
Binance move still paid, after the fee, when they arrive 100 ms or more after the move? On PM US
BTC the answer is no (quotes are gone in 40 to 70 ms). If stale quotes last longer on the
smaller coins, an arrival near 100 ms is early there.

## Data

- Kalshi public trade history (`/markets/trades`): exchange time, price, size, taker side.
- Kalshi public market records: strike, open and close time, result.
- Binance public archive, USD-M futures `aggTrades` per coin: exchange trade time.
- Both clocks are exchange clocks. No receive-time data exists for these series, so delays are
  exchange to exchange and carry the unknown offset between the two clocks.
- Fee: series records say `quadratic`, multiplier 1; charged as 7c x p x (1 - p) per contract.

## Sets

| Set | Period (UTC) | Use |
|---|---|---|
| DESIGN | 2026-12-09 00:00 to 2026-12-12 00:00 | free design work |
| REPLICATION | 2026-12-12 00:00 to 2026-12-15 00:00 | not downloaded until a rule is frozen in an amendment here; one look |

Never requested for these series: 2026-11-27T01:00Z to 2026-11-28T03:00Z, 2026-12-03T00:00Z to
2026-12-08T12:00Z, and 2026-12-16 onward.

## Disclosure

While checking that the series exist I saw, for each of BTC, ETH, SOL, XRP and DOGE, the ticker,
volume and result of the four windows closing 13:15 to 14:00Z on 2026-12-16, and five ETH trades
from one of them. No quotes. I also saw one window per coin (ETH, SOL, XRP) closing 15:30Z on
2026-12-09 (strike, result, trade count), which is inside DESIGN.

## What counts at the design stage

Nothing is accepted from DESIGN alone. A rule (trigger size, delay range, price range, coin) is
frozen in an amendment, with its pass mark, before REPLICATION is downloaded.

## Known limits, stated now

- Trades show only what was taken. Pay to takers at a delay proves a stale quote was there; it
  does not say how much more was there.
- Marking uses settlement (unbiased, noisy) and the volume-weighted trade price 5 to 30 s later
  (sharper, includes the half-spread of whoever took then).
- Our own arrival time on Kalshi after a Binance trade is not measured here. Binance to Ohio is
  66 to 68 ms; the Kalshi leg comes from Ohio's own probe.
