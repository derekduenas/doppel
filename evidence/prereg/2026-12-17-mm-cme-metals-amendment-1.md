# Amendment 1 to the gold and silver split: frozen rules and one sealed look

Date: 2026-12-17. Written after exploring DISCOVERY (gold, 2026-10-12 to 2026-11-03) and before
any sealed data was requested. Parent: `2026-12-17-mm-cme-metals-split.md`.

## What DISCOVERY showed (gold, 1,372 windows; `mexplore1.txt`, `mexplore2.txt`)
- Market: median spread 1.0c (0.2c in the last four minutes), about 19,000 contracts a minute.
- The market's mid predicts better than the perp-based price law (Brier 0.1530 against 0.1548);
  a blend of the two adds nothing.
- Favourites were underpriced: mid 0.75-0.90 settled +3.0c above the mid (t 2.0), 0.90-0.98
  +1.8c (t 1.8); longshots 0.02-0.10 settled 1.8c below (t -2.0).
- The rule frozen for the crypto study (R1), unchanged: +1.77c a contract, t 2.13, bootstrap-t
  p 0.053. With a 2c gap: +3.74c, t 3.84, p 0.015 (chosen here, so flattered).
About thirty rule lines were printed in exploration.

## Frozen rules (code: `mrules.py` -> `rules.py` signals/trades/score, law `law.json` fitted on PRE)
- G1 `{"name":"fav","lo":0.90,"hi":0.98,"gap":0.0,"tmin":180,"tmax":840}`
- G2 `{"name":"fav","lo":0.90,"hi":0.98,"gap":0.02,"tmin":180,"tmax":840}`
Gold only. One contract per signal at the closing quote of the signal minute, taker fee
7c x p x (1-p). The law is not refitted.

## Changes to the parent, made before any sealed look
1. Silver is dropped: the XAGUSDT perp is too thinly traded for the freshness rule, so no law
   could be fitted. Silver stays sealed in every period.
2. TEST-A and TEST-B are merged into one set TEST (2026-11-03 00:00 to 2026-12-17 00:00) and
   opened once. Reason: on DISCOVERY even the chosen rule G2 had p 0.015 on 16 trading days, so
   two separate looks at p <= 0.0025 on 15 and 16 trading days could not pass even if the effect
   were real. The family-wise level is unchanged: each rule needs bootstrap-t one-sided
   p <= 0.0025 on TEST (200,000 resamples, seed 1, cluster = 15-minute slot).
3. A passing rule is called alive only if its mean is also above zero on the later half
   (window close on or after 2026-11-24). Otherwise the label is "pass on the whole set, not
   shown on recent weeks".

## Reported beside each rule, whatever the result
Entry one minute later; entry at the next whole cent; first signal per window only; by week;
by time left; the two halves; all favourites 0.90-0.98 without the law.

## Not changed
ARCHIVE and FORWARD stay sealed. Candles cannot show fill size: a pass is a paper result at one
contract and the next step would be a live paper test against the recorded book.
