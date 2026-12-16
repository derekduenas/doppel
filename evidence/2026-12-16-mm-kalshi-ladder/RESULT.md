> **Superseded 2026-12-16.** The numbers below came from a download that chose strikes by the settlement value (see `download-window-flaw.txt`). They are not evidence. Clean-data results: `clean-design-*.txt`; the rewrite follows the replication look.

# Kalshi hourly BTC ladder (KXBTCD): design-half result. No mispricing; one weak lead being replicated.

Date: 2026-12-16. Public Kalshi history, simulation only. No orders, no account.
Split: `evidence/prereg/2026-12-16-mm-kalshi-ladder-split.md`. TEST (2026-12-08 to 12-15) is unopened.
Scripts: `fetch.py`, `analyze.py`. Outputs: `design-5-terms.txt`, `design-mom-only.txt`.

## Data

360 hourly events with a usable ladder (A: 248, 2026-11-16 to 11-26; B: 112, 2026-11-28 to
12-02), 6,314 strike-snapshots at 45, 30, 15 and 5 minutes before the close. Bitcoin fell from
$65,315 to $58,884 over the period; 162 of 373 hours closed up.

## 1. Are the ladder's prices right? Yes, as far as this sample can tell.

| Price of YES | Rows | Mean price | YES won | Difference | t (by event) |
|---|---|---|---|---|---|
| 5–20¢ | 1,509 | 11.2 | 11.5% | +0.3¢ | +0.2 |
| 20–40¢ | 1,090 | 29.6 | 25.8% | −3.8¢ | −2.0 |
| 40–60¢ | 997 | 49.7 | 47.3% | −2.4¢ | −1.1 |
| 60–80¢ | 1,161 | 70.5 | 69.7% | −0.9¢ | −0.4 |
| 80–95¢ | 1,555 | 88.9 | 89.1% | +0.3¢ | +0.2 |

- No longshot bias and no volatility premium: the ladder's own width is 0.94 times the width
  realised over the previous hour (median).
- The middle buckets run slightly against YES. In a market that fell 10% this is what drift
  looks like, and one bucket in five at t = −2 is close to chance.

## 2. Price-offset model, five terms (`design-5-terms.txt`)

| Term | A | B | A+B |
|---|---|---|---|
| ls (favourites mispriced) | +0.075 (t +0.7) | −0.039 (−0.2) | +0.039 (+0.4) |
| vr (ladder width vs realised) | +0.265 (+0.6) | −0.925 (−1.3) | −0.062 (−0.2) |
| resid (strike off the ladder's own curve) | −1.346 (−1.5) | −0.147 (−0.1) | −0.922 (−1.2) |
| mom (ladder centre's move over 30 min) | −0.067 (−1.5) | −0.168 (−2.3) | −0.088 (−2.3) |
| ls5 (favourites, last 5 min) | +0.036 (+0.2) | +0.239 (+0.6) | +0.040 (+0.2) |

Taker test with all five terms, coefficients from one half and orders on the other, 2¢ margin,
full fee: A→B +$258 on 26 orders (t 1.1); B→A −$367 on 413 orders (t −0.4). Nothing.

## 3. The one term with a consistent sign: fade the last 30 minutes (`design-mom-only.txt`)

| Fit on | Trade on | Margin | Orders | Per contract | P&L | t (event) | t (day) |
|---|---|---|---|---|---|---|---|
| A | B | 1¢ | 29 | +13.0¢ | +$376 | 1.6 | 3.1 |
| A | B | 2¢ | 18 | +18.8¢ | +$339 | 2.1 | 2.7 |
| B | A | 1¢ | 279 | +0.8¢ | +$230 | 0.3 | 0.4 |
| B | A | 2¢ | 217 | +3.1¢ | +$674 | 0.9 | 1.1 |

- Positive both ways, but it was picked from five terms after seeing both halves, and the
  larger half has t below 1.
- Size: about $1,000 over 15 days at 100 contracts an order. Candles carry no depth, so
  whether more than 100 contracts could be had at the quoted price is not known.
- Status: a lead. Rule and pass mark are fixed in
  `evidence/prereg/2026-12-16-mm-kalshi-ladder-fade.md` and it is being replicated on an older,
  unseen fortnight (2026-10-31 to 11-16) before TEST is touched.

## 4. The options snapshot lead is not supported

The live snapshot (`options-snapshot-2026-12-16T0320Z.txt`) suggested Kalshi prices only half of
the options skew, which would make YES too cheap around the money. Over the design half YES
around the money won slightly less often than priced, not more. That comparison is confounded
by the falling market and uses no options history, so it does not refute the idea; it gives
no support for it either.
