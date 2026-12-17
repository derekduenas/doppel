# Coin Race (KXCRYPTOLEAD15M): discovery result

**Verdict: no candidate on DISCOVERY, as a taker or as a maker. Nothing was frozen and no sealed
set was opened.** Split: `evidence/prereg/2026-12-17-mm-coin-race-split.md`. Everything below is
DISCOVERY (windows closing 2026-10-10 to 11-03, 2,280 events, five markets each). Paper only.

## The model

`racelaw.py`: for each coin, a volatility forecast scales the move still to come; the joint
distribution of the five scaled moves is taken as observed on spot before DISCOVERY (correlation
0.58 to 0.84 between coins, fat tails included). Probability that a coin finishes highest = share
of those joint draws in which it does. Fitted on spot only. Out of sample on spot it is well
calibrated (`racelaw-fit.txt`: e.g. model 14.6% against 14.5% observed, 48.7% against 48.7%).

## What the market looks like

- Spread at the one-minute close: 6 to 7 c on every coin. The five asks sum to a median of 121 c
  and the five bids to 86 c; a sum-of-prices arbitrage shows in 0.06% of minutes.
- The mid is fair by coin (HYPE mid 31 c, wins 32%; ETH 14 c, wins 13%). Brier per market: mid
  0.1146, model 0.1156. Adding the model to the mid improves it by 1.6e-4 (t 1.3): nothing.
- Kalshi's winner equals the winner by Binance returns in 94.2% of events.

## Taker (`raceexplore1.txt`, `raceexplore3.txt`)

One contract at the closing quote loses 2 to 7 c after fee in every price band, coin and time
band. Trading only when the model beats the price by a margin m loses at every m from 0 to 8 c
(e.g. m = 2 c: buy yes -1.75 c, t -2.3; buy no -3.31 c, t -4.1).

## Maker (`raceexplore2.txt`, `racemm-DISCOVERY.txt`)

- A quote resting one cent inside the spread for a minute, filled only when a trade prints through
  the old quote: -4.07 c per filled contract (t -25). An unattended quote is run over.
- The trade tape (218,897 trades, 271,515 contracts a day): takers as a group are at -0.17 c per
  contract before fees and pay $2,746 a day in fees. **Makers as a group earn $465 a day in
  total.** The wide displayed spread is not income: the trades that happen are the ones the quote
  was wrong for. In the last minute takers are ahead, +0.89 c per contract (t 3.1 per trade).
- A replay of a maker that reprices every second from the model, with spot 1 to 2 s old, loses on
  the real tape alone (-3.7 to -4.6 c per filled contract) and far more once a taker one second
  faster is added. That replay is pessimistic about speed by a factor of about 50, but the group
  figure above does not depend on it: there is no maker pool to take a share of.

## What carries forward

Coin Race is zero-sum before fees, like the single-coin windows; the fee is the only steady
income and it goes to the venue. TEST-RECENT, SPARE and ARCHIVE of this series stay sealed.
