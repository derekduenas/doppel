# Pre-registration: data split for Kalshi perpetual futures (public tape)

Date: 2026-12-17, written before any perps trade history was downloaded. Research only; no orders.

Read so far: the public catalog (146 perps; ticker, asset class, 24-hour volume, open interest,
best bid/ask and sizes at one moment for 100 of them), one order-book snapshot each for KXBTCPERP
and KXGOLDPERP, two trade records, one candle and two funding records used to find the public
endpoints, and Kalshi's help pages on fees, funding and hours. Fee rates themselves are not known
to me (the fee page refused the request).

Sets, by trade time (UTC), for every perp:
| Set | Dates | Status |
|---|---|---|
| DISCOVERY | 2026-12-14 00:00 to 2026-12-17 00:00 | free for exploration |
| ARCHIVE | before 2026-12-14 00:00 | sealed |
| FORWARD | from 2026-12-17 00:00 | sealed |

Rules: nothing from a sealed set is downloaded, counted or plotted until a rule or hypothesis is
frozen in a committed and pushed amendment. Cluster for statistics = 15-minute block. A result is
a finding only if a frozen statistic passes on a sealed set at one-sided p <= 0.005 (studentized
block bootstrap, 200,000 resamples, seed 1). Results are before fees unless a fee is stated.
