# Adversary review: minute-model Amendment 1 (DRAFT), before the ARCHIVE-B look

Date 2026-12-16. Read: split prereg, Amendment 1 draft, fetchmin.py, panel.py, law.py, lib.py, rules.py,
blendfit.py; sibling preregs/results in the same worktree (for overlap of sealed windows).
No network access to Kalshi or Binance. No sealed data read. All numbers below are DISCOVERY only
(free set), computed with the frozen code paths (`lib.load`, `law_apply`, `rules.signals`, `taker`).
Scripts: /tmp/claude-0/s/731705863877/scratchpad/adv/a1.py .. a9.py.
Labels: [M] measured on DISCOVERY or read in code/docs, [I] inferred, [A] assumed.

Reproduction [M]: R1 on DISCOVERY = 7,024 trades, 1,668 slots, +1.353 c, t +3.25, bootstrap share <= 0
0.00175. No-law variant +0.303 c, t +0.93.

## Verdict up front

The look must NOT be spent on the draft as written. Objection 1 alone makes the frozen code
unable to produce ARCHIVE-B data (it would come back "not evaluable", or be patched after the
freeze). Objections 2-5 change what a pass or a fail would mean. KEEP R1 with the amendments
below; R2 and R3 KEEP as secondary (no change beyond 1, 3, 6).

---

## Ranked objections

### 1. The frozen fetch code cannot read the archive (blocker) [M from docs, I for behaviour]

What: `fetchmin.kalshi()` gets archive candles from the live batch endpoint
`/markets/candlesticks?market_tickers=...` (line 72) and parses `close_dollars`, `high_dollars`,
`low_dollars`, `mean_dollars`, `volume_fp`, `open_interest_fp` (lines 79-81). Kalshi's docs say
candlesticks of markets settled before the historical cutoff are served only by
`GET /historical/markets/{ticker}/candlesticks` (one ticker per call), and the historical candle
type `MarketCandlestickHistorical` has `yes_bid/yes_ask` of type `BidAskDistributionHistorical`
with fields `open/low/high/close` (dollar strings, no `_dollars` suffix) and `volume`,
`open_interest` (no `_fp`).
Why it matters: as frozen, every archive quote is either absent or NaN; `lib.load` drops all rows;
R1 has 0 slots -> "not evaluable". The likely reaction (patch fetchmin after the freeze) changes
frozen code, which the amendment says freezes the rule ("freezing a rule freezes its code").
Direction: neither flatters nor hurts; it voids the test or breaks the freeze.
Change: before committing the amendment, add a historical-tier path (per-ticker endpoint,
dual-shape parse: prefer `close_dollars`, fall back to `close`; `volume_fp` -> `volume`) and prove it
on an already-seen market: fetch one DISCOVERY ticker through both endpoints (if it is past the
cutoff) and assert identical arrays. Do not use 2025-12 or 2026-09-01..10-09 markets, which the
amendment excludes. Add a blind coverage step that prints only counts (windows, candles with
finite bid/ask per coin-month) and state in the amendment that printing coverage counts does not
spend the look. Also record the `/historical/cutoff` value used.

### 2. Power: the stated expectation is optimistic, and coin coverage of ARCHIVE-B is unknown [M/I]

DISCOVERY per-slot noise: SE 0.416 c at 1,668 slots -> sd per slot ~17.0 c. The amendment says
"At 0.5 c and about 7,000 slots with a trade the expected t is near 3." [quote] With 7,000 slots
E[t] = 0.5 / (17.0/sqrt(7000)) = 2.46, not ~3.
Projection to ARCHIVE-B (123 days vs 24), same trade density [I]:

| coins live in May-Aug 2026 | slots | SE | E[t] at 1.35 c (alive) | E[t] at 0.54 c (60% decay) | P(t>=3.3) at 0.54 | P(t<2) at 0.54 |
|---|---|---|---|---|---|---|
| all six | ~8,550 | 0.184 | 7.4 | 2.9 | 0.36 | 0.17 |
| ETH + SOL | ~5,200 | 0.275 | 4.9 | 2.0 | 0.09 | 0.51 |
| ETH only | ~3,560 | 0.353 | 3.8 | 1.5 | 0.04 | 0.68 |

