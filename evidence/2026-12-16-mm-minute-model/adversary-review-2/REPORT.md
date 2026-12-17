# Adversary review 2: ARCHIVE-B result of the minute-level model (R1 focus)

Date 2026-12-17. Reviewer: Adversary seat. Earlier review of the frozen design:
`evidence/2026-12-16-mm-minute-model/adversary-review-amendment-1.md`.

Read: amendment 1, ARCHIVE-B output, fetchmin.py, panel.py, law.py, lib.py, rules.py, test.py,
sizing.py, the live-test prereg `evidence/prereg/2026-12-17-mm-minute-model-live.md`.
Data read: `k-{COIN}-A2026-0{5..8}.npz`, Binance `s-*` files dated 2026-04-26..2026-09-02,
`law-L2026-0{5..8}.json`, `hm-*.json` (filtered to May-Sep close times before use). Nothing
FORWARD, SPARE, VALIDATION or A2026-01..04 was opened. No Kalshi network calls. Every statistic
below is on ARCHIVE-B, which is already opened: these are post hoc descriptions and decide nothing.

Scripts (all rerunnable, own code, nothing imported from the study; only the law coefficients are read from its JSON files):
`common.py` (independent panel + law), `repro.py`, `align.py`, `strike.py`, `placebo.py`
(output `placebo.txt`), `stats2.py`, `execu.py`, `taillag.py`, `gap.py`, `worst.py`, `engine.py`.
Labels: [M] measured, [I] inferred, [A] assumed.

## Verdict up front

I tried to find a mechanical artefact and could not. Every check of alignment, timing, the strike
and settlement, and of placebos and dependence comes back clean, and the leak signature looks
nothing like the rule's. The edge in the DISPLAYED quotes looks real: it grows with the size of the
gap, it persists for minutes, and two thirds of it survives feeding the law spot that is 60 s old.
What is not established, and cannot be from candles, is that it can be FILLED at size. R1: KEEP as
a candidate, with amendments (below). Nothing gets sized from candle results.

---

## 1. Look-ahead and alignment in the archive tier

**1a. Kalshi mid change vs Binance returns, per month** (`align.py`, rows with prior mid 0.2-0.8,
slot-clustered; coefficients in c of mid per 1-minute sd of spot) [M]

| month | previous minute | same minute | next minute |
|---|---|---|---|
| 2026-05 | +0.77 (t 14.9) | +11.72 (t 73.6) | +0.12 (t 1.5) |
| 2026-06 | -0.15 (t -3.2) | +9.22 (t 73.9) | +0.02 (t 0.6) |
| 2026-07 | -0.21 (t -3.4) | +14.33 (t 73.6) | +0.42 (t 7.1) |
| 2026-08 | +0.21 (t 1.0) | +9.57 (t 16.9) | +0.26 (t 1.5) |

The quote takes in the same minute almost entirely. The lag into the next minute is small: 7% of
the same-minute response in May and about 0 otherwise. July has a small next-minute loading
(0.42 vs 14.3), which means the quote knows slightly MORE than Binance at T, and that works
against the rule. Verdict: **holds (no flattering misalignment)**.

**1b. Which spot second does the closing quote reflect** (archive months, 1-s returns T-6..T+6) [M]:
the per-second loading is flat from T-60 to T (about 8-15 per second) and falls to 1.6-4.0 for
[T, T+1], 0.7-2.4 for [T+1, T+2] and about 0 after T+3, in every month. So the close is stamped
about 0.3-0.5 s after T on Binance's clock, the same as on DISCOVERY. The law uses spot as of
T-1, so the price has about 1.5 s more information than the law. Verdict: **holds (adverse to R1)**.

