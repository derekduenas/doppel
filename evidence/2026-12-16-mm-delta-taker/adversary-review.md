# Adversary review: delta-gated latency taker (2026-12-16)

Scope: `evidence/2026-12-16-mm-delta-taker/{RESULT.md, deltatake.py, delta-taker-cap100.txt}`,
`evidence/prereg/2026-12-16-mm-delta-taker-forward.md`, `mm/mmx/data.py`, `mm/mmx/extract.py`,
`evidence/2026-12-15-mm-speed/{jumptake.py, jump-taker-binance-3.txt, RESULT.md}`.
All paths below are relative to `/tmp/claude-0/s/731705863877/scratchpad/wt-fresh`.

Data touched: DESIGN2 only, windows fully inside 2026-11-29T00Z..2026-12-02T22Z, one hour in
every six. Book timestamps, prices and quantities only. No P&L, no marks, no settlements were
computed. No sealed hour was loaded. Scripts: `/tmp/claude-0/s/731705863877/scratchpad/adv/dt_book_mech.py`,
`dt_lag_cond.py`, `dt_snapsel.py`, `dt_m5.py` (same directory), each run with
`/home/user/doppel/.venv/bin/python -I <script>`.

Labels: **measured** = I ran it. **read** = it is in the code or printed output. **inferred** =
arithmetic on printed numbers. **suspicion** = not verified.

Headline: no profit-inflating look-ahead bug in the signal path. The problems are in what the
two fill bounds mean, the mark, and the pass rule. The upper bound is not evidence. The lower
bound is not a true lower bound. The quoted setting is the best of six on the measure the
prereg tests. The prereg can pass on bias alone.

---

## 1. The quoted configuration is the best of six on the prereg's own primary measure (read, inferred)

The 95 ms lower bound, 15m + 5m $/day, from `delta-taker-cap100.txt`:

| kappa, margin | 15m | 5m | sum |
|---|---|---|---|
| 1, 1c | -5 | +70 | +65 |
| **1, 2c (quoted, frozen)** | **+29** | **+96** | **+125** |
| 1, 3c | +28 | +66 | +94 |
| 0.5, 1c | +23 | +26 | +49 |
| 0.5, 2c | +7 | +22 | +29 |
| 0.5, 3c | +34 | +10 | +44 |

RESULT.md admits that six settings were run and one is quoted. It does not say that the one
quoted and frozen is the **maximum** of the six on the lower bound, which is the number the
prereg's only binding criterion tests. The upper bound did not drive the choice: kappa 1, margin
1c has the larger upper bound (+674 + 2,037 = +2,711). The winner's curse applies directly to
criterion 1. Bias: upward, size unknown. With six correlated draws, about 0.5 to 1 SD is
typical. **Verdict: KEEP the frozen setting, but report all six lower bounds as the honest
design spread, and shrink the design estimate before computing power (item 7).**

## 2. The lower bound is not a lower bound: prices and size come from the next snapshot, not the worse of the two (read; mechanism measured)

`deltatake.py` L119-125: for `mode == 'lower'` it walks book `j+1` (`jj = j + 1`) and caps only
the **total** quantity at the upper-bound total `gu`. The rescale `cost *= gu / got` keeps the
average price of `j+1`. As a result:
- (a) If `j+1` shows a better price than `j`, the lower bound fills at the better price. A
  "what is still there" bound should take, level by level, the worse price and the smaller size
  of `j` and `j+1`.
- (b) Size that is new in `j+1`, at levels that were not in `j`, counts as fill as long as the
  total stays under `gu`. Nothing shows that size was resting at arrival.
- (c) A level shown in both `j` and `j+1` may have been cancelled and re-posted in between. The
  snapshots are conflated at about 10 per second, so this cannot be seen.

Measured (`dt_snapsel.py`): over 10,520 trigger-window pairs (0.5 bp trigger, all windows, no
delta gate), the next snapshot's touch is **better for the taker than the arrival snapshot in
7.2%** of cases. The next snapshot lands a median 52 ms after arrival (p90 98 ms, p99 535 ms).
After the gate, the rate is suspected to be higher, because gated events are the ones where the
book is moving.

Bias: upward on the lower bound. The lower bound has only about 130 to 180 orders per window
type (95 ms, margin 2c), so a few better-price fills matter. **Verdict: KEEP with amendment:
take the per-level min(qty_j, qty_j+1) at max(ask_j, ask_j+1) (min for bids). Re-run on DESIGN2
before the forward look and freeze that version.**

## 3. The upper bound is not evidence. The prior study's tape contradicts it by about 5x (read, measured)