The amendment itself says the other four series "were still being listed" when the history list
was read, so coverage is not known. With ETH+SOL only, a 60%-decayed edge fails step 1 half the
time: a fail would not be informative.
FORWARD power: VALIDATION+SPARE ~29 days six coins, SE ~0.38 c: E[t] 3.6 alive (P(t>=2) 0.94),
1.4 at 60% decay (P 0.28). Joint probability of a "finding" at 60% decay ~0.15-0.20 [I].
Change: (a) state the coin-month coverage (from market-record counts only, which were already
read) in the amendment before the look, with the E[t] table recomputed for it; (b) raise the
"not evaluable" floor from 3,000 slots to the slot count that gives E[t] >= 2.5 at 0.54 c
(~6,500 slots) or say explicitly that a fail below it is "underpowered, uninformative";
(c) correct the "near 3" sentence.

### 3. The edge lives mostly in sub-penny tail ticks of unknown depth; ARCHIVE-B may have a different tick regime [M]

- 80.1% of R1 entry prices are sub-penny (e.g. 0.937). In the panel, 78.5% of asks in 0.90-0.98
  are sub-penny, 0.0% of asks in 0.30-0.70: sub-penny ticks exist only in the tails, exactly where
  R1 trades.
- Sub-penny entries +1.46 c (t +3.39, n 5,624); whole-cent entries +0.92 c (t +1.31, n 1,400).
- Entry price rounded up to the next whole cent (proxy for "only penny depth is real"):
  +0.98 c, t +2.36.
- Spreads on trades: median 0.2 c, 95th pct 1.0 c. The closing ask is a sub-penny top of book whose
  size is unknown; the amendment's 100-lot fee assumption needs 100 lots at that level.
- This is the K1 failure mode recorded in QUANT CLAUDE.md ("sub-penny prints, fee cent-rounding").
- 1-lot fee rounded up to a cent: +0.76 c, t +1.82. 10-lot rounding: +1.30 c, t +3.13.
Direction: the pricing assumption flatters R1 by ~0.4-0.6 c (a third to a half of the edge).
Tick regime: the Kalshi docs say valid quote intervals "depend on each market's price level
structure"; whether May-Aug 2026 already had 0.1 c tail ticks is not known [I]. If not, ARCHIVE-B
tests a different microstructure (whole-cent ticks, wider spreads), where DISCOVERY's analogue is
+0.92 c t 1.31.
Change: report the share of sub-penny entries in ARCHIVE-B and the "entry rounded up to the whole
cent" variant as a pre-declared descriptive line, and add as a co-condition for "finding" status
(not for the archive step) that the whole-cent-rounded variant has mean > 0 on FORWARD.

### 4. The scored unit is not what any risk engine would trade: repeated entries in the same window [M]

R1 enters 1.88 times per (coin, window) on average and up to 35 trades per slot across coins
(p95 12). Every entry in a window shares one outcome. The first-signal-only version is +1.05 c,
t +2.28. Under QUANT's RiskEngine (growth: 4 concurrent, 25% cap, risk per trade 1.5-3% where the
stop distance on a held-to-settlement binary is the whole price, i.e. at most ~160-320 contracts at
0.94 on $10k), re-entries and six correlated coins in one slot are capped, and there is no stop or
2R target that is executable on a 15-minute binary (losses are -93 c gap-to-zero). The backtest
statistic overweights windows where the favourite stays in band (calm windows).
Direction: flatters (t 3.25 vs 2.28 for the tradable unit).
Change: make first-signal-per-(coin, window) the co-primary statistic with the same pass marks, or
the primary. If the founder keeps all-entries as primary, write the expected t for the
first-signal unit next to it. Map sizing explicitly: risk = full price per contract; per-slot
cap across coins.

