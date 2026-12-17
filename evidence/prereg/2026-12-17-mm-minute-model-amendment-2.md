# Amendment 2: the frozen rule on two series never requested, NEAR and ZEC (2026-12-17)

Amends `2026-12-16-mm-minute-model-amendment-1.md`. Written and pushed before any price, strike,
candle or result of KXNEAR15M or KXZEC15M is requested. What was read from them before this file:
close times of their market records, to learn how far back they go (both: first market
2026-06-30, 10,258 markets in the historical tier, 6,565 in the live tier).

## Where amendment 1 ended

- ARCHIVE-B (May to August 2026, six coins): R1 +1.495 c per contract after fee, slot-clustered
  t 9.03; R2 +1.661 c, t 5.66; bootstrap-t p below 1/200,000 for both. Pass at the archive step.
  An independent reviewer reproduced R1 to the digit from raw files and found no look-ahead.
- FORWARD (2026-11-03 to 11-25 22:00): R1 +0.148 c, t 0.27, p 0.41; R2 +0.008 c. Label under
  amendment 1: **archive pass, not confirmed on recent data**. SPARE: R1 -0.47 c, R2 -0.71 c.
- Post hoc description (`decay.py`, decides nothing): between May and November the median spread
  on R1's trades fell from 2.0 c to 0.3 c and the median Kalshi volume in the signal minute rose
  from about 130 to about 4,600 contracts. The blend's Brier advantage over the mid went from
  12.2e-4 (t 10) in May to about zero in November. With the law refitted on the 38 days before
  FORWARD, R1 on FORWARD is -0.45 c. The market absorbed the information.

## The question

Does the edge follow the age of a market or the calendar? NEAR and ZEC opened on 2026-06-30, three
and a half to six months after the six coins. If the edge belongs to young markets, it may still
be there in their November and December. If the same quoting firms price every coin with one
model, it will be gone there too.

## Rules, law, code

R1 (primary), R2 and R3 (secondary), with the numbers of amendment 1, unchanged. Law: the archive
procedure, unchanged: `law.py fit` per coin on the 38 days of Binance spot before the set (for
NZ-RECENT: 2026-09-26 to 2026-11-03, one law used for all three pieces; for a month of NZ-HIST:
the 38 days before that month). Spot: Binance 1-second closes for NEARUSDT and ZECUSDT, 1-second
lag, the spot-gap rule as before. The code path is the study's (`fetchmin`, `panel`, `law`,
`rules`, `test`), run through `nz.py`, which only swaps the coin list, the output folder and the
set dates below.

## Sets (window close, UTC)

- **NZ-RECENT**, the one look that decides: after 2026-11-03 00:00 to 11-25 22:00, after
  2026-11-28 03:00 to 12-03 00:00, and after 2026-12-08 12:00 to 12-12 00:00. These are the
  ranges already opened or free for the six coins; no range closed elsewhere is touched.
- **NZ-HIST**, sealed until NZ-RECENT is printed, then one run, context only: after 2026-07-01 to
  2026-11-03.
- Not requested for these series: everything else, including 2026-12-12 onward.

## Test

Mean result per contract after fee (7 c x p x (1 - p)), raw, one contract at the closing quote of
the decision minute. Slot-cluster bootstrap-t, one-sided, 200,000 resamples, seed 1.

- R1 on NZ-RECENT, one run of `nz.py test`: **finding on recent data (displayed quotes, one
  contract)** if the mean is above zero with p <= 0.005 and the whole-cent-entry variant is above
  zero. Otherwise **fail**, and R1 is closed as a taker rule on Kalshi 15-minute coin windows
  unless the live test of `2026-12-17-mm-minute-model-live.md` says otherwise.
- R2 and R3: reported with their p-values; a secondary pass needs p <= 0.001.
- If fewer than 700 slots have an R1 trade, a fail is labelled "underpowered".
- NZ-HIST decides nothing. It is reported as "present historically" or "absent historically".

The look is spent when any result line is printed. Coverage counts may be printed first.

Expected result, stated before the look: a pass is unlikely, 10 to 15%. Favourites lost money in
November on all six coins, the windows are the same 15-minute slots, and the quoting firms are
probably the same.

## Description lines (not tests)

As in amendment 1: by coin, by piece, by time left, first signal per window, one-minute delay,
worst quote of the next minute, without the law, fee rounded up, whole-cent entry, sub-penny
share, spread and volume at the signal minute, t by day.
