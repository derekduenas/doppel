# Speed: what only the owner, Neon or the venues can answer

Date: 2026-12-15. Nothing here has been run or sent. Each item says who acts and what it costs.

## 1. Order round trip on PM US and Kalshi (owner approval, then Neon)

Why: every speed number in `RESULT.md` depends on how long an order takes to reach the venue.
We have never measured it. The network round trip to PM US is about 9 ms from New York; the
order path may be much slower.

Owner: this places real orders that cannot fill. To approve, send Neon the prompt below with the
first line filled in. Without that line Neon must skip part B.

```
OWNER APPROVAL (required for part B): I approve up to 50 post-only 1-contract orders on PM US
and up to 50 on Kalshi, priced at least 20 cents away from the best price so they cannot fill,
each cancelled immediately. Signed: <name>, <date>.

Read-only measurement for mm-fresh. No deploys, no config changes, no code changes on hosts.
Never use /etc/credstore.encrypted/pmus-riskd-retail-trading-key.cred. Never print or log keys.

A. Read-only, both hosts (Apex nyc1 and AWS Ohio), 10 minutes each, chrony offset reported:
   1. PM US websocket: for every book message, receive time minus the message's transactTime.
      Report min, p1, p50, p90, p99 per host. (nyc1 today: floor about 20 ms, median 52 ms.)
   2. Same for PM US trade messages (receive minus tradeTime).
   3. Warm keep-alive GET round trip to gateway.polymarket.us and api.polymarket.us, 200 samples,
      p50/p90/p99, plus the `colo=` line from /cdn-cgi/trace on each host.
   4. Coinbase level2 and matches channels: receive minus exchange time, same percentiles.
   5. Kalshi websocket: receive minus ts_ms, same percentiles.
B. Only with the approval line above. On each venue, from the host that normally trades it:
   place one post-only 1-contract order at least 20 cents from the best price, wait for the
   acknowledgement, cancel, wait for the cancel acknowledgement. 50 times, one per second.
   Record for each, in ms: send-to-ack, cancel-send-to-ack, and ack-to-visible (first websocket
   book message that shows the order). Report p50/p90/p99 and any reject. Stop at the first
   fill or unexpected response and report it. Never hold a position.
C. Report the numbers as a table plus the raw per-order rows (no keys, no account ids).
```

What the answer decides:

| Measured send-to-ack on PM US | Meaning |
|---|---|
| Under 10 ms | Our order lands about 95 ms after a Binance move: the last arrival time that still pays, on 5m windows only (about $65 a day for everyone arriving then). A pre-registered paper test at that latency is the next step. |
| 10 to 25 ms | We land at 95 to 110 ms, where real takers earn little or lose. A closer server or a faster signal is needed before any taker rule. |
| Over 25 ms | The order path is the limit. Ask the venue (item 2) before buying anything. |

## 2. Questions for the venues (owner sends; free)

To PM US (account or API support):

1. Which cloud region or data centre hosts the matching engine? Is there a recommended region
   for API clients, or any private connectivity?
2. The public websocket sends a full book about every 100 ms, stamped about 50 ms before we
   receive it. Is there an incremental (per-change) book feed, a FIX or binary feed, or a
   lower-latency tier?
3. Is order entry over a persistent connection (websocket or FIX) available, or REST only?
4. Is there a market-maker or liquidity programme (fee tier, rebate, quoting obligations)?
5. Does the 70% taker-fee rebate end on 2026-12-31, and how does it appear on statements?
6. About a quarter of executions do not appear in the public trade stream. Is that expected?

To Kalshi: the same questions 1 to 4, plus whether FIX order entry is open to our account type.

## 3. Paid servers (owner decision; not started)

Only after items 1 and 2. In order of value, from `RESULT.md`:

| Purchase | Rough cost | Buy if |
|---|---|---|
| One small server next to the PM US engine (probably AWS Virginia) | $30 to $70 a month | Item 1 shows send-to-ack over 10 ms from New York, or item 2 confirms the region. |
| Tokyo relay for Binance | $35 a month plus transfer | Not yet. It would move an order from about 95 ms to about 80 ms after a Binance move. Firms arriving at 65 to 95 ms earn about $380 a day between them, on 5m windows only; the winners are there by 65 ms. Also a terms question: Binance bars US persons. |

## 4. Data to keep recording (Neon; free)

- Kalshi book on the Ohio host, continuously. The Kalshi guard is the best maker lever found and
  rests on 5 hours of data.
- Fix Apex's full data disk: the PM US recorder has been down since 2026-12-08.
- Coinbase level2 (already recorded): keep it; it is the earliest US signal we have (6 ms).