### 5. FORWARD is not clean: related crypto-window favourite rules were scored inside it [M]

From this worktree: DESIGN2 = 2026-11-28 03:00 to 12-03 00:00 is exactly SPARE, and was used as
design data (PM US BTC windows), including "Buy the favourite late in 5m windows: ... about zero on
DESIGN2" (evidence/2026-12-15-mm-taker-search/RESULT.md:44). DEV 2026-11-25 22:00..11-26 10:00,
SPENT ..11-26 20:00 (mm-fresh-split2) and K-DESIGN 2026-11-26 20:00..11-27 01:00 (Kalshi,
2026-12-15-mm-kalshi-split.md) lie inside VALIDATION (to 11-27 00:00). Crypto coins move together,
so favourite outcomes in those hours were partly seen on correlated venues. The amendment says
FORWARD is "VALIDATION and SPARE of the first file" with no disclosure.
Direction: ambiguous (the seen DESIGN2 favourite result was ~zero, which would tend to have
discouraged, not encouraged, R1), but it is still one source viewed twice.
Change: FORWARD = VALIDATION truncated at 2026-11-25 22:00; drop SPARE from FORWARD (or keep it
only as a reported, non-deciding line), and cite the sealed-period disclosure and these files.

### 6. Skew makes the step-1 test ~3x looser than stated [M]

Win +5.75 c 95.5% of the time, loss -93.0 c 4.5%. I resampled DISCOVERY slots after centring to
mean zero (null true, same cluster structure):

| slots | P(t>=2) (nominal 0.0228) | P(t>=3.3) (nominal 0.00048) |
|---|---|---|
| 1,668 | 0.036 | 0.0023 |
| 4,000 | 0.031 | 0.0017 |
| 8,000 | 0.027 | 0.0014 |

Joint "t>=3.3 AND bootstrap share < 0.001" at 4,000 slots: 0.00145 (40,000 null sims). The
bootstrap condition barely binds. Overall FPR of the full chain (archive x FORWARD t>=2 at ~0.03)
is still ~5e-5 [I], so the sequence controls false positives as a whole; the claim "one-sided
0.0005" for the archive step is wrong by ~3x.
Change: either state the actual size (~0.0015) or replace the archive criterion by a studentized
(bootstrap-t) slot bootstrap, one-sided 0.0005. Keep slot clustering (see 2c below).

### 7. Spot data gaps are silently forward-filled [M code, I effect]

`fetchmin.spot/perp` print FAILED and continue; `panel.spot` forward-fills up to a whole missing
day, giving rv -> floor, sigma -> tiny, z -> huge, law -> 0/1. On DISCOVERY only 26 R1 trades sit at
the rv60 floor and 2 have zero Binance volume in 60 s, but an archive download failure would
create a block of rows where the law always "agrees". Direction: dilutes R1 toward the no-law rule
(hurts), but it is an unreported data defect.
Change: data rule: a coin-day with a missing or short spot file (< 80,000 seconds) is missing;
rows with no spot update in the 60 s before T are dropped; report counts.

### 8. Selection inflation is larger than the amendment's own estimate admits [M/I]

Best of ~10 variants; week 1 +0.14 c; best 3 days carry 39% of the total; first-signal t 2.28;
whole-cent t 2.36; 1-lot fee t 1.82. The no-law rule is +0.30 c (t 0.93) and is negative in BNB and
HYPE, so "positive in each of the six coins" [quote] is a statement about the law filter, with
per-coin t from +1.2 to +2.4. My estimate of the true archive mean is 0.2-0.6 c [I], lower than
the amendment's 0.3-0.8 c.

---

## Specific verifications requested

