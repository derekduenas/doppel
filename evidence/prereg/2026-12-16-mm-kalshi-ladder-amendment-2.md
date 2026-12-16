# Kalshi hourly BTC ladder: amendment 2. Replication results on R, and the frozen rules for the one look at TEST

Date: 2026-12-16. Committed before TEST was downloaded with the clean window and before any TEST
event was analysed. (TEST's first, flawed download was never read.)

## Results on R (333 to 357 events, 2026-10-31 to 2026-11-16, one look each)

| Rule | Mark 1 | Mark 2 | Verdict |
|---|---|---|---|
| Fade, frozen −0.086·mom, 2¢ | coefficient on R −0.090, t −1.9 (needed ≤ −1.65) | P&L +$181 on 115 orders, t 0.3 | PASS, small |
| 0.159·z + 1.908·bdev, 1¢ | index strength 0.47, t 1.1 (needed ≥ 1.65) | P&L −$908 on 709 orders | FAIL, dropped |

Outputs: `R-fade.txt`, `R-ls-bdev.txt`. Seen in the failed rule's check fit on R: the favourites
term alone was +0.156 (t 2.1), the same as on design (+0.153); `bdev` was −0.18 (t −0.2).
R is now spent and joins the design data.

## Fit on design and R together (691 events, `pool-R-design.txt`)

- mom alone: −0.072 (t −2.3).
- z and mom: +0.162 (t 3.0) and −0.078 (t −2.3). Fitted on one set and traded on the other at a
  1¢ margin: +$1,361 (t 1.3) and +$367 (t 0.4); positive at 2¢, 3¢ and 5¢ both ways, none above t 1.5.

## TEST

Hourly KXBTCD events closing 2026-12-08T14Z to 2026-12-16T00Z (about 180 events), downloaded with
`fetch.py exante TEST` after this file is pushed. Snapshots, ladder fit and filters as in
`analyze.py` at this commit. 100 contracts an order, full fee, best single order per event and
snapshot, held to settlement.

**Rule T1 (main): logit p = logit(mid) + 0.162·z − 0.078·mom, 1¢ margin.**
`analyze.py ls,mom TEST frozen=ls:0.162,mom:-0.078 margins=1`

**Rule T2 (the fade alone, as its prereg requires): logit p = logit(mid) − 0.072·mom, 2¢ margin.**
`analyze.py mom TEST frozen=mom:-0.072 margins=2`

Pass mark for each, both parts needed: index strength on TEST positive with t ≥ 1.65 (clustered
by event), and P&L positive.

Power, stated in advance: with about 180 events, a T1 effect as large as in the pooled fit gives
an expected t of about 1.6, so about an even chance of passing if it is real. A fail is weak
evidence against; a pass is weak evidence for. Two rules on one set: each counts for about half.

## What each outcome does

- T1 passes: forward paper test of the frozen T1 rule on new hours, with live book depth recorded
  at each signal. No orders. A pass is not a profit claim: at 100 contracts the pooled in-sample
  figure is about $57 a day, under the top-1% bar of about $117 a day, and size is unmeasured.
- T1 fails: taker work on this ladder stops. The favourites finding goes to the maker work, where
  no fee or spread is paid.
- T2 is reported either way and changes nothing by itself.
