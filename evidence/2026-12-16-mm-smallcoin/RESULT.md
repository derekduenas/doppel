# Kalshi ETH 15-minute takers by delay after a Binance move: interim measurement

Status: MEASUREMENT of public trades on the DESIGN set only (2026-12-09 to 12-12). No orders
simulated, no rule frozen, REPLICATION not downloaded. Partial data: 222 of about 280 Kalshi ETH
windows (2.31 days); the download stopped there. Clocks: Binance trade time and Kalshi
`created_time`. Result per contract = side x (price 5-30 s later - price) - fee 7 p (1 - p), t
clustered by window. Settlement marks are in the output files and are too noisy to read (|t| < 1
in the paid bins).

## 1. Who is paid (fine-ETH.txt, 3 bp in 500 ms, 2,407 triggers a day)

| ms after Binance trade | contracts/day with the move | cents after fee (t) |
|---|---:|---:|
| 30-40 | 35,734 | +0.99 (1.2) |
| 40-50 | 110,664 | +2.00 (2.9) |
| 50-60 | 99,134 | +3.11 (3.7) |
| 60-70 | 35,421 | +1.95 (1.3) |
| 70-80 | 17,633 | +1.91 (1.6) |
| 80-90 | 12,688 | +0.77 (0.7) |
| 90-100 | 9,982 | -1.52 (-1.4) |

All takers together: -1.33 c (t -21.7).

## 2. Is the early volume firms firing earlier in the same move? No (onset.py, onset-ETH.txt)

The move behind each trigger was traced back to where it first reached 0.5, 1, 1.5 and 2 bp. The
median trigger reached 1 bp 164 ms before it reached 3 bp. If the pack fired on a lower threshold,
re-aligning Kalshi volume on that earlier moment would move the wall. It does not: under every
alignment the with-the-move volume jumps at 40-50 ms (86,530 to 110,766 contracts a day in that
bin against 13,070 to 32,328 in the bin before). The volume sits in moves that happen as one jump.

## 3. Is the pack trading ETH off BTC futures? No (fine-ETH-trigBTC.txt)

Aligning Kalshi ETH volume on BTC futures triggers gives the same wall: 112,163 contracts a day at
40-50 ms, 91,177 at 50-60 ms. BTC had already moved 2 bp the same way in 56% of ETH triggers, but
it does not lead by a usable margin (42% at 20 ms before).

## 4. Reading, with Ohio's receiver measurements of 2026-12-16 (not reproduced here)

Ohio reports Kalshi trade messages arrive a minimum of 1.74 ms after `created_time`, so Kalshi's
stamp is not early by more than that. Ohio receives the Binance tick 66.8 ms after Binance's stamp.
The pack therefore trades on Kalshi 7 to 27 ms before our tick reaches our box. Not explained:
40-50 ms is below the straight-line fibre time from Tokyo (about 52 ms). Open check: Binance's own
clock offset, from round-trip time Ohio to the Binance host.

Limits: one coin, 2.31 days, one trigger rule chosen before this cut but with several alignments
looked at afterwards; no order book, so what a late order would have been filled at is unknown.
