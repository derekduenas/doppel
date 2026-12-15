# Pre-registration: split of the Kalshi-overlap hours (round 3, cross-venue)

Written 2026-12-15, before any hour from 2026-11-26 20:00Z onward in SEALED-A was downloaded
or decoded. The only knowledge of these hours is the file manifest (hour coverage, record
counts, byte sizes). It contains no prices, spreads, fills or P&L.

Amends `2026-12-14-mm-fresh-split2.md`, which kept SEALED-A "for a later round". This is
that round: cross-venue work between PM US and Kalshi needs both books, and the release
holds the Kalshi book only for 2026-11-26 20:00Z to 2026-11-27 04:51Z.

## Windows (UTC, half-open, by window start time)

| Name | From | To | Use |
|---|---|---|---|
| K-DESIGN | 2026-11-26 20:00 | 2026-11-27 01:00 | design: any analysis |
| K-TEST | 2026-11-27 01:00 | 2026-11-27 04:45 | sealed; one look after a rule prereg is pushed |
| unused | 2026-11-27 04:45 | 2026-11-27 05:00 | Kalshi tape ends 04:51:46; not used |
| SEALED-A (rest) | 2026-11-27 05:00 | 2026-11-28 03:00 | stays sealed |
| TEST2b | 2026-12-06 00:00 | 2026-12-08 12:00 | stays sealed |

The cut at 01:00 is a clock boundary chosen from hour coverage only: 20 fifteen-minute
windows for design, 15 for the test.

## Rules

- Only K-DESIGN hours are unpacked and decoded now (hours 20-23 of 11-26 and hour 00 of
  11-27). K-TEST hours are not unpacked from the archives until a rule prereg is pushed.
- A window is assigned by its start time and must end before its period's `To`.
- Five hours is a small sample. Settlement P&L over 20 windows cannot establish anything;
  K-DESIGN conclusions rest on per-event measures (price gaps between venues, markouts,
  fill evidence), clustered by 15-minute window.
- A pass on K-TEST would make a rule a paper-forward candidate only. It cannot be confirmed
  further without new simultaneous recording of both venues.
- Simulation only. No orders, no credentials.
