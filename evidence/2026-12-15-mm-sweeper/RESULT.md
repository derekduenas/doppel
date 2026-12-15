# How much could a sweeper make on PM US BTC windows? (design data only; TEST2 sealed)

All numbers are outputs of `mm/mmx/sweeper.py` (existing takers, from public prints) and
`mm/mmx/takerule.py` (a rule we could run, simulated on recorded books) on DEV+SPENT
(2026-11-25 22Z..11-26 20Z) and DESIGN2 (2026-11-28 03Z..12-03 00Z). Fees: THETA 0.0695 * p(1-p);
"reb" = 30% of it (70% rebate through 2026-12-31), "base" = all of it (from 2027-01-01).
The rule's threshold and window were chosen on DESIGN2 after a first look, so every rule figure
is in-sample.

## 1. Existing takers as a group lose
DESIGN2, 94.6M contracts in 1.25M episodes: gross -0.67 c/contract vs settlement, CI90
[-0.93, -0.42]; net of the rebated fee -0.98 c. 15m windows alone: gross +0.17 [-0.49, +0.85],
net -0.15. Deeper sweeps and bigger episodes do not do better. Sweeping is not profitable by
itself; the average taker pays the makers. (About a quarter of executions never print.)

## 2. A signal-driven sweeper (`sweeper-rule-sizing.txt`)
Rule: Binance perp move over 200 ms, converted to cents of P(Up) with the model's dP/dD; at
>= 4 c, take the stale PM US quote with an immediate-or-cancel order (cap = max contracts,
+Nc = how far through the best price it may go).
The answer depends on one unknown: whether the stale quote is still there when we arrive.
- `race` nets out other takers' prints between the snapshot's venue time and our arrival, but
  not maker cancels: an upper bound.
- `strict` fills only against the next snapshot after arrival: a lower bound (it also removes
  events after our arrival, and keeps only the cases where the price did not move).

| window | latency | cap | race net c/ct | race $/day reb | race $/day base | strict $/day reb |
|---|---|---|---|---|---|---|
| 15m | 10 ms | 100 | +1.34 [-0.24, +3.05] | +1,052 | +233 | -176 |
| 15m | 10 ms | 500 | +0.55 [-1.23, +2.49] | +1,492 | -1,308 | -830 |
| 15m | 10 ms | 2000 | +0.86 [-1.17, +3.06] | +3,848 | -805 | +1,363 |
| 5m | 10 ms | 100 | +1.87 [+0.99, +2.86] | +3,798 | +1,792 | +184 |
| 5m | 10 ms | 500 | +2.13 [+1.14, +3.22] | +16,582 | +8,890 | +526 |
| 5m | 10 ms | 2000 | +2.04 [+0.93, +3.19] | +28,590 | +14,743 | -4,600 |
| 5m | 50 ms | 500 | +1.52 [+0.32, +2.65] | +9,325 | +3,274 | -101 |

## 3. Sizing
- Edge per contract is highest at small size and falls as the order reaches through levels:
  at +2 c through the best the 5 s markout turns negative and the edge mostly goes.
- Size at the best when the signal fires: median 122 contracts (15m), 348 (5m); p90 ~1,100-1,250.
  Dollars grow with the cap up to ~2,000 and then stop; the confidence interval widens faster.
- Capital: premium at risk per window, p95: ~$1k at cap 100, ~$3-4k at cap 500, ~$7k at cap 2,000.
- Per-order cent rounding of the fee costs small orders more (a 1-lot pays 2 c instead of 1.74 c).

## Reading
Upper bound (race, rebated fee, 10 ms): roughly $1-4k/day on 15m and $4-29k/day on 5m;
lower bound (strict): about zero. The gap is maker cancel speed inside the ~100 ms snapshot
interval, which recorded 10 Hz snapshots cannot measure. Only real immediate-or-cancel orders
can: fill rate at the touch when the signal fires decides between the bounds. After the rebate
ends the 15m figures are about zero even at the upper bound.
