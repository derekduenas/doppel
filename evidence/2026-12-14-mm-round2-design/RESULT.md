# mm-fresh round 2, design phase (DESIGN2 only): no candidate, TEST2 unopened

Data: release `mm-input-20261214`, DESIGN2 = window starts 2026-11-28 03:00Z .. 2026-12-03 00:00Z
(split pre-registered in acbfee5 before any new tape was opened). 928 windows (696 5m).
Simulator: corrected v1 simulator (execution-time prints, queue / print-through / cross fills).
All numbers below are simulation outputs of the runs in `design2-runs.jsonl`.

## 1. Who moves first (receive time at the nyc1 recorder, 100 ms grid) — `leadlag-design2.txt`
- Receive lag p50: Coinbase L2 8.6 ms, Coinbase trades 18.5 ms, Binance perp 85.7 ms,
  Hyperliquid 323 ms, Gemini L2 368 ms (p90 5.4 s).
- Correlation with the PM US BTC 5m mid one step later (+100 ms): Binance perp 0.254,
  Coinbase trades 0.183, Coinbase L2 mid 0.134, Gemini 0.028. Same-bucket: 0.28 / 0.22 / 0.29.
- PM mid vs Coinbase L2 mid: PM-first 0.158 vs Coinbase-first 0.134. PM US is not simply
  following US spot.

## 2. Makers on DESIGN2
- Frozen v1 (killed on its holdout): -$192, CI90 [-458, +59], 49k contracts.
- Sentinel (book mid + Binance nowcast + one-sided guard), 12 configurations in total, all negative:
  -$453 to -$12,490, -1.0 to -2.0 c/contract. The nowcast adds ~$2.5k, the guard ~$1k, against
  losses of $9-12k at h=2c. Quoting only into wide books loses more per contract (sweeps).
- No configuration is close to break-even, so no round-2 prereg is written and TEST2 stays sealed.

## 3. Why — `diag-toxic2.txt` (fills of one fixed Sentinel run, every third window)
- 5 s markout -1.02 c/contract over 307k contracts.
- No fast feed shows the danger before the fill: an adverse move >= 0.5 c of P(Up) in the 1 s
  before the fill precedes 19-25% of fill volume and 32-38% of the loss (best: Coinbase trades).
  Fills with no such precursor still lose 0.8-0.95 c.
- The move *after* the fill correlates 0.37-0.40 with the loss for Binance and Coinbase.
- Queue fills at our price earn +1.2 c; sweeps through our level (57% of volume) lose 1.3 c.

Reading: PM US takers act at the same time as, or before, US spot and Binance as seen from nyc1.
Faster spot data does not remove the adverse selection. The remaining untested candidate is
the Kalshi KXBTC15M book (same contract; an earlier probe found PM US follows Kalshi within a
median 0.08 s). Next step: Kalshi book data overlapping DESIGN2 from the Ohio host, same tests.
