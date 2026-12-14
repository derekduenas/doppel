# mm: a market maker for Polymarket US BTC Up/Down windows (research and paper only)

Written from scratch: no code from the rest of this repository is imported. Nothing here places,
cancels or signs orders, or reads credentials.

## Pieces

| module | what it does |
|---|---|
| `mmx/tape.py` | reads recorded `.dtape.zst` hours (zstd, one JSON record per line) |
| `mmx/extract.py` | turns tape hours into numpy caches: PM US BTC books (10 levels) and prints, Coinbase/Kraken/Bitstamp BTC trades, index seconds |
| `mmx/data.py` | loads windows; settlement rule |
| `mmx/fair.py` | model P(Up) from the settlement math, the live index feed and a Coinbase nowcast |
| `mmx/sim.py` | exchange simulator for our post-only orders (latency, rejects, queue, fills) |
| `mmx/quoter.py` | quoting policy |
| `mmx/run.py` | replay over windows, P&L, markouts, window bootstrap; refuses the holdout without a committed prereg |

## Facts established on DEV (2026-11-25 22:00 to 2026-11-26 10:00 UTC)

- **Settlement.** Up iff mean index over [E-60, E-1] >= mean index over [S-60, S-1]. This matches
  the venue's settlementPx on 160/160 windows with a clean 0/100 settlement. A single-second
  opening price A(S-1) gets 7 of the 160 wrong.
- **Index timing.** `ref_brti_raw` is keyed by value time, and each record also carries the
  recorder's receive time (p50 0.64 s after the second). That makes it the causal feed used now.
  The 5 s live poller (`ref_brti_live`) runs about 4 s behind.
- **Print timing.** PM US delivers some prints late (doppel E33). The simulator and `pie.py`
  place prints at min(tradeTime, receive).
- **Spot vs index.** Index 1-s changes line up with Coinbase at lag 0 (corr 0.66; Kraken 0.39 at
  +250 ms; Bitstamp 0.26). Coinbase minus index has sd ~$10 and decays with a time scale of ~40 s.
- **Model vs market.** The model fair does not predict outcomes better than the book mid (logit
  blend weight on the model -0.1, 90% CI [-0.58, 0.82]). Its 1-s changes explain <1% of the next
  mid changes.
- **Quoting.** A fixed spread loses on every setting tried (-0.5 to -0.7 c/contract). The half-spread
  has to scale with the model's price volatility. Leaning quotes halfway toward the model
  (beta 0.5) and skewing for inventory gives the frozen v1 below.

## Fill model and its limits

Pessimistic on queue and on book-through fills (see `sim.py`). No market impact is modelled; at
10 contracts against levels of hundreds, this is a small-size result only. Maker fee 0 per the
repo's venue notes (not reconciled to statements); stresses at 0.5 and 1 c/contract.

## Run

```
python -m mmx.extract <tape_dir> <cache_dir> 20261126/10     # hours before the cutoff only
python -m mmx.run --cache <cache_dir> --tracks dev-tracks.pkl --from 2026-11-25T22:00 --to 2026-11-26T10:00
```

## Status

- **v2 design round:** no candidate. The maker pie is real but goes to faster, better-informed quoters
  (`evidence/2026-12-14-mm-maker-pie`, `evidence/2026-12-14-mm-v2-design`). The next step needs new
  recordings (`FORWARD-TAPE.md`).

v1 was preregistered and **killed** on its one holdout look: -$97 on 160 windows, 90% CI
[-$191, -$6]. See `evidence/2026-12-14-mm-fresh-v1/RESULT.md`. The data layer, settlement rule,
simulator and scoring stand; the quoting policy does not.
