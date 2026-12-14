# Forward tape needed for the next mm test

The 2026-11-25 22:00 to 2026-11-26 20:00 tape is fully used for design. The next preregistered test
needs tape recorded **after the prereg commit**. Agents do not deploy or hold the PM US key, so this
is a step for the lead on Apex.

## What to publish

A GitHub release on derekduenas/doppel, in the same format as `exam-input-20261126`
(hourly `.dtape.zst` plus each stream's `manifest.jsonl` with sha256), covering at least
**7 consecutive days** (about 2,000 BTC 5m windows and 670 BTC 15m windows):

| stream | why |
|---|---|
| `pmus_ws_5m`, `pmus_ws_15m` | books and prints: the market being quoted |
| `spot_coinbase`, `spot_kraken`, `spot_bitstamp` | spot nowcast and volatility |
| `ref_brti_live` | causal index knowledge |
| `ref_brti_raw` | settlement truth (values keyed by value time) |

One asset per stream per day keeps each file under GitHub's 2 GiB asset limit (`clob_btc_5m`
is not needed).

## Needed to have a chance (the v2 round shows a slow, trade-only quoter cannot win)

In order of expected value:

1. **`spot_l2_*` for all seven constituents** (`doppel-taped --only spot_l2`; opt-in, and no unit runs
   it today). It feeds the Rust index replica (`crates/doppel-fair`, bit-exact to the reference), which
   sees index moves before anyone polling the published index. Validate it against `ref_brti_raw`
   ($0.01 p99 target) on the same tape.
2. **Kalshi BTC 15m websocket book** from the Rust recorder (as used for doppel E38). PM US follows
   Kalshi moves within about 80 ms, which makes it a cancel signal. Kalshi's websocket needs the
   owner's API key, so this is the owner's call.
3. **A measured order round-trip** from Apex to the PM US gateway (place and cancel, no fills: e.g.
   post-only far from the touch, then cancel). This needs the signer and is a live action, so it is the
   lead's decision alone. The replay's 100 ms assumption should be replaced by the measurement.

## Rules for the test

The release tag and the first recorded hour must postdate the prereg commit. The prereg names the
range before any of it is read. One look.
