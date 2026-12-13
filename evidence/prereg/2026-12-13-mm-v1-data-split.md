# Preregistration: market-maker v1 data split (frozen 2026-12-13, before any holdout run)

Venue: Polymarket US BTC Up/Down 5m and 15m (WS books and prints), replayed by `twin.engine.WindowSim`
(unchanged; evaluator hash `c2d01f50…`).

Recorded hours available offline in this session (release `exam-input-20261126`): 2026-11-25 22:00 to
2026-11-26 20:00 UTC for every stream the quoter reads (pmus_ws_5m, pmus_ws_15m, ref_brti_raw,
spot_coinbase, spot_kraken, spot_bitstamp, kalshi_books).

- **DEV:** [2026-11-25T22:00Z, 2026-11-26T10:00Z). All design, diagnosis and parameter choice.
- **HOLDOUT:** [2026-11-26T10:00Z, 2026-11-26T20:00Z). Not run by any quoter code until the v1 rules,
  parameters and pass criteria are committed in a separate preregistration. One look.

Before this file: one baseline run of the sealed genome `h1-maker-h1` on 2026-11-26 00:00–02:00 (inside DEV).
Nothing in HOLDOUT has been simulated by quoter code. The 10-hour holdout is small (about 120 BTC 5m windows),
so it can kill a strategy but cannot prove one. A pass leads only to a forward paper test on Apex tape
recorded after this date.