- The upper bound fills against the last snapshot whose venue time is at or before arrival.
  Measured: that snapshot is a **median 52 ms old at arrival**, p90 118 ms, p99 552 ms. Any
  maker cancel or other taker in that gap is invisible. RESULT.md itself says that only about
  11% of upper-bound orders have anything left in the next snapshot. So in about 89% of cases
  the quote was gone within about 50-100 ms, and the replay assumes we got there first every
  time.
- `evidence/2026-12-15-mm-speed/RESULT.md` L129/L212 says that firms which actually arrive at
  65-95 ms make **about $380 a day between them, on 5m windows only**. The new upper bound claims
  +$1,563/day on 5m windows (+$2,114/day in total) for us alone at 95 ms. These cannot both be
  true of takeable size. The difference is most likely quotes the makers cancelled, which are
  maker speed and not available to us (inferred).
- "Edge per contract is steady across arrival times (about 2-3c at the upper bound)" (RESULT.md
  L48) holds **by construction**. `walk` only fills levels whose predicted edge is at least the
  margin (L54), so the fill edge per contract cannot fall much with delay. Only the quantity can.
  That is not evidence that the edge persists.
- Clocks: the upper bound falls from +2,718 to +1,457 a day between 80 and 110 ms. A 15 ms skew
  between the Binance `te` and PM US `transactTime`, or 15 ms of order-path jitter, moves the
  headline by a third. The 95 ms figure is itself "our feed today, 10 ms order", an assumed
  order leg (mm-speed RESULT.md L94, L114: "From New York today we arrive at 95 to 110 ms").

**Verdict: DROP the upper bound from every claim and from the pass rule.**

## 4. Venue-time reconstruction `tv`: the 100 ms clip moves about 6% of snapshot choices (measured; direction suspected upward)

L81-82: `lag = clip(-tt_lag_ms, 0, 100)`, `tv = cummax(tw - lag)`. Measured (`dt_book_mech.py`,
501,668 snapshots in trading range):
- Receive-minus-transactTime lag percentiles 1/10/50/90/99: 20.8 / 27.4 / 48.6 / 110 / 740 ms.
- 12.6% of snapshots exceed 100 ms. None is NaN and none is negative.
- `cummax` changes nothing.
- No unsorted levels, and no crossed or locked tops.

Among snapshots whose top of book changed, 9.4% exceed 100 ms (`dt_lag_cond.py`). Within 300 ms
after a Binance trigger it is 10.1%, with **p99 943 ms**, so the long lags cluster exactly in
the post-move bursts that matter.

For those snapshots, `tv` is later than `transactTime` by up to about 850 ms. A repriced book
therefore looks as if it arrived later, and the stale book stays "in effect" longer. That
inflates both bounds. Measured (`dt_snapsel.py`): at 95 ms arrival, **5.99%** of trigger-window
pairs pick a different snapshot if the clip is removed.

Caveat: if a 700 ms `transactTime` on a message that arrived 100 ms after the previous one
means the stamp is stale (not the time the state took effect), the clip is defensible. The data
cannot tell which. **Verdict: KEEP with amendment: report both bounds with the clip at 100 ms
and with no clip (and with clip = 0, receive time). Treat the spread as clock uncertainty.**

## 5. The 5 s mid mark is not P&L for a position held to settlement (measured, read)

- Exit cost if you realise at 5 s: measured touch spread at the 5 s mark is median 1c (p90 2c,
  mean 1.17c). A taker exit costs half the spread (about 0.6c) plus a second fee of
  6.95·p(1-p), about 1.7c at 50c, so about 2.3c in total. The quoted upper-bound edge is 2.3c
  (15m) and 3.3c (5m) per contract at 95 ms. **Realising at 5 s uses up essentially all of it.**
- If you hold to settlement, the settlement column is the P&L. At the frozen setting and 95 ms:
  upper 15m t 0.8 and 5m t 1.4; **lower 15m -2.64c/ct (t -0.5) and 5m +0.17c/ct (t 0.1)**. The
  lower bound at settlement is about zero to negative.
- Settlement is below the 5 s mark on 5m windows at the frozen setting across most arrival times
  (e.g. 95 ms upper 3.32 vs 1.78; 80 ms 3.35 vs 1.93). The fixed 3 bp rule, 15m at 95 ms: 5 s
  +1.09c vs settlement -3.47c. This is consistent with a 5 s mid caught in a transient
  (perp-move overshoot, then partial reversion). It is noisy, so this is a suspicion and not a
  finding.
- The 5 s mid is a fair lower-variance proxy only if the PM US mid at 5 s is an unbiased
  forecast of settlement **conditional on having just been traded through by this signal**.
  Nothing tests that.
