# Can we arrive 20 to 60 ms after the Binance trade? No.

Date: 2026-12-16. Measurement on design data (DESIGN2, 2026-11-28 03:00 to 2026-12-03 00:00 UTC).
No orders were sent and no sealed period was opened.
Scripts: `eventstudy.py`, `eventstudy_capture.py`, `eventstudy_split.py`, `clock_floors.py`.
Outputs: `eventstudy.txt`, `eventstudy-split.txt`, `clock-floors.txt`.

## What was measured

For each of 10,476 delta-taker signals, time 0 is the Binance trade's own timestamp (the `T`
field, trade time). In 10 ms steps I recorded each venue's price move and, at PM US book
timestamps, whether a quote the rule would take was still there.

## Result

| Kind of move | Share of signals | When the takeable quotes disappear (after the Binance trade) |
|---|---|---|
| One Binance order moves the price at once | 17% | 52% at 0 ms, 39% at +40, 23% at +50, 13% at +60, 5% at +70 |
| Binance move builds over 15 to 60 ms | 33% | 42% at 0 ms, 20% at +20, 7% at +40, 1% at +50 |
| Coinbase moved first (0.3 bp or more in the 130 ms before) | 16% | 4% left by -40 ms; gone before the Binance trade happens |

- Coinbase's own trades react to a clean Binance move at +50 to +60 ms (0.07 bp at +40 ms,
  0.64 bp at +60 ms). PM US quotes are pulled over the same 40 to 70 ms.
- Our Ohio host receives the Binance trade at +66 to +68 ms. An order then needs 13 to 43 ms
  more. We arrive at +79 to +111 ms.
- So the quotes are gone before the Binance trade has reached us, and before we could send.

## Clock check (`clock-floors.txt`)

The answer turns on tens of milliseconds, so the clocks matter.
- Binance trade time to the New York recorder: fastest 0.1% of messages 82.1 to 82.6 ms in every
  hour sampled. Stable to half a millisecond.
- Coinbase trade time to New York: fastest 6.7 to 7.5 ms.
- PM US book stamp to New York: fastest 14 ms, 1st percentile 20 ms. With a 4 to 5 ms network
  path, the PM US stamp cannot be more than about 10 ms behind true time.
- Binance aggregates trades by their trade time `T`, not the event time `E` (`mm/mmx/extract.py`).

## Why 20 to 60 ms is out of reach

The straight-line distance from Tokyo to northern Virginia is about 10,900 km. Light in fibre
covers that in about 54 ms on a perfect path. Coinbase reacting at 50 to 60 ms means some firms
have a route close to that limit. AWS between Tokyo and Ohio takes 66 ms. Reaching PM US at
50 ms would need a dedicated trans-Pacific low-latency line, a host beside the PM US engine and
a direct order connection (FIX, Tier 2 only). Even then we would tie with the firms already
there, for a prize measured earlier at $2,300 to $3,500 a day shared between all of them
(`evidence/2026-12-15-mm-speed/RESULT.md`).

The moves that start in the US (16%) cannot be won from the Binance feed at all: PM US reprices
when Coinbase moves, 50 to 70 ms before the Binance trade.

## Not checked

- Where the PM US matching engine is hosted.
- Whether Binance's `T` stamp is itself a few ms late. It would shift every venue equally and
  would not change the comparison with our own receive time.

## Added 2026-12-16: trigger on Coinbase's order book instead of trades (`instant-coinbase-book.txt`)

Question: would a server beside Coinbase, firing on Coinbase book moves, be inside a paying window?
Same exact-instant replay (`instant.py cbl2 trig=cbl2 binms=10`), DESIGN2, 61 hours, simulation.
Trigger: Coinbase best bid/ask mid moves 0.5 bp or more in 50 ms after a quiet half second, stamped
at Coinbase's own time. 7,236 signals (2,847 a day). Dollars a day at the 5-second mark, full fee:

| Order arrives after the Coinbase stamp | $/day (5 s mark) | $/day (settlement) | t (settlement) |
|---|---|---|---|
| 0 to 10 ms | +244 | +811 | +0.5 |
| 10 to 20 ms | −167 | −3,551 | −2.3 |
| 20 to 30 ms | −329 | −1,779 | −1.1 |
| 30 to 200 ms | −188 to −956 in every bin | mixed | −1.3 to +0.5 |

Nothing to win from 10 ms on, and about nothing inside 10 ms. This matches the Coinbase trade
trigger (`instant-coinbase.txt`), which was negative from 0 ms.

Limit: the recorded Coinbase book feed is batched. Only 4.8% of consecutive mid changes are under
40 ms apart (5th percentile 40.6 ms, 25th 54.6 ms), so a stamp can be up to about 50 ms after the
real book change. The test therefore does not cover the first 50 ms after a true book change.
That needs an unbatched book feed, which we have not recorded.
