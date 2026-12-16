# Kalshi hourly BTC ladder as a model taker: FAIL

Date: 2026-12-16. Everything here is a simulation on public history. No orders, no account.

## Verdict

No price-correction equation built from the ladder's own quotes and Binance one-minute bars makes
a taker profit that survives a fresh fortnight. The best equation on seen data failed its one look
at the test set, and the fade that had passed one replication reversed sign there. Taker work on
this ladder stops.

## What was tested

Venue: Kalshi KXBTCD hourly events ("BTC above K at the top of the hour", settled on the 60-second
BRTI average). Snapshots 45, 30, 15 and 5 minutes before each close. Model form:
logit P(yes) = logit(mid) + Σ β·x, standard errors clustered by event. Order rule: buy at the quoted
ask (or sell at the bid) when the model's edge after the full fee 7·p·(1−p)¢ clears a margin; best
single order per event and snapshot; 100 contracts; held to settlement.

| Set | Events closing | Events with data | BTC settlement, first to last |
|---|---|---|---|
| R | 2026-10-31 to 11-16 | 376 | 77,394 to 65,315 |
| Design A and B | 2026-11-16 to 12-03 (without the sealed 11-27) | 372 | 64,890 to 58,884 |
| TEST | 2026-12-08 to 12-16 | 175 | 47,623 to 44,226 |

BTC fell in every set, so nothing here has seen a rising market.

## A flaw in the first download, found before any replication look

The first download kept strikes within 0.7% of the settlement value, so a strike's presence
depended on the outcome (26% of live strikes missing 45 minutes out). Detail:
`download-window-flaw.txt`. All sets were downloaded again with a window fixed an hour before each
close (`fetch.py exante`), and every number below comes from the clean files. On clean data the
earlier three-term candidate (ladder width against realised volatility, plus ladder centre against
Binance) fell to about zero out of half and was withdrawn.

## Results, in the order they were run

| Step | Rule | Result | Verdict |
|---|---|---|---|
| Design, 12 terms | all | only z (+0.153, t 2.2), bdev (+1.79, t 2.2) and mom (−0.059, t −1.4) of any size | leads only |
| R, frozen | −0.086·mom, 2¢ | coefficient on R −0.090 (t −1.9); P&L +$181, 115 orders, t 0.3 | pass, small |
| R, frozen | 0.159·z + 1.908·bdev, 1¢ | strength 0.47 (t 1.1); P&L −$908, 709 orders | fail |
| Design + R pooled | z and mom | +0.162 (t 3.0), −0.078 (t −2.3); set-to-set P&L at 1¢ +$1,361 and +$367, t 1.3 and 0.4 | frozen for TEST |
| TEST, frozen (T1) | 0.162·z − 0.078·mom, 1¢ | strength −0.39 (t −0.6); P&L −$840, 207 orders, t −1.2 | fail |
| TEST, frozen (T2) | −0.072·mom, 2¢ | strength −2.28 (t −2.3); P&L −$419, 35 orders | fail, sign reversed |

z = the price as a normal score (positive coefficient = favourites under-priced). mom = change in
the ladder's centre over 30 minutes, in ladder stds. bdev = ladder centre minus Binance perp, less
its own mean over the prior hour, in ladder stds.

On TEST the free fit was z +0.059 (t 0.5) and mom +0.168 (t 2.4): prices kept moving the way they
had been moving, the opposite of the fade seen in the two earlier sets.

## What holds up

- The ladder is priced close to right. Before fee and spread the largest steady error is the
  favourites term, about 0.15 in logit units on two of three sets (t 2.2 and 2.1) and 0.06 on the
  third. At a 90¢ price 0.15 is about 1.8¢ (0.15 × 1.28 × 0.9 × 0.1), and the fee plus half a 1¢ spread
  is about 1.1¢, leaving well under 1¢ on two sets and nothing on the third. A taker cannot live on it. A maker pays neither, so the finding goes to the maker work.
- The 30-minute fade is not stable: −0.090, −0.058, then +0.168.

## Limits

- Candles carry no depth. One live look (`depth-snapshot-2026-12-16T0450Z.txt`) showed 68 to 3,188
  contracts at the best price on three strikes.
- Fills are assumed at the minute-close quote with no delay.
- Three sets, 34 plus 7.5 days, all in a falling market.
- TEST had about an even chance of passing a true effect of the pooled size; its fail is evidence
  against, not proof.

## Files

`fetch.py` (download), `analyze.py` (rules above), `analyze2.py` (Binance-bar terms),
`clean-design-*.txt`, `R-*.txt`, `pool-R-design.txt`, `TEST-T1.txt`, `TEST-T2.txt`,
`options-snapshot-*.txt`. Preregistrations and amendments: `evidence/prereg/2026-12-16-mm-kalshi-ladder-*.md`.
Files `design-5-terms.txt` and `design-mom-only.txt` are from the flawed first download and are
kept only as a record.