(a) Look-ahead in panel/law/lib/rules: REFUTED as a flattering leak [M].
- Spot: `at(X,T)=lp[T-t0-2]` = close of the second [T-2,T-1) = price at T-1. `rv` uses q up to the
  same index; `avg` uses closes in [T0,T1); basis cancels inside d (d = spot(T-1) - Binance 60-s
  average before open). `mom`, `imb`, `volu` end at T-1.
- `fut_rv`, `rT`, `bas_drift`, `r1n`, `*_next`, `fill_*` contain future data but are used only as
  the volatility-fit target (law.py on PRE/L-sets), the dropped control, delay variants and the
  maker fill. `law_apply` uses `vol_design` (rv60..rv14400, brv300, hour, tau, sv60, sv14400) and d
  only. `signals` uses ask, bid, mid, tau, pc only.
- Forward fill is past-only (maximum.accumulate).
- Candle alignment: q = (end_period_ts - open)//60 - 1, decision at end_period_ts. Second-level
  regression of the Kalshi mid change over the candle on Binance returns (rows with mid 0.2-0.8,
  slot-clustered): coef on [T-60,T-1] 162 (t 31.7), [T-1,T] 153 (t 5.9), [T,T+1] 51 (t 6.5),
  [T+1,T+2] 14 (t 1.0), later ~0. So the candle close is stamped ~0.3-0.5 s after T on Binance's
  clock (or the clocks are offset). The price therefore knows slightly more than the law. That is
  adverse to a rule that buys when law >= price (hurts R1, does not flatter). The amendment's
  "0.02 with the next minute" is mostly the 1-second overlap (r1n spans T-1..T+59) plus this.
- Placebos: law with spot 60 s staler -> +0.61 c (t 1.29); 300 s staler -> +1.12 c (t 1.97); a
  deliberate leak (spot at T+59) -> +4.02 c (t 20.6). The rule is far from the leak signature.

(b) Walk-forward L<month> law: REFUTED as an outcome leak [M]. `synth` rows have close <= b - 1 s
(op < b - 900); `spot()` loads one day past b but no row reads it. No Kalshi data enters. Note:
L2026-05..L2026-08 read spot inside ARCHIVE-A's span; spot paths determine those windows' outcomes
(within basis), but no price is read, so ARCHIVE-A stays usable. Minor: the law's form was chosen
on PRE (later than the archive); fine.

(c) Clustering: slot clustering is VALID for dependence on DISCOVERY [M]: t +3.25 (slot, 1,668),
+3.24 (hour, 565), +3.27 (6 h, 96), +3.32 (day, 24). Block bootstrap share <= 0: day 0.0011,
6 h 0.0011, hour 0.0010. No cross-slot correlation shows. The problem is skew (objection 6), not
dependence. Law increment: agree minus disagree among favourites +1.40 c, slot-clustered t +3.43.
A row-level stratified permutation of the law flag gives p < 1/2000 but is invalid (rows of a
window share Y); do not cite it.

(d) Taker at closing ask: partly achievable [M]. No empty-book encodings reach R1 (0 buys with
bid <= 0.001, 0 sells with ask >= 0.999; taker() excludes ask >= 0.9999 and bid <= 0.0001). All
DISCOVERY candles are present for all 14 minutes (191,520 = 6 x 2,280 x 14 rows) and every R1
trade minute has Kalshi volume > 0; 94% of R1 trades had a print at or through the entry price in
that minute. Spreads are tight (median 0.2 c). The weakness is depth at a sub-penny top of book
(objection 3) and that the archive may have missing candles that `lib.load` silently drops
(report the count, as the amendment already says).

(e) Sequential rule: controls the joint FPR (~5e-5 overall), but the archive step is ~0.0015 not
0.0005 (objection 6), and its power is poor unless six coins are live (objection 2). A fail at
FORWARD with t<2 says little about a 0.5 c edge (power 0.28).