**1c. Law inputs at T and fit windows** [M]: my own code computes every law input from prices
known at T-1 (kline closes with open time <= T-2; rv, volume and BTC rv end at the same index) and
reproduces the study's panel row count and R1 exactly (item 2), so the study's inputs are also
<= T-1. `law-L2026-0M.json` `fitted_on` = [M-1 minus 38 days, first day of M] for all four months
(e.g. L2026-06: 2026-04-24..2026-06-01). `law.synth` windows close at or before `b` (op < b - 900).
`panel.spot` loads one day past b, but no fitted row reads it. No Kalshi input goes into the law.
Verdict: **holds**.

**1d. Strike known at open?** (`strike.py`) [M]: the strike of each window equals the previous
window's `expiration_value` exactly in 100.0% of chained pairs for ETH, SOL, XRP, BNB and HYPE.
For DOGE it matches within 0.5 bp in 100% of pairs (9.9% exact; DOGE's expv is rounded). So the
strike is the previous settlement, published at the open. Basis log(strike) minus Binance's 60-s
pre-open average: mean -3.8 to -7.1 bp, sd 4.3-6.4 bp. Correlation of the causally demeaned basis
with the window's later Binance return: -0.018 to +0.010 (SE 0.009) across coins, with no sign
pattern. A strike that carried later information would show a large positive value. The law's
distance d does not even use the strike: basis cancels, so d = spot(T-1) minus the Binance pre-open
average. Verdict: **holds**.

**1e. Result and expv** [M]: `result == (expv >= strike)` holds for every window except 1 XRP
(expv missing) and 16 DOGE. The DOGE gaps are 0.01-0.07 bp, which is expv rounding. Ties
expv == strike: 2.0% of XRP windows and 0.0-0.7% elsewhere (they resolve yes). End basis minus
open basis has sd 0.9-2.5 bp, so expv tracks Binance's last-60-s average plus a stable basis.
Verdict: **holds**.

## 2. Independent recomputation [M]

`repro.py` with `common.py` (own loader, own spot grid, own law evaluation; only the JSON
coefficients are shared): 968,406 rows (study: 968,406). **R1 56,756 trades, 9,677 slots,
+1.495 c, slot t +9.03.** By month +1.06 / +1.40 / +2.17 / +1.55. Sub-penny share 58.1%.
This matches the printed result to every digit. Verdict: **reproduced, no difference**.

## 3. Placebos and a deliberate leak (`placebo.py` -> `placebo.txt`) [M]

R1 mean c (slot t), entry at the closing quote at T / one minute later / two minutes later:

| variant | delay 0 | delay 1 | delay 2 |
|---|---|---|---|
| R1 as frozen | +1.49 (9.0) | +0.92 (5.8) | +0.56 (3.7) |
| mirror: take the band side when the law DISAGREES | -1.14 (-6.5) | -0.95 | -0.90 |
| no law | -0.16 (-1.1) | -0.26 | -0.35 |
| law of another window, same coin-day (5 shuffles) | -0.27..-0.72 (t -1.0..-2.5) | | |
| law from the window 15 min earlier | -0.88 (-2.5) | -0.91 | -0.85 |
| law from the window 1 h earlier | -0.80 (-2.4) | | |
| law from the window 1 day earlier | -0.35 (-1.1) | | |
| law from another coin's path (rotated) | -0.12 (-0.5) | | |
| law from BTC's path | +0.08 (0.4) | | |
| law distance from spot 3 s staler (true reference) | +1.42 (8.5) | +0.87 | +0.51 |
| 10 s staler | +1.33 (7.9) | +0.81 | +0.48 |
| 60 s staler | +0.95 (5.1) | +0.51 | +0.16 |
| LEAK: spot 5 s in the future | +1.92 (12.6) | +0.91 | +0.58 |
| LEAK: spot 30 s in the future | +2.77 (22.5) | +0.81 | +0.50 |
| LEAK: spot 60 s in the future | +3.47 (34.0) | +0.93 | +0.55 |

The placebos come out at zero or below. Their negative values match the no-law baseline: a random
subset of favourites loses 0.2-0.9 c. A leak raises the delay-0 number steeply, and it falls to the
common ~0.9 c as soon as entry is delayed. The rule sits between "3 s stale" and "5 s leak" at
delay 0. The key number is that the law fed spot 60 s old still earns +0.95 c (t 5.1): about 2/3
of the edge needs no recent spot at all. Only about 0.07 c depends on the last 3 s and 0.16 c on
the last 10 s. Gap-size dose response (`gap.py`): law-minus-q gap 0-0.5 c -> +0.73 c;
1-2 c -> +1.29; 3-5 c -> +2.36; >5 c -> +4.16 (t 9.1). The big-gap rows keep 2/3 of their result
when entry is a full minute later (+4.16 -> +2.86), so this is not a one-instant flicker.
`taillag.py`: after an R1 signal the Kalshi mid moves toward the law by +0.71 c in 1 min, +1.26 c
in 2 min and +1.67 c in 3 min, while the law itself moves -0.6 c. A martingale price cannot do
that. Verdict: **holds. The displayed-quote edge is information, not a mechanical artefact.**

## 4. Statistics (`stats2.py`) [M]

Clustered t: slot 9.03, hour 9.00, 6 h 9.04, UTC day 8.59 (123), week 6.62 (19 clusters), coin x
day 11.0. Autocorrelation of slot-level sums at lags 1, 2, 3, 4 and 8 slots: |r| <= 0.005; at
1 day 0.018 (SE 0.009). Hour-sum autocorrelation is 0.011 / 0.019 / 0.007. Day block bootstrap
(20,000 resamples): 95% [+1.15, +1.83], share <= 0.5 c is 0. Concentration: the best 5 days carry
13.5% of the total and the best 10 carry 24.6%; 85% of days are positive. Leaving out the best 5
days: +1.37 c (t 7.9); the best 10: +1.27 c (t 6.9). Common shock: losses (> 50 c) in two coins
of the same slot happen 412 times against 67 if independent (6x), and the mean pairwise
correlation of coin-slot sums is 0.14. That is within-slot dependence, which slot clustering
absorbs. Across slots there is none. Verdict: **holds**. Slot clustering is adequate; the
coincident cross-coin losses matter for sizing (item 6), not for the t.

## 5. Executable vs displayed (`execu.py`, `worst.py`) [M unless marked]

- The candle's lows carry the closing quote into the next minute (99.86% of all rows have
  next-minute ask_lo <= this close). So "next-minute best quote <= q" (99.9% of R1 trades) only
  says the quote existed at the instant of the minute mark. **Uninformative.**
