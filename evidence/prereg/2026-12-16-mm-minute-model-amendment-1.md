# Amendment 1: frozen rules and test for the minute-level model (2026-12-16)

Amends `2026-12-16-mm-minute-model-split.md`. Written and pushed before any quote, price or
result outside DISCOVERY is requested. What was read outside DISCOVERY before this file: close
times of market records in Kalshi's historical tier, to learn how far back each series goes.
First market: ETH 2025-12-10, SOL 2026-01-09, XRP 2026-02-11, BNB by 2026-03-07, DOGE and HYPE
by 2026-03-18. No price, strike, result or candle from those markets was read.

A draft of this file was attacked by an independent reviewer before the look
(`evidence/2026-12-16-mm-minute-model/adversary-review-amendment-1.md`). Its seven required
changes are all in this version; where I did less than it asked, that is said.

## Why an amendment

1. The spot-return control in the first file is biased for trades chosen by a model: the signal
   is correlated with the later spot move, so the control does not have zero mean. On DISCOVERY
   it turned a raw loss of 1.37 c (t -2.1) into a "controlled" gain of 1.72 c (t +3.3). The pass
   mark now uses the raw result only.
2. Kalshi's historical tier holds the same series for months before DISCOVERY. None of it has
   been requested. It gives a much larger test set than VALIDATION alone.
