# Spec: synthetic book-cross fills in the answerkey public tape (lead ruling, 2026-11-28)

Bundle with the clock fix (`bb37d37`: timestamps from each token's latest native depth) on top of PR #9 (`83b01a6`).
References are to `src/doppel/lab/answerkey.py` at `83b01a6`.

## Problem
`MarketOverlay.fill` (l.415–436) writes a book-cross fill as a `last_trade_price` with `size` 0 and lists its tx in
`self.markers`. This rests on the idea that the crossing liquidity left visible in the real book is the execution's
one publication.

A venue never publishes that. It never shows our resting quote and a crossing order both intact. It prints the trade
with its real size and shows the crossing order's remainder.

The strict reader rejects the size-0 prints. With no located print, the fill has no verified time, and
`rulefit.py:2155` refuses the placement.

## Rule: publish exactly what the venue would have published had our order been resting
When a real book update makes the opposite side reach our quote (`message`, l.551–577, `sim.got`) and the sim books
fill quantity `q` at our price `o.price`:

1. **Print.** Emit one `last_trade_price` with:
   - `size` = `q`, never 0;
   - `price` = `o.price` (the maker's price);
   - `side` = the taker side, as today;
   - `transaction_hash` = the fill's tx;
   - `timestamp` = the venue ms of the crossing update (the clock fix's native depth time).

   One print per fill, so one tx per print.
2. **Consume the crossing depth.** The crossing levels are the opposite-side levels on `o.token`, or their mirror on
   the mate token (`keys()` mirror), that crossed our price in this update.
   - Allocate `q` across them in price priority (best for us first).
   - For each crossing level `k`, set `self.consumed[k] -= q_k`, exactly as the taker path does (l.516).

   The existing rule clears it: `consumed` is popped on that level's next real `LevelEvent` (l.558–560).
3. **One consistent post-trade book per receive batch.** In the batch carrying the crossing update, emit the print(s)
   first, then the book state after the match. That book state:
   - shows each crossing level at `real − consumed`;
   - shows our level at `real + rest` after the fill;
   - is never crossed on the token.

   In practice, run the fills for an update before rendering that update's overlay (`self.overlay(m)` is currently
   rendered first, l.562), so the real message's own levels carry the consumption. Do not publish the pre-match
   crossed state and correct it afterwards.
4. **Goldsky rows unchanged in content.** The fill's public fill row keeps the same tx, price, size `q`, maker wallet
   and block time as the print. Print and row must agree field for field.
5. **Remove the size-0 special case.** Drop `self.markers` and its exemption in the zero-size filter (l.700). Keep the
   filter itself for real prints that our fills fully absorbed (`trade`, l.590–594).
6. **Never print before landing.** If the crossing update's venue ms is earlier than the order's landing ms, the fill is
   invalid. Count it in `stats["book_cross_before_land"]` and fail the run when the count is nonzero. Do not emit it.

## Not changed
- The sim's fill decision (`sim._on_book`) and every truth field.
- Fees, the trade path's allocation, the frozen files, and `ordermatch`/`rulefit` acceptance rules.
- No reader is relaxed to accept zero-size prints.

## Acceptance (tests; each must fail at 9eac081 or at `bb37d37` where stated)
1. Unit: a crossing update fills `q`. The written batch holds one print of size `q` at `o.price` with the fill's
   tx. The crossing level is shown at `real − q`. No level pair on the token is crossed (`bid ≥ ask`). This fails at
   `bb37d37`.
2. Unit: the crossing level's next real update clears the consumption, and the shown size is the real size again.
3. Unit: `q` spread over two crossing levels consumes them in price priority.
4. Invariant over a full simulated hour:
   - every truth fill has exactly one public print and one fill row, with equal tx, price, size and ms;
   - zero sim prints have size ≤ 0;
   - zero crossed books are attributable to the overlay;
   - `book_cross_before_land` = 0.
5. **Truth unchanged.** For a fixed seed on the 10-minute slice, `truth/orders.jsonl` is byte-identical between
   `bb37d37` and this change. Only `public/` and `tools/` outputs move.
6. Report, do not target: on the same 10-minute slice, give strict-reader rejected sim prints (expected 0), fills
   with a verified fill time, and qualified placements. **No tuning against these counts.** The slice is diagnostic
   only. The rerun window stays unseen.
