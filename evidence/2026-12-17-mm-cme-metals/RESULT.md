# Kalshi 15-minute gold market: price-model rule, discovery and one sealed look

Date: 2026-12-17. Paper, one contract per signal at the quoted price, after the taker fee. No orders.
Prereg: `../prereg/2026-12-17-mm-cme-metals-split.md` and `-amendment-1.md` (rules G1, G2 frozen
and pushed before any sealed data was requested; test script committed before the data was read).

## Verdict

**Fail.** Neither frozen rule made money on the sealed set (2026-11-03 to 2026-12-17, 2,840
windows). The October pattern did not repeat. No finding.

| Rule | DISCOVERY (Oct 12 - Nov 3) | TEST (Nov 3 - Dec 17), one look | Pass mark |
|---|---|---|---|
| G1: favourite 90-98c, law agrees | +1.77c, t 2.13, p 0.053 | -1.16c, t -1.57, p 0.954 (3,284 trades, 1,432 slots) | p <= 0.0025 |
| G2: same, law 2c above the price | +3.74c, t 3.84, p 0.015 | -0.98c, t -0.83, p 0.818 (1,086 trades, 683 slots) | p <= 0.0025 |

p = studentized slot bootstrap, one-sided, 200,000 resamples. Output: `test-TEST.txt`, `test-TEST.json`.

Beside the headline (G1): entry one minute later -1.36c (t -1.9); next whole cent -1.54c (t -2.1);
first signal per window -1.02c (t -1.5); halves: Nov 3-24 -0.83c, Nov 24-Dec 17 -1.49c; by week
-1.60, -1.87, +1.05, +1.64, +0.13, -5.80, -4.77. All favourites 90-98c without the law: see
`test-TEST.txt` (last block).

## What DISCOVERY looked like (gold, 1,372 windows; `mexplore1.txt`, `mexplore2.txt`)
- Deep market: about 19,000 contracts a minute, median spread 1.0c.
- The market's mid predicted better than the price law (Brier 0.1530 against 0.1548).
- Favourites looked underpriced and the crypto rule, unchanged, was positive at t 2.1. About
  thirty rule lines were printed; the sealed set says that was chance.

## Limits and notes
- The price law uses the Binance XAUUSDT perpetual as a stand-in for the settlement source
  (Pyth). In the later half of TEST the perp's gap to the strike was much noisier (sd 27 bp
  against 2-3 bp before), so the law was a worse stand-in there. The earlier half, where the
  stand-in was as good as in DISCOVERY, was also negative.
- Silver was dropped before the look (no usable free price series). It stays sealed.
- ARCHIVE (before 2026-10-12) and FORWARD stay sealed and unopened.
- Code: `mcfg.py`, `mpanel.py`, `mlaw.py`, `mlib.py`, `mrules.py` are the minute-model study's
  files with point-price settlement, market hours and gold as the companion series; `mtest.py`
  is the one-look script.
