# Kalshi hourly BTC ladder (KXBTCD): data split, fixed before analysis

Date: 2026-12-16. Written and committed before the analysis script was run on the full download.
(It was dry-run once on the first 36 hourly events of 2026-11-16/17 to find bugs; those events
are in DESIGN.)

Source: Kalshi public REST history, unauthenticated: settled markets (strike, settlement value)
and 1-minute candles (closing yes bid/ask) for strikes within 0.7% of the settlement value.
Scripts: `evidence/2026-12-16-mm-kalshi-ladder/fetch.py`, `analyze.py`.

| Set | Hourly events closing | Use |
|---|---|---|
| DESIGN A | 2026-11-16T00Z to 2026-11-27T00Z | fit and explore |
| DESIGN B | 2026-11-28T04Z to 2026-12-03T00Z | fit and explore; out-of-half checks against A |
| TEST | 2026-12-08T13Z to 2026-12-16T00Z | one look, only after a rule and pass mark are committed |

- Dates sealed for the PM US and Kalshi 15-minute work (2026-11-27T01Z to 2026-11-28T03Z,
  2026-12-03T00Z to 2026-12-08T12Z) are not requested from Kalshi at all.
- The TEST market list (strikes and settlement values) is downloaded with the rest, because the
  downloader needs the settlement value to choose strikes. `analyze.py` drops every market
  closing at or after 2026-12-08T13Z before doing anything else. I have not looked at TEST
  settlement values or candles.
- Known limit: candles carry prices only, not depth. Any P&L assumes 100 contracts at the
  quoted price. A live depth check is needed before any number here is read as capacity.
- Nothing here sends orders or uses an account.