(f) Fee: formula 0.07 x C x P x (1-P) matches the series records (`quadratic`, multiplier 1, as
stated in 2026-12-16-mm-smallcoin-split.md; an independent blog says the same for KXBTC15M). Kalshi
rounds the fee up to the next cent per order [I, from memory; not re-verified here]. At 100 lots
and p=0.95: $0.3325 -> $0.34, +0.008 c per contract: negligible. At 1 lot it is +0.67 c
(mean +0.76 c, t 1.82). So 7p(1-p) is right only if 100 lots fill at the closing ask, which is
unmeasured. Applying today's fee to May-Aug 2026 is a fair question as stated.

## Cheap falsification tests on DISCOVERY not in your list (all run, numbers above)

1. Stale-spot placebo (spot at T-61 s): +0.61 c, t 1.29. Half the edge needs the last minute of spot.
2. Whole-cent entry: +0.98 c, t 2.36. Sub-penny vs whole-cent split: +1.46 vs +0.92.
3. 1-lot and 10-lot fee rounding: +0.76 (t 1.82) and +1.30 (t 3.13).
4. Day/6h/hour clustering and block bootstrap (no change).
5. Null-size simulation of t under the observed skew (objection 6).
6. Law increment test (agree minus disagree, t 3.43).
7. Second-level timing regression of candle close vs Binance (no flattering leak; close ~T+0.4 s).

## Overclaims (quoted)

- "At 0.5 c and about 7,000 slots with a trade the expected t is near 3." -> 2.46.
- "positive in each of the six coins" -> per-coin t +1.2..+2.4; no-law is negative in two coins.
- "so the price range does trade in size" -> daily taker volume says nothing about size at the
  closing sub-penny ask at a given minute.
- "Pass: ... one-sided 0.0005" (inherited) -> actual ~0.0015 under the observed skew.

One source viewed twice: FORWARD overlaps DESIGN2/DEV/SPENT/K-DESIGN (objection 5).
Bet against first: that 100 lots fill at the sub-penny closing ask.
Least want to be wrong about: that the archive candles are the same object as live-tier candles
(endpoint, schema, tick regime). If they are not, any ARCHIVE-B number tests something else.

## Probability R1 passes ARCHIVE-B as specified

- With the code exactly as frozen: < 5% (objection 1; most likely outcome "not evaluable" or a
  post-freeze patch).
- With the fetch fixed: true mean 0.2-0.6 c [I]; P(t >= 3.3 at step 1) ~ 15% if six coins are live,
  ~5% if ETH+SOL only; P(archive step passed incl. the A route) ~ 20-25% / ~8%. P(finding after
  FORWARD) ~ 8% / ~3%.
- Point estimate: about 12% for passing the archive step, given unknown coverage.

## Required amendments before the look (exact)

1. Fix fetchmin for the historical tier (per-ticker endpoint, dual-shape fields), prove on a seen
   market, freeze that commit; blind coverage print allowed without spending the look.
2. State coin-month coverage and the recomputed E[t] table; correct "near 3"; raise the
   not-evaluable floor to ~6,500 slots or label smaller samples "underpowered".
3. Add first-signal-per-(coin, window) as co-primary (same marks) or primary.
4. Archive criterion: studentized slot bootstrap one-sided 0.0005, or state true size ~0.0015.
5. FORWARD = VALIDATION before 2026-11-25 22:00; SPARE non-deciding; cite the overlap files.
6. Pre-declare the whole-cent and 1-lot-fee lines and the sub-penny share for every opened set.
7. Spot-gap data rule (coin-day missing if spot file absent/short; drop rows with stale spot).

Sources: Kalshi historical data docs https://docs.kalshi.com/getting_started/historical_data ;
historical candlestick schema https://cdn.jsdelivr.net/npm/kalshi-typescript@3.13.0/docs/MarketCandlestickHistorical.md
and .../BidAskDistributionHistorical.md ; HistoricalApi https://cdn.jsdelivr.net/npm/kalshi-typescript@3.13.0/docs/HistoricalApi.md ;
fee multiplier note https://www.botforkalshi.com/blog/kalshi-15-minute-bitcoin-markets .