- Trade prints "at or better than q on our side" next minute: 97.1%. But any print at the bid on
  the other side satisfies that, so it is **uninformative** about our side's fill.
- Quote persistence: only 5.7% of R1 entries had the same quote at the previous close. Those earn
  +2.14 c (t 6.5), and the rest +1.46 c. Quotes that just moved into us (q_prev > q, 14.3%) earn
  +1.21 c. So persistent quotes are no worse, and if anything better.
- The next close is <= q in only 28.7% of trades: the price moves away from us, as the edge predicts.
- Price sensitivity: entry at q + 0.5 c gives +1.03 (t 6.2); q + 1 c gives +0.56 (t 3.4).
  Break-even slippage is about 1.5 c. Whole-cent q: +1.43 c (t 6.9); sub-penny q: +1.54 c, so the
  sub-penny problem I raised on DISCOVERY does not drive the archive result.
- Next-minute mean trade price (px_mean, both sides pooled; whether it is volume-weighted is [A]):
  +1.89 c, and max(q, px_mean_next) gives +0.70 c (t 4.3). The mean pools taker buys at the ask and
  sells at the bid, so it understates our cost by up to half a spread (spread <= 1 c in 61% of
  trades). It shows that size traded near those prices. It does not show that size was available to us.
- "Worst quote of the next minute" (-0.79 c): the median worst is q + 2.0 c, and 2% are
  empty-book prints (>= 99.9 c). That line mostly measures the price drifting toward the law (the
  edge itself) plus empty-book moments. It is not a fill bound for an order that arrives in 250 ms.
  The study's line is **an overclaim in the pessimistic direction**.
