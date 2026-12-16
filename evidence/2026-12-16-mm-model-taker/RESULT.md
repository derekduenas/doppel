# A taker that does not race: price-offset model on PM US BTC windows. No edge found.

Date: 2026-12-16. Simulation on design data only (DESIGN2, 232 fifteen-minute blocks; DEV+SPENT,
85 blocks). No orders were sent, no sealed period was opened, nothing is preregistered.
Scripts: `features.py`, `fit.py`. Outputs: `fit-*.txt`.

## The model

logit P(Up) = logit(book mid) + a + b·x, fitted by maximum likelihood, standard errors clustered
by 15-minute block. The market's own price is the starting point; each term asks whether the
price is systematically off in one direction. Terms, in probit units:

| Term | Question it asks |
|---|---|
| gap | Does our fair value (index, strike, realised volatility) know more than the price? |
| cross | The 5m and 15m windows imply different volatility. Is one of them wrong? |
| mom60, mom300 | Does the index keep going after a move over 1 or 5 minutes? |
| flow10, flow60 | Does one-sided taker volume carry information? |
| dm30, imb | Recent PM price change, top-of-book imbalance |
| ls, ls5, lslate | Are favourites over- or under-priced (overall, in 5m, in the last minute)? |

Taker test: coefficients from one design period, orders on the other. Buy when model − ask −
fee ≥ margin, sell when bid − model − fee ≥ margin. Orders arrive 50 ms later and fill against
the first book received after arrival, at the price seen or better, up to 100 contracts, at
most 3 per window, held to settlement. Fee 0.0695·p·(1−p) in full (the 2027 rate).

## Result

Pooled fit, 84,359 rows, 317 blocks (`fit-11-terms.txt`). Log loss: market 0.5410, model 0.5379
in sample.

| Term | Coefficient | t |
|---|---|---|
| ls5 (favourites in 5m) | +0.455 | +2.4 |
| mom300 | +0.235 | +2.3 |
| cross | +0.466 | +1.9 |
| flow60 | +0.059 | +1.7 |
| ls (favourites overall) | −0.247 | −1.4 |
| gap | +0.399 | +1.1 |
| constant | +0.094 | +1.1 |
| mom60, flow10, dm30, imb, lslate | | all below 1.3 |

With 11 terms, about one above t = 2 is expected by chance. Two are.

Out of period, three-term version (mom300, ls, ls5), full fee:

| Fit on | Trade on | Margin | Fills | P&L | t | Model log loss vs market |
|---|---|---|---|---|---|---|
| DEV+SPENT | DESIGN2 (5 days) | 2¢ | 1,528 | +$2,773 | 1.09 | 0.5423 vs 0.5421 (worse) |
| DESIGN2 | DEV+SPENT (0.9 day) | 2¢ | 146 | +$97 | 0.13 | 0.5345 vs 0.5381 (better) |

The same model without the constant (`fit-3-terms-noconst.txt`):

| Fit on | Trade on | Margin | Fills | P&L | t |
|---|---|---|---|---|---|
| DEV+SPENT | DESIGN2 | 2¢ | 634 | +$1,330 | 0.83 |
| DESIGN2 | DEV+SPENT | 2¢ | 104 | +$187 | 0.32 |

- About half of the first table's profit came from the constant, which is a bet that Up wins
  more often than the price says. Bitcoin's direction in a five-day sample decides that.
- Without it, every order is in 15m windows and no setting reaches t = 1.
- At 1,000 ms order delay the result is the same size (`fit-3-terms-noconst_tab_-lat1000.txt`),
  so this is not a race. It is also not distinguishable from zero.
- The eleven-term and five-term versions do no better out of period (t between -0.3 and 1.3 at
  full fee, with at least one losing day of five in each).

## Reading

No term shows a mispricing that can be told apart from zero. The point estimates reach a few
cents in a few states and change size between the two periods. A taker
pays half the spread (0.5¢) plus the fee (up to 1.74¢ at full rate). Public information that
moves fair value by more than that is absorbed in the first 60 ms (`../2026-12-16-mm-delta-taker/
SPEED-20-60MS.md`). After that, nothing tested here is large enough to pay the cost.

Not preregistered. The best estimate is about +$200 to +$270 a day at full fee (three terms, no constant) with t below 1, which
would need about 30 days of data to confirm or reject. It does not justify opening a sealed
period on its own.
