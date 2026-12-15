# Speed: what faster data and faster orders would buy on PM US BTC windows

Date: 2026-12-15. Measurement and replay on recorded design data (DESIGN2, 2026-11-28 03:00 to
2026-12-03 00:00 UTC, 57 to 61 hours with complete feeds; K-DESIGN, 5 hours, for Kalshi). No
orders were sent, no sealed period was opened, and no rule is proposed for a sealed test here.
Prompted by a proposal to add a Tokyo relay for Binance and a Virginia server.

## Verdict

1. **Speed decides the taker trade, and we are late today.** After a sharp move, real takers hit
   PM US 20 to 65 ms after Binance crosses the threshold, at or just before Coinbase's own move.
   The ones inside 65 ms earn about $1,700 a day between them after the full taker fee. We see
   the move in New York about 85 ms after it happens.
2. **A Tokyo relay would put us at the back of that race, not in it.** It delivers Binance at 72
   to 78 ms, so an order lands at about 80 ms. Firms arriving at 65 to 95 ms earn about $380 a
   day between them, all of it on 5m windows; on 15m windows they lose. Our public Binance feed
   already arrives at 82 to 85 ms, so the relay saves about 10 ms.
3. **The whole prize is modest.** Every taker trading with these moves earns $2,300 to $3,500 a
   day in total on BTC, and most of it goes to whoever is there in the first 65 ms.
4. **Speed does not rescue a maker at the best price.** With a 2 ms view and 2 ms orders, first
   in the queue, and a guard on a feed no one can have (Binance with zero delay), the maker
   still loses 0.15 to 0.33 cents a contract. The Kalshi guard stays at break-even.
5. **The number we most need is not in any recording:** our order send-to-acknowledge time on
   PM US. `ASKS.md` has the test; it needs the owner's approval.

## 1. How old each feed is when it reaches New York (`feed-delays-*.txt`, `mmx.feedlag`)

Receive time minus the venue's own timestamp, ms. Floor = 0.1st percentile.

| Feed | Floor | Median | 90th pct |
|---|---|---|---|
| Coinbase order book | 4 | 7 | 19 |
| Coinbase trades | 7 | 19 | 106 |
| Kalshi book (5 hours) | 14 | 22 | 30 |
| PM US book snapshot | 18 | 50 | 119 |
| PM US trade print | 26 | 55 | 360 |
| Binance perp trades | 82 | 85 | 232 |

- PM US sends one full book about every 100 ms. The network to PM US is about 4 to 5 ms one way
  (9 ms warm round trip), so most of the 18 to 50 ms is inside the venue's publishing path or
  its clock. A closer server cannot remove it; only a different feed from the venue can.
- The Binance floor of 82 ms is close to the physical limit for Tokyo to New York. The slow
  tail (232 ms at the 90th percentile) is the only part a relay could clearly improve.

## 2. What happens after a sharp Binance move (`jump-response-*.txt`)

Trigger (`jumpdef.py`): the Binance perp price is 3 bp or more away from where it was 50 ms
earlier, after 500 ms of quiet. Time 0 is the trade that crosses the threshold, so it is a moment
at which a trigger could really fire. 1,532 events; PM US rows use the 224 with a live 5m window
priced 20 to 80 cents. Average signed response:

| ms after the trigger | 0 | 30 | 40 | 50 | 60 | 70 | 100 | 150 | 300 | 1,000 |
|---|---|---|---|---|---|---|---|---|---|---|
| Binance, own clock (bp) | 3.5 | 3.9 | 4.0 | 4.1 | 4.1 | 4.1 | 4.1 | 4.2 | 4.3 | 4.2 |
| Coinbase, own clock (bp) | 0.5 | 0.8 | 1.2 | 2.0 | 3.0 | 3.6 | 4.0 | 4.1 | 4.2 | 4.2 |
| PM US 5m mid, venue clock (cents) | 1.2 | 1.7 | 1.9 | 2.1 | 2.6 | 3.3 | 4.7 | 8.2 | 11.0 | 11.9 |
| Binance as we receive it (bp) | 0.0 | 0.0 | 0.1 | 0.3 | 0.6 | 0.9 | 3.5 | 4.0 | 4.2 | 4.2 |
| PM US mid as we receive it (cents) | 0.7 | 1.1 | 1.2 | 1.3 | 1.4 | 1.7 | 2.9 | 5.5 | 10.5 | 12.0 |

- Coinbase reprices between 40 and 70 ms (half-way at 50 to 60 ms). The PM US book does most
  of its move between 100 and 300 ms (half-way at about 130 ms). We see half of it at about 170 ms.
