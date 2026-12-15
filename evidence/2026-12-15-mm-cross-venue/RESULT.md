# Cross-venue (PM US vs Kalshi) and Kalshi-lead on BTC 15-minute windows

Date: 2026-12-15. Simulation on recorded data; no orders were sent.
Data: K-DESIGN, 2026-11-26 20:00Z to 2026-11-27 01:00Z (5 hours, 20 windows), the first part
of the only period where both books were recorded. Split: `evidence/prereg/2026-12-15-mm-kalshi-split.md`.
K-TEST (01:00Z to 04:45Z) is still sealed: no rule came out of design worth testing.

## Verdict

Neither idea makes money as a taker on this sample.
- **Two-leg arbitrage** (buy on one venue, sell on the other): about zero after both fees.
- **Taking Polymarket quotes after Kalshi moves**: loses. The quotes still there when the
  order arrives are the correctly priced ones.

## The two venues

| | Kalshi KXBTC15M | PM US 15m |
|---|---|---|
| Typical spread | 1¢ (0.1¢ near the ends) | 1¢ (2¢ at the 90th percentile) |
| Size at the best price, median | about 4,200 contracts | about 170 contracts |
| Receive delay at the recorder (nyc1) | 21 ms from exchange time | about 50 ms plus 10 Hz snapshots |

- Outcomes agree in 20 of 20 windows. Mid prices differ by 1.4¢ (one standard deviation).
- Kalshi's price changes appear about 100 ms before PM's in our recording (correlation 0.44
  at +100 ms, 0.21 at 0, nothing in the other direction). Most of that is PM's feed delay,
  not a slow PM market: see the fill rates below.

## Two-leg arbitrage (`two-leg-lock.txt`)

- Books are crossed by more than both full fees 1.4% of the time (both directions together).
- Sending both legs when the gap clears both fees, 100 contracts, hedge at the Kalshi quote
  50 ms later:

| Rule | Signals per hour | PM fills | Profit over 5 h, full fees | t (20 windows) |
|---|---|---|---|---|
| Gap ≥ fees, fire at once | 278 | 14% | +$26 | +0.8 |
| Gap ≥ fees + 1¢, fire at once | 124 | 5% | +$41 | +1.5 |
| Gap ≥ fees, held 200 ms | 54 | 21% | +$15 | +1.0 |
| Gap ≥ fees + 0.5¢, held 200 ms | 32 | 5% | $0 | +0.2 |

- Larger size does not help: the PM side shows too little (441 contracts filled at any cap).
- Being 100 ms slower turns it negative; at 1 s the Kalshi quote has moved against us every time.
- Best case is roughly $60 to $250 a day in simulation at t below 1.6. Not a business.

## Taking PM after Kalshi moves (`kalshi-lead-taker.txt`)

Rule: when Kalshi's bid is θ cents above PM's ask (or the mirror), take PM, 100 contracts.

| θ | Signals per hour | Filled | PM price 1 s later vs paid | t |
|---|---|---|---|---|
| 1¢ | 1,478 | 55% | −0.43¢ | −5.1 |
| 2¢ | 500 | 18% | −0.35¢ | −1.1 |
| 3¢ | 251 | 5% | −0.37¢ | −0.6 |

(10 ms from seeing the Kalshi update to the order reaching PM; 50 ms gives the same picture.)

- Large gaps almost never fill: PM had already repriced and our feed had not shown it yet.
- Hedging each fill on Kalshi nets −$230 to +$15 over 5 hours at full fees.

## What the 5 hours do show (`pm-takers-vs-kalshi.txt`, `maker-warning.txt`)

- PM takers trade in the direction Kalshi has just moved (+0.44¢ over the prior second) and
  still lose in every bucket at 30 s.
- The resting side of all PM trades earned +0.72¢ per contract at 5 s and +1.30¢ at 30 s
  before fees, on 1.57 million contracts: about $11,000 to $20,000 in 5 hours across all
  makers together, with a zero maker fee.
- A Kalshi warning does not pick out the bad fills. Fills a maker would dodge by pulling
  when Kalshi moved 1¢ against it earn +0.39¢ to +0.75¢ at 5 s, about the same as the fills
  it would keep (+0.71¢ to +0.78¢).

So the money in these windows goes to resting orders, not takers, and to makers at the front
of the queue. Our simulated maker lost because it sat at the back and was filled mainly when
the level was swept.

## Spot lead

Not rerun here. On DESIGN2 (2.4 days) a Binance/Coinbase-triggered taker was profitable only
under a fill model that assumed vanished quotes were ours; once fills had to be proven, 98%
of 2,160 variants were negative (`evidence/2026-12-15-mm-sweeper`). The Kalshi result above
is the same finding with a better lead signal.

## Limits

- Five hours on one evening, 20 windows.
- Fees: PM 0.0695·p·(1−p), Kalshi 0.07·p·(1−p), neither reconciled to a statement.
- PM fills use the first book snapshot whose venue time is at or after order arrival; this
  was not checked against live orders.
- A flaw in my first pass (mid price of a one-sided book) was fixed before these numbers.