- Volume buckets in the decision minute: 1-100 contracts +1.67, 100-1k +1.33, 1k-10k +1.67, >10k
  -0.65 (n 274).
- **Cannot be known without the book:** the size resting at q at T, how many other takers hit it
  in the first second, the queue at q and q + 0.1 c, and whether a 100-lot IOC walks 0.5 c or 3 c.
  Verdict: **cannot be tested here.** This is the open question, and the result depends on it.

## 6. Economics: who is on the other side

The seller at 94 c, when the law says 97, is a resting maker or a longshot buyer at 6 c. The
mirror result (-1.14 c when the law disagrees) shows the market misprices tails in both directions
relative to the law, and the error closes at about 30-40% of the gap per minute (`taillag.py`:
gap coefficient 0.32 in the tails, 0.41 in the centre). Strongest stories for "displayed but not
capturable", each with the observation that would separate it:

1. **Thin top of book.** Tail levels hold a few contracts, often sub-penny, and 100 lots walk 1-3 c.
   At q + 1 c the result is +0.56 c; at about q + 1.5 c it is about 0. Separates on: depth at q,
   q + 1 c and q + 2 c at T (book snapshot).
2. **Faster takers already eat the size; the closing quote is the residue.** Separates on: the trade
   tape, i.e. taker prints on our side at <= q in [T, T+5 s] and their count (backfillable by REST
   once the download finishes).
3. **Sub-second adverse selection** (the quote is lifted when the move continues). Bounded: only
   about 0.07-0.16 c of the edge depends on the last 3-10 s of spot, and the 60-s-stale law keeps
   +0.95 c. This story can take at most a small slice. [M]
4. **Fee or tick changes.** `price_level_structure` = tapered_deci_cent for all six series in all of
   May-Aug [M from hm-*.json, which is current metadata, so the history is A]. The study charges
   today's fee to every period. A different historical fee changes the market's equilibrium, not
   our cost. Separates on: the fee schedule history [cannot be tested here].
5. **Maker incentive program.** Rebates or incentives could pay makers to rest stale tail size. That
   makes the quote real but small and refreshed slowly. This fits the slow closing of the gap.
   Separates on: depth and its refresh time.
6. **Decay since August.** Competition in Kalshi coin windows may have grown. DISCOVERY (Oct-Nov,
   selected) was +1.40 c, which argues against fast decay. FORWARD will measure it on candles.

Who is faster or larger: anyone with a Binance feed and an IOC loop. A gap that stays open for 1-3
minutes with 100s to 1,000s of contracts trading each minute means they are not taking it, or
cannot at size. The likeliest reading [I] is that the mispriced size is small.

## 7. The engine (`engine.py`) [M]

RiskEngine (Alpaca equities) cannot hold this as written. A binary held to settlement has a stop
distance equal to the premium. At q = 0.94 the maximum win is 0.064 R, so a 2R target is
impossible, and no stop is executable (the loss is a gap to zero). The risk budget of 1.5-3% of
$10k with the stop at the full premium allows 159-319 contracts per trade. Trades per slot: median
4, p95 17, max 45, across correlated coins (joint losses 6x independent). At 100 lots per signal
the worst slot is -$1,907 (19% of $10k), the worst day -$2,801 (28%, just inside the 30% halt) and
the p95 capital per slot is $1,580. The candle backtest at 100 lots per signal is **fiction for a
$10k account**. A binary-contract profile is needed (risk = premium, per-slot cap across coins,
first signal per window), and that is a founder decision.

## Power

