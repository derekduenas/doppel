# Kalshi hourly BTC ladder: amendment 1 (data flaw fixed; rules re-frozen before any look at R)

Date: 2026-12-16. Committed before any event of set R was analysed. Amends
`2026-12-16-mm-kalshi-ladder-fade.md` and `2026-12-16-mm-kalshi-ladder-v2.md`.

## What went wrong

The first download kept strikes within 0.7% of each event's settlement value, so whether a strike
was in the data depended on the outcome (26% of live strikes missing 45 minutes before the close).
Found by my own check before R was analysed. Detail and measurements:
`evidence/2026-12-16-mm-kalshi-ladder/download-window-flaw.txt`.

## Fix

`fetch.py exante`: strikes on the $100 grid within 2% of the Binance perp close one hour before the
event closes. Design and R downloaded again with it. `analyze.py` and `analyze2.py` now read only
the clean files. The partial first download of R (146 events) was never analysed and is not used.
TEST was also first downloaded with the flawed window; it stays unread and must be downloaded again
with the clean window (and its Binance bars) before any look.

## What the clean design data show (358 to 359 events, about 8,000 rows)

- Fade (`mom`): −0.059 (t −1.4) pooled; out of half +$101 and −$100 at a 2¢ margin. Weaker than on
  the flawed data.
- Model v2 (`vr15`, `vr240`, `bdev`): vr15 about zero; out of half −$224 and +$393 at 2¢.
- Favourites under-priced, long shots over-priced (`ls` = z): +0.153 (t 2.2); A +0.155, B +0.145.
  The flawed window had hidden this. Alone it leaves under 1¢ after fee and spread.
- `ls` with `bdev`: positive out of half both ways at 0.5¢, 1¢ and 2¢ margins, t(event) 0.4 to 1.1.

## Rules for R after this amendment

1. **Fade: runs as preregistered.** Frozen coefficient −0.086, 2¢ margin, both pass marks unchanged.
   Command: `analyze.py mom R` (now on the clean R file).
2. **Model v2 with vr15, vr240, bdev: withdrawn.** Its coefficients came from the flawed download.
   It is not run on R.
3. **New rule, frozen now from the clean design fit:**
   logit p = logit(mid) + 0.159·z + 1.908·bdev
   (z = Φ⁻¹(mid); bdev = ladder centre minus Binance perp, less its own mean over the prior 5 to
   60 minutes, in ladder stds, clipped to ±3). Buy YES at the ask when 100p − ask − fee ≥ 1¢, or NO
   when bid − 100p − fee ≥ 1¢; fee 7·p·(1−p) cents; best single order per event and snapshot;
   100 contracts; held to settlement.
   Command: `analyze2.py set=R frozen=ls:0.159,bdev:1.908 margins=1`
   Pass mark, both needed: the frozen index's strength λ on R is positive with t ≥ 1.65
   (clustered by event), and the rule's P&L on R is positive.

Two rules are tested on one set, so each result counts for about half its face value.

## What each outcome does

- Rule 3 passes: download October (set R2) with the clean window for a second replication with the
  same frozen rule. Only a second pass leads to the one look at TEST. A pass is not a result:
  candles carry no depth (one live snapshot is in `depth-snapshot-2026-12-16T0450Z.txt`).
- Rule 3 fails: dropped. The fade's outcome is handled as in its own prereg.