- About a tenth of the Coinbase and PM US response is already there before the trigger, so some
  moves start elsewhere or are visible earlier than a 3 bp threshold.

## 3. Who wins the race today (`jump-race-*.txt`)

Public PM US prints around the same events: takers trading with the move. Contracts per event,
result per contract against the mid 5 s later after the full taker fee, and dollars a day for
all of them together.

After the Binance trigger (377 events on 15m windows, 224 on 5m):

| ms after the trigger | 15m | 5m | All firms, $/day |
|---|---|---|---|
| 10 to 40 | 26 contracts, +0.4 to +6.6c | 50, +4.8 to +8.1c | +$133 + $294 = +$427 |
| 40 to 50 | 27, +2.7c | 51, +13.7c | +$106 + $611 = +$717 |
| 50 to 65 | 45, +0.3c | 113, +5.9c | +$18 + $582 = +$600 |
| 65 to 80 | 18, -0.1c | 64, +4.3c | -$3 + $243 = +$240 |
| 80 to 95 | 11, -0.7c | 47, +3.7c | -$12 + $151 = +$139 |
| 95 to 110 | 3, -2.5c | 20, +4.3c | -$11 + $76 = +$65 |
| 110 to 135 | 7, -2.3c | 33, -3.5c | -$23 - $100 = -$123 |

After the Coinbase trigger (620 events on 15m, 379 on 5m), the burst is from 20 ms before to
10 ms after: 45 and 80 contracts per event in the 20 ms before (+2.6c and +6.7c), 21 and 73 in
the 10 ms after (+0.6c and +6.7c), then a tail.

- The fast takers are on PM US before Coinbase itself has crossed 3 bp. They are not waiting
  for Coinbase; they act on the Binance move, or on a smaller move than 3 bp.
- Outside the burst the flow is 0.5 to 3 contracts per 10 ms; inside it is 10 to 75.
- All takers trading with the move from -100 to +135 ms earn, after the full fee, $2,300 to
  $2,500 a day at 3 bp and $2,500 to $3,500 a day at 2 bp. That is the whole prize for this
  trade on BTC, for every firm together, on printed trades.
- Where we would stand: a relay puts an order on PM US at about 80 ms (the +$139 to +$240 rows,
  shared with whoever is already there). From New York today we arrive at 95 to 110 ms or
  later (the +$65 row, then losses). 15m windows pay nobody after 65 ms.

## 4. What a taker would get, by arrival time (`jump-taker-*.txt`)

Rule: when the trigger fires, take the best quote on PM US in the direction of the move, up to
100 contracts, window priced 20 to 80 cents. Result against the mid 5 s later, full taker fee.
Two bounds, because the recording cannot say who wins a race:

- **Upper:** we get the quote that is in the book at the venue when we arrive (we always win).
- **Lower:** we get only what is still offered at that price in the next snapshot (nobody else
  took it for about 100 ms).