Per-slot sd on ARCHIVE-B is about 16.3 c. FORWARD (2026-11-03..11-25 22:00, about 78.7
slots/day) gives about 1,800 slots and SE 0.38 c: E[t] is 3.9 if the edge is fully alive
(1.49 c) and 1.6 if it has decayed 60% (0.60 c). The FORWARD bar p <= 0.025 has power ~0.97 and
~0.35. The live prereg states 3.0 / 4.3 at the full edge and a fail at half the edge. Neither can
confirm a 0.5 c edge.

## Lockbox hygiene

ARCHIVE-B is spent. Everything above is post hoc on it. Any filter suggested by it (gap >= 3 c,
spread <= 1 c, persistent quotes, volume bands) is a hypothesis and must not decide FORWARD unless
it is written down before FORWARD is read. The law fit for May read spot from 2026-03-24 onward,
inside ARCHIVE-A's span; my scripts loaded spot from 2026-04-26 for lookbacks. No Kalshi price or
outcome from ARCHIVE-A was read, but ARCHIVE-A's spot paths are no longer unseen. The BTC and ETH
1-s spot used for 2026 lies in the sealed crypto lockboxes listed in CLAUDE.md (T2 time-of-day
2024+, S100 BTC 2024+). Only volatility features were computed from it, no time-of-day return
statistic, but the registry should log the exposure.

## Overclaims (quoted)

- "worst quote of the next minute −0.79 c" read as a fill bound: it is the price drift the edge
  predicts plus 2% empty-book moments.
- sizing.py: "paper dollars a day at a size tied to that volume". This assumes fills at the
  candle's closing quote at 1-5% of minute volume, which is unmeasured.
- From the prereg, "The path was checked on 663 ETH markets ... identical": that proves the
  endpoint is the same, not that the quote can be hit for size.

One source viewed twice: the law's form and its tail calibration were chosen on PRE (Sep-Oct) and
DISCOVERY. The same Binance spot generates both the law and, through basis, the settlement. That is
legitimate (it is the point), but placebos must break the spot-to-window link, and they do.

Bet against first: 100 contracts filled at q within 250 ms. Least want to be wrong about: whether
the closing tail quote has more than a handful of contracts behind it.

## Verdicts

- R1: **KEEP with amendments**. (1) Run FORWARD as frozen, but report it as a displayed-quote result
  only. (2) Before the live look, add to the live prereg as description: depth at q, q + 1 c and
  q + 2 c at T and at T + 250 ms; fill rate and VWAP for 10, 100 and 500; the 60-s-stale-law variant
  (the slow part); and a per-slot contract cap. (3) Backfill the Kalshi trade tape for ARCHIVE-B
  after the current download finishes and measure our-side taker prints at <= q in [T, T+5 s] as a
  capacity description. (4) Size nothing from candle results.
- R2: KEEP as secondary, unchanged. It was not attacked in depth: its coefficients were fitted on
  DISCOVERY, and its archive edge sits mostly in HYPE and BNB (ETH and SOL t 1.5).
- The live prereg: KEEP. Add the descriptions above, and use first signal per (coin, window) or a
  per-slot cap, so the $10k account could hold the book.

## Bottom line

- **Most likely way this is wrong:** the edge is real in the displayed quotes but lives in thin top
  levels in the tails. A 100-lot order walks about 1-1.5 c, and that is the whole edge (q + 1 c
  gives +0.56 c; break-even is about q + 1.5 c).
- **P(R1 earns more than +0.5 c per contract net at 100-contract size live): 0.25** [I]. That is
  0.85 that the quote mispricing is real x 0.7 that it survives to today x 0.4 that 100 lots fill
  with less than about 1 c of slippage.
- **Cheapest test that settles it:** a free REST backfill of the Kalshi trade tape for ARCHIVE-B
  (run after the current download, within rate limits). For each R1 signal, measure the contracts
  other takers bought on our side at <= q in the 5 s after T, and the size-weighted result. It
  needs no new lockbox, because it describes capacity. The decisive test is the pre-registered
  28-day live book recorder.
