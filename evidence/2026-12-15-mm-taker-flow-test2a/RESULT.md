# One look at TEST2a: 15m taker-flow follow

Date: 2026-12-15. Simulation on recorded data; no orders were sent.
Prereg: `evidence/prereg/2026-12-15-mm-taker-flow-follow.md` (commit 0fa74a1).
Test script committed before any sealed hour was decoded (commit 8a7a43d).

## Verdict: DEAD

The frozen rule lost money on the three sealed days. It fails two of the three pass rules.

| Pass rule | Needed | Got | Result |
|---|---|---|---|
| t at the rebated fee | ≥ +1.65 | −1.19 | fail |
| Profit at the full fee | > $0 | −$1,946 | fail |
| Filled orders | ≥ 150 | 623 | pass |

Primary run: 700 orders, 623 fills, 53,093 contracts, gross −2.48¢ per contract,
−$1,506 at the rebated fee. All 288 blocks were present.

By day at the rebated fee: 12-03 +$133, 12-04 −$1,030, 12-05 −$610.
98 winning blocks against 148 losing.

## Secondary runs (not decisive; all negative)

| Run | Profit, rebated | t rebated | t full fee |
|---|---|---|---|
| Threshold 8,000 over 60 s | −$1,377 | −1.45 | −1.65 |
| Threshold 2,000 over 10 s | −$2,222 | −2.08 | −2.56 |
| Same rule on 5m windows | −$448 | −0.16 | −0.76 |
| 500 contracts, 10 per window | −$20,088 | −2.16 | −2.52 |
| 2,000 contracts, 10 per window | −$42,745 | −2.11 | −2.44 |
| Latency 250 ms | −$1,570 | −1.32 | −1.66 |
| Latency 1,000 ms | −$1,660 | −1.59 | −1.91 |

Markout of mid against price paid: −0.31¢ at 10 s, −0.29¢ at 60 s, −1.17¢ at 180 s.

## Reading

The design-period profit (+$4,021 over 3.3 days, t +2.69) was luck from picking the best of
420 variants. The warning sign seen before the test, that the price never moved our way after
entry, was the correct signal. Sizing up would have multiplied the loss.

## State of the sealed data

- TEST2a (12-03 to 12-06): spent for PM US 15m and 5m books and the index. No other stream
  from these days was downloaded or decoded.
- TEST2b (12-06 to 12-08 12:00Z) and SEALED-A: still sealed and unopened.

## Deviation notes

- The fair-value track was not built for TEST2a; the rule does not read it. A placeholder was
  passed, so no window was dropped for lack of a track (design periods dropped 4 of 928).
- Blocks are the 15-minute blocks with a recorded 15m window, as the prereg says; all 288 qualified.
