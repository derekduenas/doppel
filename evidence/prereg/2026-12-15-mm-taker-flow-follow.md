# Pre-registration: 15m taker-flow follow, one look on TEST2a

Date: 2026-12-15. Written before any sealed data is decoded. Simulation only; no orders.
Status: frozen. The look has NOT been run and needs the owner's go-ahead.

## Data split (amends 2026-12-14-mm-fresh-split2.md)

| Name | From (UTC) | To (UTC) | Status under this prereg |
|---|---|---|---|
| TEST2a | 2026-12-03 00:00 | 2026-12-06 00:00 | opened once, for this test only |
| TEST2b | 2026-12-06 00:00 | 2026-12-08 12:00 | stays sealed |
| SEALED-A | 2026-11-26 20:00 | 2026-11-28 03:00 | stays sealed |

TEST2a is 288 fifteen-minute blocks if the recording is complete. Blocks with no recorded
15m window are dropped and counted in the report.

## Frozen rule (primary)

Code: `mm/mmx/takers.py` at the commit that adds this file; signal as in
`evidence/2026-12-15-mm-taker-search/candidate_stress.py::sig(5000)`.

- Windows: PM US BTC 15m only.
- Decision grid: every second from start+5 s to end−1 s.
- Signal: net taker contracts over the prior 60 s (prints by receive time, buys minus sells)
  ≥ +5,000 → buy YES at the best ask seen; ≤ −5,000 → sell YES at the best bid seen.
- Conditions: book snapshot at most 1.5 s old and market open; spread ≤ 2¢; at least 20 s to end.
- Order: immediate-or-cancel, up to 100 contracts, at the price seen. At most 3 orders per
  window, at least 10 s apart. Hold to settlement.
- Fill model: strict, 50 ms (first snapshot received after arrival, price seen or better).
- Fee: 0.0695·p·(1−p) per contract, rounded up to a cent per order. Rebated tier pays 30%.
- Settlement: Up iff mean index over [E−60, E−1] ≥ mean over [S−60, S−1], from the recorded index.

## Pass rule

All three must hold on TEST2a:
1. t of block P&L at the rebated fee ≥ +1.65.
2. Total P&L at the full fee > 0.
3. At least 150 filled orders.

Otherwise the rule is dead. No retuning on TEST2a and no second look.

A pass makes it a paper-forward candidate, not a live strategy. Real orders need the owner's
separate written approval and limits.

## Reported but not decisive

- Thresholds ≥8,000 (60 s) and ≥2,000 (10 s); caps 500 and 2,000 with 10 orders per window.
- Latency 250 ms and 1,000 ms.
- Markout of mid against price paid at 10, 60 and 180 s.
- P&L by day; winning and losing blocks; the same rule on 5m windows.

## Power

Design effect: pooled t +2.69 over 317 blocks (0.151 standard deviations per block). This is
inflated by selection from 420 cells.
- If the true effect equals the design estimate: expected t on 288 blocks about +2.6; chance
  of passing rule 1 about 82%.
- If the true effect is half of it: expected t about +1.3; chance about 36%.
- If the true effect is zero: chance about 5%.

## Known weaknesses going in

- Markout after entry is negative on design data; all profit arrives at settlement.
- One design day carries 48% of the pooled profit.
- The strict fill model is unverified against live orders.