- No look-ahead drop from an undefined mark: L115 drops orders whose 5 s mid is NaN. Measured:
  6 of 8,508 events (0.07%), so negligible.

**Verdict: KEEP 5 s as a diagnostic only. The primary should be a 60 s (or longer) mid mark, or
settlement with a one-sided "not significantly negative" requirement.**

## 6. Prereg weaknesses that let a false positive through (read)

`evidence/prereg/2026-12-16-mm-delta-taker-forward.md`:
- **(a) Fresh days do not fix a biased instrument.** The look is the same replay, with the same
  bounds and the same 5 s mark. If the lower bound carries the upward biases in items 2, 4 and 5,
  a zero-edge world can still produce lower bound > 0. A pass would then "unlock" a live request
  on a measurement artefact.
- **(b) Criterion 2 (upper t ≥ 3, 4/5 days) has no power to reject.** The stale-snapshot bound
  passed at t 6.6 to 10 on every setting. It is near-certain to pass and adds no protection.
- **(c) Criterion 1 is one-sided t ≥ 1.65 on 15-minute blocks.** That is a 5% test that ignores
  day clustering. Design lower bounds were positive on only 3 of 5 days per window type.
  Require positive on at least 4 of 5 days for the lower bound too.
- **(d) The frozen script does not compute the primary measure.** `deltatake.py` prints 15m and
  5m separately (L141-153). The prereg's primary is "15m and 5m together, per 15-minute block",
  and the combined per-day count is not printed either. New code has to be written at look
  time, which is an analyst degree of freedom. The combined-statistic code should be committed
  before the look.
- **(e) "Inconclusive" has no consequence.** It invites "add a few more days" (optional
  stopping). Inconclusive should equal fail for unlocking anything.
- **(f) No latency robustness.** The design lower bound is 145 / 125 / 117 / 80 $/day at
  80 / 95 / 110 / 135 ms, and its sign flips at the 15m level by 65 ms. Our own stated range is
  95-110 ms. Require a pass at 110 ms as well.
- **(g) Day-drop rule.** "Missing more than 2 hours of any stream" is judged by hand. The script
  silently skips hours with fewer than 1,000 Binance trades or no PM books, so `H` shrinks
  instead of counting zeros. State the drop list mechanically before the look.
- **(h) Settlement is only secondary.** A pass with settlement P&L significantly negative should
  not be possible.

**Verdict: KEEP the forward look only with these amendments, committed before 2026-12-21:**
fixed lower bound (item 2); primary = lower bound at **both 95 and 110 ms**; mark at 60 s or
settlement; criterion 2 dropped; lower bound positive on at least 4 of 5 days; combined
statistic code committed; inconclusive = fail.

## 7. Power (inferred from printed $/day and t; no new outcome statistic)

At the frozen setting and 95 ms, the design lower bound standard error per window type is about
$41/day (15m: 29/0.7) and about $46/day (5m: 96/2.1). The combined design t is about **2.0 if
the two types are independent, 1.66 if ρ = 0.5**. The design value already sits at the pass
bar.

The forward window is 5 days against a 2.54-day design, so SE scales by about 1/1.40:
- **Effect fully alive:** expected t 2.3-2.8, P(t ≥ 1.65) about 75-90%.
- **Decayed 60%, or shrunk for max-of-6 selection:** expected t 0.9-1.1, P(pass) about 25-30%.

Add the upward bias in items 2 and 4: a world with zero true edge and a lower-bound bias of
about +$40/day (a third of the design number) has expected t of about 0.9 and passes about 20%
of the time. That is a false-positive rate four times the nominal 5%. (This is a scenario, not
a measurement.)

## 8. Bugs checked and cleared in the signal path (read)

- **Volatility (L71, L88-92):** `kk = floor((te - grid0)/1s)`. `c[kk]` sums returns ending at
  grid points ≤ te. Causal.
- **Trigger (L73-75):** `ref` at te-50 ms and `refq` at te-550 ms, both `side='right'`. Causal.
  Trades sharing one `te` are simultaneous on the venue clock, so firing on a later print with
  the same `te` is not look-ahead.
- **`m0` (L97):** venue-time mid at te-200 ms. A small realism gap: venue lag p99 is 740-940 ms,
  so in roughly the top 1% the mid was not yet received live. This is not a profit bias of note.
- **Sign and fee (L54, L111-112, L128):** correct for both sides. The fee is charged at the
  average price, and since p(1-p) is concave that slightly overstates the fee (conservative).
  The fee has no cent rounding. Whether PM US rounds per order is a suspicion.
- **Book data:** levels are sorted, nothing is crossed, and no snapshot is in a closed state
  during the trading range (measured).
