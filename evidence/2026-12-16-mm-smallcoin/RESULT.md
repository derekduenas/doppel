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

## 5. Clock checks reported by Ohio, 2026-12-16 (not reproduced here)

200 TCP connects Ohio to the Binance futures host: round trip min 130.2 ms, median 134.8 ms; half
of that (65.1 to 67.4 ms) equals the one-way delay measured against Binance's stamp (66.8 ms), so
Binance's clock is not off. Kalshi messages arrive at least 1.73 ms after `created_time` over
124,214 trades. Ohio's volume profile is in receive times on one clock and puts the surge 10 to 20
ms before the Binance tick arrives. The pack therefore trades on Kalshi about 44 to 54 ms after the
Binance event. Straight-line fibre Tokyo to Columbus is about 52 ms (10,537 km); the best line
quoted to us is 64 ms. Inference, not proven: the pack's link is not fibre.

## 6. Does another venue move first? No (leader.py, leader-ETH.txt, fine-ETH-trigSPOTETH.txt, fine-ETH-trigBYBITETH.txt)

Binance spot and Bybit perpetual cross 3 bp at a median of +2 ms and -1 ms from the Binance futures
trigger (each venue's own clock). Aligning Kalshi ETH volume on either gives the same wall: 115,744
and 121,768 contracts a day at 40-50 ms against 18,957 and 17,351 in the bin before. OKX's archive
did not parse and was not used.

## 7. Is the pack absent on a smaller coin? Not on XRP, first look only (fine-XRP-first-look.txt)

25 XRP windows (0.26 days; download still running when this was written): with-the-move volume
sits at 30-60 ms (27,197, 44,349 and 72,067 contracts a day in the three bins), 2,445 at 70-80 ms.
Too little data to read pay.

## 8. Can the pack's own Kalshi prints be the trigger? Not better than the tail (burst.py, burst-ETH-n*.txt)

Trigger: 300 contracts one way within 5 ms on Kalshi ETH, 4,947 a day. Trades inside the burst
lose 2.03 c after fee (t -12.6): most bursts are large orders walking the book, not the pack.
Takers following 4 to 10 ms later earned +1.49, +1.64 and +1.89 c (t 2.1, 1.3, 1.6) on 87,064
contracts a day, the same size of result as the 60-80 ms slot in section 1 and probably the same
trades. Three thresholds (100, 300, 1000) were looked at.
