# Execution design: what "institutional speed" means for these markets

Date: 2026-12-15. Design and paper replay only. Nothing here has been deployed and no order has
been sent. Evidence: `evidence/2026-12-15-mm-speed/RESULT.md`.

## 1. The race, measured

After a sharp BTC move on Binance (3 bp within 50 ms; time 0 is the trade that crosses 3 bp), on
recorded design data:

| Time after the Binance trigger | What happens |
|---|---|
| 0 ms | Binance perp crosses the threshold (Tokyo). |
| 20 to 65 ms | Fast takers hit PM US. Between them they earn about $1,700 a day after the full taker fee. |
| 40 to 70 ms | Coinbase reprices (Virginia). |
| 65 to 95 ms | Later takers. On 5m windows they still earn (about $380 a day between them); on 15m windows they lose. |
| 82 to 85 ms | Our Binance feed arrives in New York (floor 82 ms, median 85 ms, 1 in 10 over 230 ms). |
| 95 to 110 ms | Where our order would land today with a 10 to 25 ms order path. About $65 a day for everyone there, 5m only. |
| 100 to 300 ms | The PM US book finishes repricing (half-way at about 130 ms). |
| 150 to 350 ms | We see that repricing (each book snapshot is about 50 ms old on arrival, one every 100 ms). |

The PM US taker burst runs from 20 ms before to 10 ms after Coinbase itself crosses 3 bp. The
winners are not waiting for Coinbase; they act on the Binance move as it reaches the US.

Consequences:

1. The race is won in the first 65 ms after the Binance move. A relay that delivers Binance at
   72 to 78 ms, or a trigger on Coinbase, arrives after it.
2. The edge after a jump decays to zero in about 65 ms on 15m windows and 110 ms on 5m windows.
   Speed is the whole trade, and the whole prize is $2,300 to $3,500 a day for all firms.
3. A maker's cancels race the same takers: a cancel that lands later than about 20 ms after
   the Binance move is exposed to them.

## 2. Where our milliseconds go today

| Hop | Today | Source |
|---|---|---|
| Coinbase book change to our New York host | 4 ms floor, 7 ms median, 19 ms at p90 | recorder (`mmx.feedlag`) |
| Coinbase trade print to New York | 7 ms floor, 19 ms median, 106 ms at p90 | recorder |
| Binance perp trade to New York | 82 ms floor, 85 ms median, 232 ms at p90 | recorder |
| Kalshi book change to New York | 14 ms floor, 22 ms median, 30 ms at p90 | recorder (5 hours) |
| PM US book change to New York | 18 ms floor, 50 ms median, 119 ms at p90; one snapshot per 100 ms | recorder |
| PM US trade print to New York | 26 ms floor, 55 ms median, 360 ms at p90 | recorder |
| PM US network round trip (warm GET) from New York | about 9 ms | Neon probe |
| PM US order send to acknowledgement | not measured | needs the round-trip test |
| Kalshi warm round trip from Ohio | 0.8 to 1.0 ms | Neon probe |
| Decision (Rust) | under 0.1 ms | doppel |

The network to PM US is 4 to 5 ms one way, but the book arrives 18 to 50 ms old. Most of that
delay is inside the venue's publishing path or its clock. A server closer to PM US removes at
most the 4 to 5 ms. Only the venue can remove the rest (a per-change feed).

## 3. Design rules

1. **One trading process per venue, beside that venue's engine.** Signal in, decision and order
   out on the same host. No cross-region hop between a signal and the order it triggers.
2. **The trigger is the earliest signal that reaches the host.** Measured order of arrival for
   a move that starts on Binance: Binance itself (if delivered under about 65 ms), then
   Coinbase's level-2 book, then Kalshi's book, then the index. Trade prints arrive later and
   in batches; use book feeds.
3. **Cancel first.** On a trigger, cancels for the side at risk go out before anything else. The
   decision is a threshold on the latest tick, computed in under 0.1 ms; no model in the path.
4. **Orders are ready before they are needed.** Persistent connections kept warm, orders built
   and signed ahead of time, no connection setup or allocation on the hot path, no REST polling.
5. **Every hop is stamped.** Each order records: signal exchange time, signal receive, decision,
   send, acknowledgement, first appearance in the book feed. Markout is reported by latency
   bucket every day. Without this we cannot tell a bad signal from a slow order.
6. **Clocks are synced and checked** (chrony, offset logged). Every number above assumes it.
7. **Fail closed.** Stale feed, clock offset over 5 ms, or a missing acknowledgement means cancel
   everything and stop quoting. Paper is the default; live needs the owner's written limits.
8. **The simulator matches at venue time.** `SimParams.venue_time` places each book change when
   it happened at the venue, not when we saw it. The older setting gave every cancel about
   50 ms it did not have.

## 4. Build order and gates

| Step | What | Cost | Gate to pass before the next step |
|---|---|---|---|
| 1 | Measure order send-to-ack on PM US and Kalshi (50 post-only orders that cannot fill) | free; owner approval | A number exists. |
| 2 | Ask the venues for engine region, a per-change feed, persistent order entry, maker programme | free | Answers, or two weeks. |
| 3 | Per-hop latency stamps in the paper engine; daily report | free | Stamps reconcile with step 1 within 2 ms. |
| 4 | One server beside the PM US engine; repeat step 1 from there | about $30 to $70 a month | An order lands on PM US within 95 ms of a Binance move (the last arrival time that pays, 5m windows only). |
| 5 | Pre-registered paper test of one rule at the measured latency, on sealed data | free | Passes its own pre-registered bar. |
| 6 | Small live canary within the owner's written limits | owner decision | Live fills match the paper fill model within 0.5 cents. |
| 7 | Tokyo relay | about $35 a month | Only if step 6 shows live profit at 80 to 95 ms on 5m windows; the relay's job is to move us from 95 ms to about 80 ms. Also needs a decision on Binance's terms for US persons. |

Steps 1, 2, 4, 6 and 7 are the owner's. Steps 3 and 5 are research and paper work.