- **Refractory (L106-110):** per window, per setting. It resets at hour boundaries (L63-130 loop
  over hours, with `prev` re-initialised) but the hour edges are trimmed by 1-2 s, so this is
  negligible.
- **Overlapping 5m and 15m windows:** not double counting. They are different books and both
  fills are claimed. But one Binance move feeds both, so RESULT's two t values (6.6, 10.2) are
  **one source viewed twice**, not two confirmations. Windows are re-listed in adjacent hours
  (`slugs(h-900, h+4500)`), but each Binance trade belongs to exactly one hour, so no order is
  duplicated.
- **Block t (L132-136):** zero-padding for blocks without trades is correct. Clustering at the
  15-minute block level overstates independence relative to day-level regimes (see 6c).
- **`settle_from_index` returns None** for any missing index second, and the window is then
  dropped (L80). That is selection on a future condition, but a data-availability one. Minor.

## 9. Engine, venue, capital (read, inferred)

- **No path exists.** `RiskEngine`/`ApprovedOrder` route to the Alpaca paper broker only
  (CLAUDE.md mandate 3). There is no PM US broker, and PM US has no paper venue.
- **Stop and 2R target cannot be honoured.** Every order must carry a stop and a 2R target. A
  binary held to settlement has neither, and a stop on a PM binary means taking again (about
  2.3c, item 5). The backtest's order shape cannot be expressed through the engine. As written,
  "engine-held" is fiction.
- **Size is not the binding constraint at cap 100.** Contracts per window are about 250 (15m)
  and about 160 (5m) at the upper bound (inferred: contracts / 61 h). At about 50c that is
  under $130 per window against the 25% cap of $2,500.
- **Overclaim:** "+2,114" $/day, and "At cap 500 the upper bound is about $7,900 a day". On a
  $10k account that is 21-79% a day from a bound that item 3 shows is not fillable.
- **Binance terms (read, mm-speed RESULT L70):** Binance bars US persons. Using public market
  data as a trigger is a ToS question to settle in writing before any live request.

## 10. Who is faster, and what is left

Our own data answers this. About 89% of the stale size is gone by the next snapshot, and the
lower bound turns negative by 65 ms on 15m windows (measured in the printed output). Makers
reprice off Coinbase at 50-60 ms and the burst is taken at 20-65 ms (mm-speed RESULT L212).
After they eat: at 95-110 ms, the lower bound is about +$30/day (15m) and about +$90/day (5m)
on a design-selected, upward-biased bound, and about zero at settlement. **If item 2's fix
removes $40-90/day, nothing is left.**

## 11. Single cheapest check that would most change belief

**Prints-vs-cancels decomposition on DESIGN2.** Take each upper-bound order whose stale size was
gone in `j+1`. Check whether PM US trade prints in (arrival, tv[j+1]] at passing prices account
for the missing size.
- Mostly **cancels**: the upper bound is maker speed we cannot buy, and truth sits at (or below)
  the fixed lower bound.
- Mostly **prints**: someone took it and the question becomes queue position.

The untracked `evidence/2026-12-16-mm-delta-taker/redteam.py` already builds this "prints"
bound. Run it together with the item 2 lower-bound fix and a 60 s mark, at 110 ms. If that
lower bound is ≤ 0 on DESIGN2, the forward look is moot and should not be spent.

## Items 7 and 8 of the seat brief

- **The overclaim:** "Upper bound $/day ... 95 ms | +2,114" and "Edge per contract is steady
  across arrival times ... What falls with delay is the quantity still there." The first is not
  fillable. The second holds by construction.
- **One source viewed twice:** 15m and 5m on the same Binance moves (t 6.6 and t 10.2). Also the
  "fixed 3 bp rule on the same data" comparison, where both rules were designed on DESIGN2.
- **What I would bet against first:** the lower bound staying positive after the item 2 fix at
  110 ms with a 60 s mark.
- **What I would least want to be wrong about:** that the vanished 89% is cancels rather than
  takes. If it is takes and our real arrival is about 80 ms, there is a real but small queue game.

## Verdicts

| Item | Verdict |
|---|---|
| Upper bound as evidence or pass criterion | **DROP** |
| Lower bound as built | **KEEP with amendment** (per-level worse-of j/j+1; clip sensitivity) |
| 5 s mid as primary | **KEEP as diagnostic only**; primary = 60 s mark or settlement guard |
| Frozen setting (kappa 1, margin 2c) | **KEEP**, disclose that it is max-of-6 on the lower bound |
| Forward prereg | **KEEP with amendments** in item 6, committed before the look; otherwise DROP |
| Live-test request on a pass | **DROP** until an engine/broker path for binaries and a Binance-ToS answer exist |
