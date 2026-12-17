# Kalshi liquidity rewards: where they are and how crowded (public data, description only)

Date: 2026-12-17, about 05:30 UTC. No orders. Source: public `/incentive_programs?status=active`
and public order books. `period_reward` is in centi-cents (1/10000 dollar) per Kalshi's API page.

- 8,225 markets in 479 series carry a liquidity reward; all are type `liquidity`, discount factor
  0.5, target size 1,000 contracts. Total about $152,600 a day.
- No 15-minute crypto, commodity, FX or index window is on the list. The rewards sit on slow
  markets: film scores, awards, primaries, CPI, weather, shipping counts (`lip-summary.txt`).
- Crowding, 400 best-rewarded markets ($31,441 a day between them): median 5,426 contracts at the
  best bid; 48 have an empty side. Resting 1,000 contracts at the best bid on both sides of each
  would hold a naive 27% of the score ($8,426 a day) with about $413,000 tied up (`crowd-summary.txt`).

Limits of that last figure: one snapshot; my score is an approximation (size halved per cent
behind the best bid) of the published rule (reference price at one fifth of target size, a side
counts only if it reaches target size); other participants would react; any per-account cap is
ignored; and it leaves out the cost of being filled just before the price moves, which is the
main cost of this business. It is an upper bound on reward share, not a profit estimate.