Binance trigger, order arriving this long after the trigger trade (Binance's clock):

| Arrives after | What that means | Upper, 15m + 5m | Lower, 15m + 5m |
|---|---|---|---|
| 30 ms | not reachable from the US | +$415 + $612 = +$1,027/day | +$50 + $107 = +$157/day (t +2.5, +2.7) |
| 65 ms | best possible path | +$268 + $532 = +$800/day | +$6 + $41 = +$47/day |
| 80 ms | Tokyo relay plus a fast order | +$201 + $449 = +$650/day | -$10 + $29 = +$19/day |
| 95 ms | our feed today, 10 ms order | +$115 + $397 = +$512/day | -$50 + $8 = -$42/day |
| 110 ms | our feed today, 25 ms order | +$46 + $329 = +$375/day | -$83 - $18 = -$101/day |
| 135 ms | | -$79 + $219 = +$140/day | -$150 - $45 = -$195/day |
| 185 ms | | -$212 + $50 = -$162/day | -$222 - $76 = -$298/day |

The same from New York on our own clock (trigger = Binance as we receive it, by order latency):
0 ms: upper +$585, lower +$5. 10 ms: +$479, -$36. 20 ms: +$375, -$89. 40 ms: +$212, -$171.

Coinbase trigger, order arriving this long after the Coinbase trade that crosses 3 bp
(Coinbase's clock; a server beside Coinbase sees it about 2 ms later):
0 ms: upper +$1,494, lower +$31. 10 ms: +$1,288, +$17. 20 ms: +$1,131, -$17.
50 ms: +$727, -$161. 80 ms: +$282, -$268. Coinbase trades as we receive them in New York are
too late: at 10 ms order latency the upper bound is +$199 and the lower -$292.

- On paper the relay moves both bounds up by about $60 to $280 a day against today. Section 3
  is the reality check on that: firms that really arrive at 65 to 95 ms make about $380 a day
  between them.
- A Coinbase trigger never has a clearly positive lower bound, even at 0 ms, because the fast
  takers have traded before Coinbase crosses the threshold (section 3).
- The upper bound is positive on four of the five days and about zero on the fifth; about half
  of it comes from one day (11-30).
- With the 70% fee rebate (ends 2026-12-31) every figure is about 1 cent a contract better.
- Marked to settlement instead of the 5 s mid, nothing is statistically clear (t below 1 on 15m
  windows; up to +2.8 on 5m windows on the upper bound only).
- An earlier version of these tables counted time from the first trade of a move known to be a
  jump only in hindsight. That flattered early arrivals and has been replaced.
- The earlier sweeper study (98% of 2,160 variants negative) used the lower bound at 70 ms or
  more after the Coinbase move. These tables agree with it there.

## 5. Maker at the best price, by speed (`maker-speed-replay.txt`)

A maker rests 100 contracts at the best bid and ask. Fills are now matched when the book change
happened at the venue (see section 7). Price received against the mid 5 s later, cents per
contract, 15m / 5m, always first in the queue (the back of the queue is about 0.25 to 0.4 worse):

| Guard | View as received, 100 ms orders | View as received, 20 ms orders | View 2 ms old, 2 ms orders |
|---|---|---|---|
| None | -0.52 / -0.43 | -0.58 / -0.49 | -0.60 / -0.51 |
| Binance as we receive it | -0.50 / -0.34 | -0.51 / -0.34 | -0.50 / -0.33 |
| Binance 75 ms after the trade (relay) | -0.49 / -0.34 | -0.49 / -0.33 | -0.48 / -0.31 |
| Binance with zero delay (impossible) | -0.45 / -0.30 | -0.33 / -0.17 | -0.33 / -0.15 |
| Coinbase 2 ms after the trade | -0.48 / -0.31 | -0.47 / -0.29 | -0.43 / -0.26 |

Guard: pull the ask when the feed rose by 0.5 cents of P(Up) within the last second, the bid
when it fell. 225 fifteen-minute and 682 five-minute windows; every t-score is below -6.

- Faster orders and a fresher view do not help on their own. The maker gets back into the
  queue sooner and is filled more, at the same loss per contract.
- The relay (Binance at 75 ms) is worth 0.00 to 0.02 cents over the feed we already have.
- Even the impossible guard leaves a loss. It halves the cost of trades through our price
  (20 to 30% of fills, from about -1.0 to -0.5 cents each) but does nothing for the book moving
  through us (30 to 50% of fills at about -0.9 to -1.1 cents each).
- Limit of this replay: the PM US book is recorded as one snapshot per 100 ms, so a book move
  through our price is the first we see of it at any view delay. The replay can price reacting
  faster to outside feeds. It cannot price a faster PM US feed, which only the venue can supply.

Other guard settings do not change this. With the trigger size at 0.25, 0.5 or 1.0¢ and the
look-back at 300, 1,000 or 3,000 ms (book as received, 20 ms orders, always first in the queue),
the 5 s result per contract is:

| Guard feed | 15m | 5m |
|---|---|---|
| Binance as received | −0.49 to −0.55¢ | −0.32 to −0.38¢ |
| Binance 75 ms after the trade | −0.48 to −0.54¢ | −0.31 to −0.37¢ |
| Coinbase 2 ms after the trade | −0.44 to −0.53¢ | −0.28 to −0.35¢ |
| Binance at the instant of the trade (impossible) | −0.28 to −0.43¢ | −0.15 to −0.20¢ |

All 32 settings lose, each with a t-score of −5.6 or lower (`maker-guard-sensitivity.txt`).

## 6. Kalshi guard, restated (`kalshi-guard-venue-time.txt`)

K-DESIGN, 20 fifteen-minute windows. Quote a side only while Kalshi's mid is at least 1 cent on
the safe side of our price. 5 s result:

| Setup, always first in the queue | Old matching | Venue-time matching |
|---|---|---|
| No guard, 100 ms orders | -0.63c, -$7,753 | -0.56c, -$6,487 |
| Kalshi guard, 100 ms orders | -0.05c, -$153 (t -0.2) | -0.07c, -$213 (t -0.3) |
| Kalshi guard, 20 ms orders | +0.20c, +$522 (t +0.6) | +0.10c, +$274 (t +0.3) |
| Kalshi guard, 2 ms view and 2 ms orders | n/a | +0.22c, +$645 (t +0.7) |
| Same, Kalshi seen 15 ms earlier (beside Kalshi) | n/a | +0.37c, +$990 (t +1.1) |

Every row is negative at 30 s and at settlement. The earlier conclusion holds: the Kalshi guard
removes most of the loss and reaches about break-even; speed adds 0.1 to 0.3 cents on top and
does not make it a profit on this evidence. At the back of the queue the best row is +0.06c.

## 7. Simulator correction

`mmx.sim` used to match a book change when we received it, about 50 ms after it happened at the
venue, which gave every cancel time it did not have. `SimParams.venue_time` now matches at the
venue's time and shows the strategy the book later (as received, or after `view_ms`). The
correction changes the earlier maker results by 0.0 to 0.1 cents a contract and no conclusion.

## 8. The proposal's claims against this evidence

| Claim | Evidence |
|---|---|
| Public Binance data takes 105 to 135 ms to US East | Ours takes 82 to 85 ms to New York (median); 1 in 10 messages over 230 ms. |
| A Tokyo relay at 72 to 78 ms captures the Binance lead | It arrives after the burst (20 to 65 ms) and after Coinbase has half repriced (50 to 60 ms). What is left at 65 to 95 ms is about $380 a day for all firms, on 5m windows only. |
| Virginia is 1 to 2 ms from PM US, a 40x gain | Unverified. We are 9 ms round trip from New York. The book is 18 to 50 ms old for reasons a closer server does not fix. |
| Makers profit by pulling quotes before the sweep | Right in principle. In replay the best realistic guards leave a loss; the Kalshi guard reaches break-even. |
| F7 +6.31c (t +2.6), TWAP60_LOCK +8.65c (11 of 11) | Not reproducible from anything recorded here. Takers do earn up to 14 cents a contract after a jump, but only if they arrive in the first 65 ms (110 ms on 5m windows). |

## 9. Caveats

- Design data, five days, one asset. Sections 3 to 5 are descriptions with several thresholds
  and delays shown; nothing here is a tested trading rule.
- Clocks: Binance, Coinbase, PM US and our host each keep their own. The PM US clock could be up
  to about 18 ms behind ours without contradicting the data, which would move the PM US rows in
  sections 2 to 4 later by that much. Conclusions that rest on a 10 ms difference are soft.
- The upper bound assumes we win every race; the lower bound assumes we win none. The gap is
  the point: only live order timing can narrow it.
- A PM US snapshot's transactTime is taken as the time its book became true, capped at 100 ms
  before receipt.
- About a quarter of PM US executions never print, so section 3 undercounts.
- Fees are the published schedule, not reconciled to a statement.

## Files

- `ASKS.md`: the order round-trip test (needs owner approval), questions for the venues, and
  what to buy in which order.
- `../../mm/EXECUTION.md`: the execution design and build order.
- `jumpdef.py` (the jump trigger), `jumps.py`, `jumprace.py`, `jumptake.py`: sections 2 to 4.
- `speed.py`, `speed_report.py`, `speedk.py`: sections 5 and 6. `mm/mmx/feedlag.py`: section 1.

## Addendum, 2026-12-15: smaller triggers at the measured order latency

Reported by the operations agent after this study, not verified by me: a 50-order post-only test
from AWS Ohio gave a 52 ms median order round trip (about 20 ms network, about 31 ms inside
PM US), and Binance futures is about 68 ms one way from Ohio. An order triggered by Binance
would therefore reach PM US about 79 to 111 ms after the Binance trade.

Question: does firing on a smaller first move help at those arrival times? Same replay as
section 4 (`jump-taker-binance-{1,1.5,2,3}.txt`), 15m and 5m together, full taker fee, 5 s
mark, dollars a day, high bound / low bound:

| Trigger | Events a day | Arrive 80 ms | Arrive 95 ms | Arrive 110 ms |
|---|---|---|---|---|
| 1 bp | 5,541 | +80 / −2,218 | −1,703 / −3,294 | −3,532 / −4,484 |
| 1.5 bp | 1,665 | +803 / −537 | +68 / −935 | −629 / −1,380 |
| 2 bp | 690 | +899 / −118 | +556 / −327 | +202 / −489 |
| 3 bp | 236 | +650 / +19 | +512 / −42 | +375 / −101 |

No. A smaller trigger adds many small moves that do not cover the fee by the time the order
arrives. 3 bp remains the best setting, and its low bound is about zero or negative at every
arrival time Ohio can reach. Design data, one 5-day period, no selection test: read these as
the shape of the trade-off, not as a forecast.
