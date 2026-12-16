# Kalshi hourly BTC ladder, model v2 (ladder width vs recent volatility; ladder centre vs Binance): replication rule before data

Date: 2026-12-16. Committed while set R was still downloading and before any R event was analysed.
This is a second hypothesis on R, alongside `2026-12-16-mm-kalshi-ladder-fade.md`. Two tests on
one set: read each at about half its face value.

## Where it came from (design data, already seen)

`evidence/2026-12-16-mm-kalshi-ladder/analyze2.py` on DESIGN A+B (369 hourly events). Eleven
terms were tried. Three kept their sign in both halves and were kept after seeing both:

| Term | Meaning | A | B | A+B |
|---|---|---|---|---|
| vr15 | z × ln(ladder std ÷ Binance realised vol over 15 min, scaled to the time left) | −0.456 | −0.415 | −0.454 (t −2.1) |
| vr240 | same with 240 min | −0.828 | −0.468 | −0.735 (t −2.5) |
| bdev | (ladder centre − Binance perp) minus its own 60-min mean, in ladder stds | +1.605 | +1.796 | +1.644 (t +2.2) |

Out of half the model's log loss beat the market's both ways (0.4790 → 0.4771, 0.4869 → 0.4826).
Taker P&L at a 2¢ margin, 100 contracts an order, full fee: A→B +$34 (t 0.1), B→A +$1,993 (t 2.5).
Selection from eleven terms inflates all of this.

## Set R

Hourly KXBTCD events closing 2026-10-31T01Z to 2026-11-16T00Z, as in the fade prereg.

## Frozen rule

- Snapshots, ladder fit and filters exactly as in `analyze2.py` at this commit.
- Model: logit p = logit(mid) − 0.454·vr15 − 0.735·vr240 + 1.644·bdev. No refit on R.
- Order: buy YES at the ask when 100p − ask − fee ≥ 2¢, or NO at 100 − bid when
  bid − 100p − fee ≥ 2¢; fee 7·p·(1−p) cents; the single best order per event and snapshot;
  100 contracts; held to settlement.
- Command: `analyze2.py set=R frozen=vr15:-0.454,vr240:-0.735,bdev:1.644 margins=2`

## Pass mark (both needed)

1. Strength of the frozen index on R: in logit p = logit(mid) + λ·index, λ > 0 with t ≥ 1.65
   (clustered by event).
2. The frozen rule's P&L on R is positive.

## What each outcome does

- Pass: download October (set R2) for a second replication with the same frozen rule; only if
  that also passes does the model go to the one look at TEST. A pass is not a result: candles
  carry no depth, so size is unknown until live depth is measured.
- Fail: v2 is dropped. TEST stays unopened for it.
