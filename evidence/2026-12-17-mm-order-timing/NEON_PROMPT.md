# PM US order-timing test: prompt for Neon

Date: 2026-12-17. The owner approved this in chat on 2026-12-17 for PM US only, sent by Neon.
Kalshi orders are not approved. Nothing here has been run yet. Based on item 1 of
`evidence/2026-12-15-mm-speed/ASKS.md`.

Why: Ohio's 4-hour replay of a CME-triggered taker on PM US 15m windows was positive on its
High bound at 10 to 20 ms order delay and negative on its Low bound at every delay. We have
never measured how long our PM US order really takes.

```
OWNER APPROVAL (required for part B): I approve up to 50 post-only 1-contract orders on PM US
in total, priced at least 20 cents away from the best price so they cannot fill, each cancelled
immediately. No Kalshi orders. Signed: <name>, <date>.

Measurement only, for mm-fresh. No deploys, no config changes, no code changes on hosts.
Never use /etc/credstore.encrypted/pmus-riskd-retail-trading-key.cred. Never print or log keys.
Do not copy any key between hosts. Report chrony offset on each host at start and end.

A. Read-only, no orders.
   1. From Apex nyc1 and from AWS Ohio: warm keep-alive GET round trip to the PM US order
      host and to the PM US market-data host, 200 samples each, p50/p90/p99, plus the `colo=`
      line from /cdn-cgi/trace on each host.
   2. Network round trip between AWS Ohio and Apex nyc1 (200 TCP or ICMP samples), p50/p90/p99.
      This is the cost of relaying a CME event from Ohio to New York.
   3. Say whether the Databento CME feed can be received on nyc1 under the current plan at no
      extra cost and without moving the key. If not, say so and stop there; do not set it up.

B. Only with the approval line above signed. PM US BTC 15-minute market only.
   Pick the open window with at least 5 minutes left and a mid between 30 and 70 cents.
   Each cycle: place one post-only 1-contract limit buy of Yes at the best bid minus 20 cents
   or lower, wait for the acknowledgement, cancel it, wait for the cancel acknowledgement.
   One cycle a second. 25 cycles from Apex nyc1, then 25 from AWS Ohio if Ohio can send PM US
   orders with credentials already on that host; otherwise all 50 from nyc1. Hard cap: 50.
   Use one warm connection per host; send the first cycle only after one warm-up GET.
   Record for each cycle, in ms:
     - send-to-ack (local clock, order request sent to response received)
     - cancel-send-to-ack
     - the venue's own timestamp for the order, if the response carries one, minus our send time
     - ack-to-visible: first websocket book message that shows the order (the book feed is
       batched at about 100 ms, so report it but treat it as coarse)
   Stop at the first fill, partial fill, reject or unexpected response and report it.
   Never hold a position. If a fill happens, do not trade out of it; report and stop.
   Confirm at the end: open orders on the account = 0, position change = 0.

C. Report: a table of p50/p90/p99/min/max per host for each measure, the raw per-cycle rows
   (no keys, no account ids, no order ids), the chrony offsets, and anything skipped with the
   reason. Do not interpret the result.
```

What the answer decides (PM US 15m, from Ohio's table, per day, High / Low bound):

| Our real send-to-venue time | Ohio's replay row | Meaning |
|---|---|---|
| About 10 ms | +$847 / -$339 | Open question; worth a pre-registered shadow test at the measured delay. |
| About 20 ms | +$643 / -$422 | Same, weaker. |
| About 35 ms | +$159 / -$239 | Near zero; a closer server is needed first. |
| 50 ms or more | -$463 / -$1,044 | The order path is the limit; no taker rule until it is fixed. |

Those rows come from 4 hours of data and are not a finding. The delay to use is CME event to
order at the venue: 6 ms (CME to Ohio) plus relay to the sending host plus measured send time.
