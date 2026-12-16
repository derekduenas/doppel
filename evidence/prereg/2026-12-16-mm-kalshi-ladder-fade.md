# Kalshi hourly BTC ladder: replication of the 30-minute fade. Rule and pass mark, before data.

Date: 2026-12-16. Committed before any event in set R was requested from Kalshi.

## Where the idea came from (design data, already seen)

`evidence/2026-12-16-mm-kalshi-ladder/analyze.py` on DESIGN A+B (360 hourly events,
2026-11-16 to 2026-12-02). Of five terms tried, one had the same sign in both halves:
`mom` = (ladder centre now − ladder centre 30 minutes ago) ÷ ladder std. Coefficient −0.086,
t −2.3 pooled (A −0.066, B −0.158). One of five terms at this level is not far from chance.
Out of half, the taker rule made +$339 (A→B) and +$674 (B→A) at a 2¢ margin, t(event) 2.1 and 0.9.

## Set R

Hourly KXBTCD events closing 2026-10-31T01Z to 2026-11-16T00Z (384 events). Not downloaded,
not seen. Downloaded by `fetch.py older`.

## Frozen rule

- Snapshots 45, 30, 15 and 5 minutes before each close, strikes and ladder fit exactly as in
  `analyze.py` (mid 5–95, spread ≤ 4¢, at least 3 strikes, 60 minutes of ladder-centre history
  with at least 30 one-minute changes).
- Model: logit p = logit(mid) − 0.086 × mom. No other term, no refit on R.
- Order: buy YES at the ask when 100p − ask − fee ≥ 2¢, or NO at 100 − bid when
  bid − 100p − fee ≥ 2¢; fee 7·p·(1−p) cents. The single best order per event and snapshot,
  100 contracts, held to settlement.

## Pass mark (both needed)

1. The `mom` coefficient fitted on R alone is negative with t ≤ −1.65 (clustered by event).
2. The frozen rule's P&L on R is positive.

## What each outcome does

- Pass: refit on A+B+R, freeze, and take the one look at TEST (2026-12-08T13Z to 2026-12-16).
  A pass here is not a result; candles carry no depth, so capacity is unknown.
- Fail: the fade is dropped and TEST stays unopened for this idea.
- R's first event in the series' final-hour chain has no prior hour for the ladder-centre
  history; events without the required history are skipped by the same rule as in design.
