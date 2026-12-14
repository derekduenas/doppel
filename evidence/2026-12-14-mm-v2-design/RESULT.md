# mm v2 design round: no candidate (nothing preregistered)

Design data: DEV and the spent v1 holdout (22 h, 339 BTC windows), both used for design. No test was
run, and none is claimed.

## Simulator corrections in this round (from doppel's probe findings, implemented independently)

- **Execution-time prints.** A print fills at min(tradeTime, receive), not at receive (E33: p90 1.2 s
  late, p99 139 s). Before this fix, late prints filled quotes placed after the trade.
- **Index feed.** Raw index seconds at the recorder's receive time (p50 0.64 s, p90 0.86 s after the
  second) replace the 5 s live poll (about 4 s).
- **Multi-order support**, so a ladder can rest at several prices and keep its queue place.

## Results, corrected simulator (P&L, 100 ms latency, maker fee 0)

| policy | DEV | spent holdout |
|---|---|---|
| v1 frozen (beta 0.5, k_vol 2.5, skew 0.2) | +$232 [+94, +376] | -$194 [-324, -60] |
| v1 with beta 0 | +$11 [-87, +97] | -$192 [-314, -68] |
| v1, k_vol 1.5, beta 0 | -$231 | -$498 |
| fixed 1 c half-spread | -$3,222 | -$3,451 |
| ladder d 3, k_vol 3, 2 levels | -$21 [-175, +113] | -$217 [-409, -22] |
| ladder d 4, k_vol 3, 1 level | -$45 [-166, +60] | -$141 [-294, -5] |
| ladder d 3, k_vol 2, 1 level | -$10 [-150, +137] | -$391 [-561, -201] |
| ladder d 2, fixed | -$2,059 | -$2,418 |

Under the old receive-time accounting, 18 ladder variants were also run on both periods. All 18 lost on the spent period.

- **The model with the faster feed.** It still loses to the book mid on log loss at every time-to-end
  bucket in both periods (final 30 s: 0.219 vs 0.194 on DEV, 0.286 vs 0.207 on the spent period).

## Diagnosis

The pie is real (`evidence/2026-12-14-mm-maker-pie`), but the fills a slow quoter gets are the wrong ones.
- Book-through fills (the market moving through the quote) carry the losses.
- Incumbents see moves sooner. The market prices the index better than a Coinbase-trade nowcast does,
  and PM US follows Kalshi within about 80 ms (doppel E38).
- Incumbents also re-quote faster: the reverse-engineered maker posts and pulls on sub-second
  timescales, with 0.3% of posts filled (E39).

With the public data in the published tape, no quoting rule found here survives both periods.

## What would change the answer (needs new recordings; see `mm/FORWARD-TAPE.md`)

1. **Real-time index replica** from the seven constituent L2 books. doppel already has a Rust
   implementation that is bit-exact to the reference (`crates/doppel-fair`), but no published tape has
   the `spot_l2_*` streams, and it has not been validated against published BRTI.
2. **Kalshi BTC 15m websocket book** as a leading signal for cancels (E38).
3. **Measured order round-trip time** from Apex to PM US. The replay assumes 100 ms one way.