3. The payoff is a small win about 95% of the time and a loss of about 93 c otherwise. With that
   shape the ordinary t runs high: with the true mean set to zero, t >= 3.3 came up 0.14% to
   0.23% of the time against a nominal 0.05% (reviewer's simulation). The pass mark is now a
   studentized bootstrap p-value, which corrects for it.

## What DISCOVERY showed (six coins, 2026-10-10 to 11-03, 2,280 windows each)

Not findings. About ten neighbouring variants were scored, so these are selected numbers and
will shrink. Full output: `evidence/2026-12-16-mm-minute-model/discovery-test-output.txt`.

| Rule | Trades | Mean per contract | t (slot) | Bootstrap-t p | First signal per window only |
|---|---|---|---|---|---|
| R1 | 6,995 | +1.40 c | +3.38 | 0.0026 | +1.07 c, t +2.30 |
| R2 | 8,685 | +2.69 c | +3.53 | 0.0003 | +2.17 c, t +3.06 |
| R3 | 5,455 | +1.42 c | +2.89 | 0.0063 | +0.97 c, t +1.81 |

Things that cut against R1 on DISCOVERY: without the law it earns +0.30 c (t +0.9); 80% of its
entries are at sub-penny prices, and with entry moved to the next whole cent it earns +1.03 c
(t +2.5); with the fee rounded up to a whole cent (one-contract orders) +0.80 c (t +1.9); with
entry one minute later +1.04 c (t +2.6); with the law fed spot that is 60 s older +0.61 c
(t +1.3, reviewer); three days carry 39% of its total. R2's coefficients were fitted on
DISCOVERY itself.

Checked and clean on DISCOVERY: no input is later than one second before the decision; the
candle close reflects spot up to about 0.4 s after the minute mark, which works against the
rules; clustering by hour, 6 hours or day gives the same t as by slot.

## Frozen rules

Code: `evidence/2026-12-16-mm-minute-model/` at the commit that adds this file (`rules.py`,
`lib.py`, `panel.py`, `law.py`, `fetchmin.py`, `test.py`, `run.sh`). Decision minutes: time left
180 to 840 seconds. Prices and fees as in the first file. "Law" is the spot-only probability
from `law.py`.

| Rule | Definition |
|---|---|
| R1 (co-primary) | Taker. Take the side whose taker price q (ask for yes, 1 - bid for no) is 0.90 to 0.98, if the law's probability of that side minus q is 0 or more. `{"name":"fav","lo":0.90,"hi":0.98,"gap":0.0,"tmin":180,"tmax":840}` |
| R2 (co-primary) | Taker. p* = logistic(-0.0218 + 0.7226 logit(mid) + 0.3344 logit(law)), both clipped to 0.004..0.996. Buy yes if p* - ask - fee is 0.01 or more; sell yes if (1 - p*) - (1 - bid) - fee is 0.01 or more (fee in probability units). `{"name":"blend","c":[-0.0218,0.7226,0.3344],"margin":0.01,"tmin":180,"tmax":840}` |
| R3 (secondary) | Maker. R1's signal; rest at the closing bid (ask) for the next minute, filled only on a trade strictly through the price. |

The law is never fitted on a period it is applied to:

- DISCOVERY and FORWARD: `law.json`, fitted on spot for 2026-09-01 to 10-09 (sha256
  `b3788a5d…9f2dcb90`).
- An archive month: `law.py fit L<month>`, the same procedure on the 38 days of spot that end
  where the month begins.

## Sets

| Set | Windows closing (UTC) | Status |
|---|---|---|
| ARCHIVE-B | after 2026-05-01 00:00 to 2026-09-01 00:00 | test set, first look |
| ARCHIVE-A | after 2026-01-01 00:00 to 2026-05-01 00:00 | sealed reserve; opened only as stated below |
| FORWARD | after 2026-11-03 00:00 to 2026-11-25 22:00 | opened only if a co-primary rule passes the archive step |
| SPARE | after 2026-11-28 03:00 to 2026-12-03 00:00 | opened with FORWARD, reported, decides nothing |

FORWARD is VALIDATION cut at 2026-11-25 22:00, and SPARE decides nothing, because BTC windows on
other venues were studied in the hours after that cut and across SPARE (DEV, SPENT, K-DESIGN,
DESIGN2 of earlier files in this folder; "buy the favourite late" was scored there at about
zero). Coins move together, so those hours are not unseen.

All six series have markets through ARCHIVE-B. Not requested under this amendment: 2025-12,
2026-09-01 to 2026-10-09 (the law's form was chosen on that period's spot), and every period the
first file lists as never requested.

## Test

Statistic for each rule: mean result per contract over all trades of the set, in cents after
fee, raw. Test: slot-cluster studentized bootstrap (bootstrap-t), 200,000 resamples, seed 1; the
p-value is the share of resamples whose own t, measured from the sample mean, is at least the
sample's t (`rules.boot`). Fee 7 c x p x (1 - p) in every period (today's fee: the question is
whether today's costs would have been covered).

1. ARCHIVE-B, one run of `test.py ARCHIVE-B`.
   - A co-primary rule passes this step with mean > 0 and p <= 0.00025 (two rules, 0.0005 in all).
   - If neither passes and neither has p <= 0.02: both fail. ARCHIVE-A, FORWARD and SPARE stay
     sealed.
   - If neither passes and at least one has p <= 0.02: ARCHIVE-A is opened once
     (`test.py ARCHIVE-AB`). A co-primary rule passes the archive step if the pooled A+B result
     has mean > 0 and p <= 0.0001. Otherwise both fail and FORWARD stays sealed.
   - Chance of a false pass at the archive step, both rules and both routes: at most 0.0007.
2. If a co-primary rule passed the archive step: FORWARD and SPARE, one run each. For a rule that
   passed the archive step, on FORWARD:
   - mean > 0 with p <= 0.025, and R1 also with its whole-cent-entry variant above zero:
     **finding**.
   - mean > 0 otherwise: **archive pass, not confirmed on recent data**. Reported in those words.
   - mean <= 0: **archive pass, absent on recent data**. Not a current edge.

R3 is reported with the same statistics on every set that is opened; it is called a pass only
with p <= 0.0001 on the archive and mean > 0 with p <= 0.025 on FORWARD. It never causes a set
to be opened.

Reported alongside for every opened set, as description and not as tests: the first signal per
(coin, window) with its own p-value; by coin, by month, by time left; t clustered by day; R1 with
a one-minute entry delay, at the worst quote of the next minute, without the law, with the fee
rounded up to a whole cent, and with entry at the next whole cent; the share of entries at
sub-penny prices; the share of results that match `expiration_value >= strike`; counts of
windows, candles and rows missing. The reviewer asked for the first-signal statistic to be
co-primary; I kept every signal as the unit because slot clustering already treats a window's
entries as one observation, and I report the first-signal result next to it each time.

## Data rules fixed now

- Archive candles come from `/historical/markets/{ticker}/candlesticks`. The path was checked on
  663 ETH markets of DISCOVERY that sit in the historical tier: every one of 12 fields in every
  candle is identical to what the live endpoint gave (`/historical/cutoff` market_settled_ts
  2026-10-17).
- A window is used if its record has a yes/no result and a strike. A row is used if bid and ask
  are present with ask >= bid (`lib.load`) and it passes the spot-gap rule (`panel.fresh`): a
  real spot observation for the coin and for BTC in the 60 s before the decision and at the
  window's open, and real observations in at least half of the 4 hours before. Nothing else is
  filtered.
- Coverage (counts of windows, candles with quotes, rows dropped, per coin and month) may be
  printed before the run; that does not spend the look. A coin-month the endpoint does not
  serve is reported as missing.
- Power, from DISCOVERY's noise (17 c per slot for R1, 34 c for R2) and about 8,500 slots with a
  trade: expected t for R1 is 7.4 if the edge is as in DISCOVERY (1.35 c), 2.9 if it is 0.54 c,
  1.6 if it is 0.3 c. If R1 has fewer than 6,500 slots with a trade on ARCHIVE-B, a fail is
  labelled "underpowered" and is not counted as evidence against the rule.
- The look is spent once any result line for a set has been printed, whatever it shows. Errors
  found afterwards are fixed and reported next to the first printed numbers, which stay in the
  record.

## Expected result, stated now

A pass at the archive step is unlikely: my estimate is 15 to 25% (the reviewer's is 12%). The
DISCOVERY numbers are the best of several variants, R2's weights were fitted there, and my guess
at the true mean for R1 is 0.2 to 0.7 c.

## Limits

- Candle closing quotes are snapshots and the size on offer is not known. On the ETH tape for
  2026-12-09 to 12-12, takers bought about 510,000 favourite-side contracts a day at 95 to 98 c
  with 3 to 14 minutes left, 83% of them in orders of 100 or more. That shows the price range
  trades in size across a day; it does not show that 100 contracts sit at the closing ask of a
  given minute. On those 2.3 days such buyers lost money (t -1.2 to -2.1): a small sample that
  points the other way.
- Kalshi's tick size, fee, contract terms and index may have differed in earlier months. If the
  tails had whole-cent ticks then, the archive tests a coarser market than today's. Results are
  computed from each market's own recorded result; only the law's inputs depend on the terms.
- A pass here is a statement about one-contract paper trades at snapshot quotes. It is not a
  measured fill.
- The maker rule ignores queue position.
