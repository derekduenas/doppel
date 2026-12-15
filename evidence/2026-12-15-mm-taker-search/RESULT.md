# Full taker-strategy search on PM US BTC windows (design data only)

Date: 2026-12-15. Simulation on recorded data. No orders were sent. TEST2 and SEALED-A are unopened.

## Verdict

No taker strategy reaches the level that rules out luck. One idea held up in both design
periods and is worth a single check on sealed data: **follow heavy one-sided taker flow in the
15-minute windows.** It has a warning sign (below), so it is a candidate, not a finding.

## What was searched

- 420 strategy × window-type cells with at least 30 fills (`taker-rank.txt`), from these families:
  model edge, price-move follow and fade (5/30/60 s), taker-flow follow and fade (10/60 s),
  Binance-lead follow and fade (1/5 s), book-imbalance follow and fade, price band × time to end
  × side, late lock, and 5m-versus-15m coherence.
- Each strategy: a decision on a 1-second grid from data already received, an
  immediate-or-cancel order of up to 100 contracts at the best price seen, hold to settlement.
- Fill model ("strict"): the order arrives 50 ms later and fills only against the first book
  snapshot received after arrival, at the price seen or better.
- Fee 0.0695·p·(1−p) per contract, rounded up to a cent per order; "rebated" pays 30% of it.
- Score: t = mean ÷ standard error of settlement P&L per 15-minute block.
- Periods: DESIGN2 (232 blocks, 2.4 days) to rank; DEV+SPENT (85 blocks, 0.9 days) to replicate.

## Search result

| | Value |
|---|---|
| Cells with positive t at the rebated fee | 35% |
| Median t at the rebated fee | −0.47 |
| Best t at the rebated fee | +2.33 |
| Best t at the full fee | +2.13 |
| Largest t expected from 420 zero-edge tries | about 3.5 |
| Top-decile DESIGN2 cells still positive on DEV+SPENT | 31% |
| Rank correlation of t between the two periods | +0.03 |

The top cell (fade a 4¢ move in 5 s, 15m, 30–120 s to end: t +2.33) reverses to t −2.03 on
DEV+SPENT. Most of the top 25 reverse the same way.

Other families:
- Coherence between a 5m and a 15m window ending together: best t +1.10 on 57 orders.
- Late lock: almost no fills.
- Model edge: best t +1.14.
- Buy the favourite late in 5m windows: positive on DEV+SPENT, about zero on DESIGN2, pooled t below 1.

## The candidate: follow 15m taker flow

Rule: in a 15m window, when net taker volume received over the last 60 s is at least 5,000
contracts one way, the spread is 2¢ or less and at least 20 s remain, take up to 100 contracts
in the same direction at the best price seen; at most 3 orders per window, 10 s apart.

| Period | Fills | Gross per contract | P&L rebated | t rebated | t full fee |
|---|---|---|---|---|---|
| DESIGN2 | 543 | +6.33¢ | +$2,735 | +2.14 | +1.88 |
| DEV+SPENT | 156 | +10.64¢ | +$1,286 | +1.65 | +1.53 |
| Pooled (317 blocks, 3.3 days) | 699 | +7.26¢ | +$4,021 | +2.69 | +2.40 |

Pooled, other settings (`candidate-probe.txt`). These were looked at after the search, so their
t-scores are inflated by choice:

| Setting | P&L per day, rebated | t rebated | t full fee |
|---|---|---|---|
| ≥5,000 over 60 s, 100 contracts, 3 per window | +$1,218 | +2.69 | +2.40 |
| ≥8,000 over 60 s, 100 contracts, 3 per window | +$954 | +3.15 | +2.97 |
| ≥2,000 over 10 s, 100 contracts, 3 per window | +$853 | +2.43 | +1.99 |
| ≥5,000, 500 contracts, 10 per window | +$7,184 | +2.30 | +2.00 |
| ≥5,000, 2,000 contracts, 10 per window | +$9,713 | +1.77 | +1.47 |
| Same rule on 5m windows (≥5,000) | −$1,159 | −1.42 | −2.03 |

Stress checks (`candidate-stress.txt`):
- **Speed does not matter.** At 250 ms latency t is +2.86; at 1,000 ms it is +2.83 with 75% of
  orders filled. This is not a race.
- **Days.** DESIGN2 by day: −$225, $0, +$439, +$1,945, +$576. DEV+SPENT: +$202, +$1,084.
  One day (12-01) is 48% of the pooled profit. 147 winning blocks against 120 losing.
- **Not plain price momentum.** Following a 4¢ price move over 60 s loses (t −2.08). The flow
  rule does better when the price has moved less than 3¢ (t +2.64) than when it has (t +2.18).
- **Where.** Works in the first 10 minutes (t +2.18 and +1.46); zero in the last 5 minutes.
  Better with the mid between 20 and 80 (t +2.93) and when buying the underdog (t +2.68).

## The warning sign

The price does not move our way after we trade. Mid minus price paid is −0.86¢ per contract
10 s later (t −4.20), −0.97¢ at 60 s and −0.43¢ at 180 s. All of the profit arrives at
settlement, minutes later. That pattern fits two stories:
1. Heavy takers know something about where BTC goes over the next several minutes, and the
   book is slow to price it.
2. Luck: on these days BTC happened to keep going the way the flow pointed. Settlement P&L is
   very noisy (about ±50¢ per contract), so a +7¢ average over 3.3 days is weak evidence.

The design data cannot separate the two. Sealed data can.

## What is not established

- Any profit. Every number here is in-sample and selected from 420 cells plus follow-up probes.
- Real fills. The strict model was not checked against live orders.
- The fee. The schedule and rebate are not reconciled to a statement, and the rebate ends
  2026-12-31; the full-fee column is the one to plan on.

## Next step

`evidence/prereg/2026-12-15-mm-taker-flow-follow.md` freezes the rule and the pass rule for one
look on TEST2a (2026-12-03 to 12-06). The look has not been run.
