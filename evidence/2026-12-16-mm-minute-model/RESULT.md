# Minute-level model on Kalshi 15-minute coin windows: result

**Verdict: a real edge in May to August 2026 (t 9.0 on a sealed set), gone by November. Not a
finding on recent data. Nothing here is tradeable today.**

Pre-registrations: `evidence/prereg/2026-12-16-mm-minute-model-split.md`, `-amendment-1.md`,
`2026-12-17-mm-minute-model-amendment-2.md`. Every set below was opened once, after its rule was
frozen and pushed. All results are one contract bought at the closing quote of a one-minute
candle, after the 7 c x p x (1 - p) fee. No order was placed.

## Rules

- **R1:** with 180 to 840 s left, buy the side priced 90 to 98 c if a spot-only probability model
  (the "law": volatility forecast from Binance 1-second prices, calibrated on synthetic windows,
  refitted on the 38 days before each period) gives that side at least its price.
- **R2:** blend logit(mid) and logit(law) with weights 0.72 and 0.33; trade when the blend beats
  price plus fee by 1 c.

## Results

| set | coins | dates (window close) | R1 mean | R1 t | R1 p | R2 mean | R2 t | status |
|---|---|---|---|---|---|---|---|---|
| DISCOVERY | six | 2026-10-10 to 11-03 | +1.40 c | 3.38 | 0.0026 | +2.69 c | 3.53 | selected; rules chosen here |
| ARCHIVE-B | six | 2026-05-01 to 09-01 | **+1.495 c** | **9.03** | < 0.000005 | +1.661 c | 5.66 | sealed, one look: pass |
| FORWARD | six | 2026-11-03 to 11-25 22:00 | +0.148 c | 0.27 | 0.41 | +0.008 c | 0.01 | sealed, one look: not confirmed |
| SPARE | six | 2026-11-28 03:00 to 12-03 | -0.47 c | -0.34 | 0.66 | -0.71 c | -0.39 | decides nothing |
| NZ-RECENT | NEAR, ZEC | 11-03 to 12-12 (three pieces) | +0.353 c | 0.62 | 0.28 | +0.868 c | 0.76 | sealed, one look: fail |

t is clustered by 15-minute slot; p is the one-sided slot-cluster bootstrap-t (200,000 resamples).
Six coins: ETH, SOL, XRP, DOGE, BNB, HYPE. Trades and slots: ARCHIVE-B 56,756 / 9,677; FORWARD
6,103 / 1,488; NZ-RECENT 3,401 / 1,380. Outputs as first printed: `archive-b/`, `forward/`, `nz/`.

Labels under the pre-registrations: R1 and R2 are an **archive pass, not confirmed on recent
data** (amendment 1) and a **fail** on the two series never used before (amendment 2).
ARCHIVE-A (January to April 2026) and NZ-HIST were not opened.

## Is the archive result real

An independent reviewer rebuilt the panel and the rule from the raw files with its own code and
got the same trade count, mean and t to the digit (`adversary-review-2/REPORT.md`). Its checks:

- No look-ahead. The candle's closing quote reflects spot up to about 0.4 s after the minute mark;
  the law uses spot up to 1 s before it. The strike equals the previous window's settlement value.
- Placebos give zero or below: the law of another window, another coin, or 15 minutes earlier.
- A deliberate leak looks different: it adds a lot at the decision minute and nothing a minute
  later. The rule keeps +0.92 c entering a minute later and +0.95 c with spot 60 s old.
- t is 8.6 clustered by day and 6.6 by week. Without the best ten days it is +1.27 c (t 6.9).

Not established: that the quote could be filled for size. A candle has no depth.

## Why it stopped working (post hoc description, `decay.txt`)

- Median spread on R1's trades: 2.0 c in May, 0.7 c in late July, 0.3 c in November.
- Median Kalshi volume in the signal minute: about 130 contracts in May, 1,350 in August, 4,600 in
  November.
- Brier score of the mid minus Brier of the blend: +12.2e-4 (t 10) in May, +2.4e-4 in August,
  +1.6e-4 on DISCOVERY, -1.3e-4 on FORWARD. The market now prices these windows as well as the law
  plus the market together.
- With the law refitted on the 38 days before FORWARD, R1 on FORWARD is -0.45 c
  (`forward/refit-posthoc.txt`). A stale law is not the reason.
- NEAR and ZEC opened three and a half months later than the youngest of the six coins and show
  the same November result. The edge ended with the calendar, not with the age of the market.

## Size (post hoc, never a test)

`archive-b/sizing-posthoc.txt`: at 2% of the signal minute's volume, R1 on ARCHIVE-B is about
$155 a day on paper, and that assumes fills at the candle quote. A book survey on 2026-12-17
(`depth-survey.txt`, sizes only, public snapshots) found a median of about 95 contracts at the best
price when the favourite is at 90 to 98 c, about 640 within half a cent and 1,440 within a cent.

## What carries forward

- The method: a spot-only law fitted on synthetic windows, sealed sets, bootstrap-t for a payoff of
  many small wins and rare 93 c losses, an independent rebuild before believing a number.
- The pattern: Kalshi's short-dated coin markets were mispriced against a simple model for months
  after launch and were then repaired within about one quarter. A new contract type is where the
  same work has a chance.
- `evidence/prereg/2026-12-17-mm-minute-model-live.md` (live paper test with recorded depth) stays
  written. After FORWARD and NZ-RECENT its chance of a pass is low; it is not worth a recorder on
  its own.

## Reproduce

`RULE_FROZEN=yes sh run.sh "2026-05 2026-06 2026-07 2026-08"`, then `test.py ARCHIVE-B`;
`test.py FORWARD`; `test.py SPARE`; `nz.py fetch`, `nz.py build`, `nz.py test`. Data hashes are in
each output folder.
