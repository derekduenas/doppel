# Order-flow prediction model as a PM US taker: it predicts the tick, and it cannot be paid for

Date: 2026-12-16. Simulation on recorded design data (DESIGN2, 2026-11-28 03:00 to 2026-12-03
00:00 UTC). No orders, no sealed period opened. Scripts: `flowfeat.py`, `wf.py`, `pretick.py`.
Outputs: `walk-forward.txt`, `pretick.txt`.

## Verdict

FAIL as a taker. A model built on order flow, volume, time left and the book does predict where
the PM US price goes over the next 2 to 5 seconds, clearly. The predicted move is about 1.3 cents
on the strongest 1% of signals; taking costs about 2 cents; and the orders that do fill are the
ones where the move did not come. Nothing is proposed for a sealed test.

## What was built

Features at each window-second, all at the recorder's receive time (`flowfeat.py`): Binance perp
signed volume over 1, 5, 30 and 120 s; volume surges; Binance moves over 1 to 120 s; Hyperliquid
flow and lead; Coinbase move; Binance-minus-Coinbase premium jump; plus the earlier terms (our
fair value against the market, index momentum, PM US taker flow, book imbalance, time left).
Flow terms are scaled by how much a 30-second move matters against the time left.

Every test is walk-forward by day: each of the four days 11-29 to 12-02 is predicted by a model
fitted only on earlier days.

## 1. Predicting the settlement outcome (`walk-forward.txt`, 54,092 test rows, 203 blocks)

| Model | Log loss, market | Log loss, model | $ at 1c margin, full fee | t |
|---|---|---|---|---|
| Linear, 3 earlier terms | 0.5482 | 0.5533 | +276 | 0.1 |
| Linear, 11 earlier terms | 0.5482 | 0.5590 | −1,776 | −0.7 |
| Linear, 14 flow terms | 0.5482 | 0.5487 | +1,581 | 0.6 |
| Linear, all 25 | 0.5482 | 0.5592 | −1,913 | −0.7 |
| Boosted trees, flow terms | 0.5482 | 0.5764 | −4,423 | −1.3 |
| Boosted trees, all | 0.5482 | 0.5839 | −6,483 | −2.0 |

No model predicts the outcome better than the market's own mid. The one positive row (flow terms,
1c) turns negative at 2c, 3c and 5c margins, the opposite of what a real edge does.

## 2. Predicting the next few seconds (`pretick.txt`, about 247,000 test rows)

| Horizon | Out-of-sample correlation | Strongest 1%: realised move | t (block) | Cost to take | After cost |
|---|---|---|---|---|---|
| 2 s | +0.092 | +1.31c | 7.3 | 2.19c | −0.89c |
| 5 s | +0.048 | +0.80c | 3.2 | 2.17c | −1.37c |
| 30 s | −0.005 | −0.75c | −0.6 | 2.12c | −2.87c |
| 60 s | +0.018 | −0.01c | 0.0 | 2.15c | −2.17c |

The 2-second prediction is real and it lasts: the same signals show +1.34c after 5 s (t 6.0),
+1.59c after 60 s (t 2.6) and +0.83c at settlement (t 0.7). Its main inputs are the PM US book
imbalance and the last second's Binance move.

## 3. The 2-second model as real orders (strict fills, 50 ms, held to settlement)

| Trigger: prediction at least | Orders | Filled | Gross c/contract | $ full fee | $ rebated fee | t (rebated) |
|---|---|---|---|---|---|---|
| 0.75c | 1,953 | 1,234 | −2.32 | −3,288 | −2,374 | −1.6 |
| 1.0c | 1,091 | 656 | −2.56 | −1,977 | −1,461 | −1.3 |
| 1.25c | 540 | 316 | −1.93 | −855 | −592 | −0.8 |
| 1.5c | 282 | 162 | −0.62 | −275 | −139 | −0.3 |
| 2.0c | 113 | 63 | −9.28 | −585 | −529 | −1.5 |

Negative before any fee. About 40% of orders do not fill, and those are the ones where the quote
was pulled because the move came. The book is thin on exactly the side the model wants to take.

## Reading

- The information is there and we can compute it. It is worth about 1.3c for a few seconds.
- A taker pays about 2c and is filled mostly when wrong. This is the same wall as the speed work,
  seen from the model side.
- The same signal costs nothing to use when quoting: it says when a resting quote is about to be
  run over. That is a test for the maker simulator, not a claim.

## Limits

Four test days, one period. One-second decision grid. Boosted trees had one to four days to learn
from, so their failure says little about trees with months of data.

## 4. The same prediction used with resting orders (added later on 2026-12-16)

All SIMULATION on DESIGN2 except `whopays.txt`, which is a measurement of public prints.
Maker fee 0. Walk-forward predictions, 203 blocks.

| Test | File | Rule | Result (cents per contract at 5 s) | Verdict |
|---|---|---|---|---|
| Resting side by agreement with the prediction | `passive.txt` | no orders; sorts real prints | no clear separation; almost no volume at the old best price on the predicted side | nothing to use |
| Rest one tick inside a spread of 2c or more | `inside.txt` | 100 contracts for 1 s, no fill if someone else is at that price by 150 ms | no model −1.09 (t −15.0); predicted side −1.09 to −1.79; against it −1.49 to −4.43 | FAIL |
| Who is paid, all prints | `whopays.txt` | measurement, 69M contracts | resting side +0.78; at the best price +0.38; behind it +1.35; settlement +0.67 (t 2.8) | known since 12-14, confirmed |
| Once-a-second ladder 1, 2, 3 ticks behind the best price | `deep.txt` | fill only when takers print through our price | no model −1.46, −1.68, −1.81 (t −19 to −20); predicted side −1.75 to −2.24; pulling the side at risk −1.43 to −1.90 | FAIL |

Reading:

- The prediction sorts fills the right way (the placebo side is worse in the inside-spread test)
  but never to above zero.
- The real resting side earns +1.35c behind the best price. Our simulated orders at the same
  prices lose about 1.5c. The difference, about 3c a contract, is what the real firms keep by
  cancelling before the print and what a once-a-second quoter gives away. A slow quoter is
  filled only on the prints the fast ones stepped away from.
- So on PM US BTC the same wall stands on both sides of the book: takers are late to stale
  quotes, slow makers are the stale quotes.
