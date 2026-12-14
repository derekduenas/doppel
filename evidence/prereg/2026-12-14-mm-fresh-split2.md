# Pre-registration: data split for mm-fresh round 2

Written 2026-12-14, before any tape newer than 2026-11-26 20:00Z was downloaded,
decoded or summarized. The only knowledge of the new tape at this point is the
operator's inventory: hour coverage, record counts, reconnect counts and
file-integrity flags. It contains no prices, fills, spreads or P&L.

This file fixes the split only. The strategy, parameters and pass/kill rules for
round 2 go in a separate prereg, written and pushed before the TEST2 window is
opened.

## Source

GitHub release `mm-input-20261214` on the doppel repository.
`SHA256SUMS` sha256 `4b48fa2a4d0dfe068771170adfbe69a2cd9168f9f2adeb9c851d0bb45b12281d`.
`SEGMENTS-SHA256SUMS` sha256 `7b80eadf047cdcfe1d7eb9acead2f005b68037e4aba724dbdff3612953cd5e13`.
Every downloaded asset is checked against `SHA256SUMS` before use.

## Windows (UTC, half-open, by window start time)

| Name | From | To | Use |
|---|---|---|---|
| DEV | 2026-11-25 22:00 | 2026-11-26 10:00 | design (already used) |
| SPENT | 2026-11-26 10:00 | 2026-11-26 20:00 | design (v1 holdout, already looked at) |
| SEALED-A | 2026-11-26 20:00 | 2026-11-28 03:00 | sealed, not used in round 2 |
| DESIGN2 | 2026-11-28 03:00 | 2026-12-03 00:00 | design for round 2 |
| TEST2 | 2026-12-03 00:00 | 2026-12-08 12:00 | one look, only after the round-2 prereg is pushed |

Why this cut:
- The lead feeds (Binance perp, Hyperliquid) and the seven `spot_l2_*` books start at
  2026-11-28 03:46Z, so a design window without them would not let round 2 use them.
- PM US WS tape ends at the 2026-12-08 ~11:39Z recorder crash.
- The cut at 2026-12-03 00:00 is a calendar boundary, chosen from hour coverage only.
  It gives roughly 60 PM US hours to DESIGN2 and roughly 130 to TEST2.
- SEALED-A has PM US, spot trades and the 9-hour Kalshi WS book, but no lead feeds. It
  stays sealed for a later round that does not need them.

## Inclusion rules (fixed now)

- A window is assigned by its start time and must end before its period's `To`.
- A window is dropped if any hour it touches is missing, or fails CRC/zstd for
  `pmus_ws_5m`/`pmus_ws_15m` or for a stream the strategy reads. Known flagged hours:
  2026-12-01 08 (all Python-recorder streams), 2026-12-08 02 and 04 (spot feeds).
- A window is dropped if its settlement cannot be computed from `ref_brti_raw` by the
  60-second average rule (both averages need all 60 seconds; this rule matched 160 of
  160 DEV windows against the venue's settlementPx).
- No TEST2 data is decoded, plotted, counted or summarized before the round-2 prereg
  is committed and pushed. The decoder refuses TEST2 hours unless it is given a prereg path.
