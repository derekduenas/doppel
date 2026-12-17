# PM US order timing: part A result, part B not run

Date: 2026-12-17. Source: Neon's pasted report (run 12:37Z to 12:50Z) plus my own public
metadata checks at 12:52Z to 12:55Z. No orders were sent by anyone.

## Part A (Neon, 200 samples each, ms)

| From | Target | Cloudflare edge | p50 | p90 | p99 |
|---|---|---|---|---|---|
| Apex nyc1 | api.polymarket.us warm GET | EWR | 6.91 | 7.85 | 10.29 |
| Apex nyc1 | gateway.polymarket.us warm GET | EWR | 8.22 | 10.50 | 13.85 |
| AWS Ohio | api.polymarket.us warm GET | CMH | 7.29 | 8.92 | 10.37 |
| AWS Ohio | gateway.polymarket.us warm GET | CMH | 6.41 | 7.08 | 8.59 |
| AWS Ohio to Apex nyc1 | TCP SYN/ACK round trip | - | 17.33 | 20.80 | 36.85 |

Chrony offsets were under 0.1 ms on both hosts.

Reading:

- New York is not closer to PM US than Ohio on a GET (6.9 to 8.2 ms against 6.4 to 7.3 ms).
- Relaying a CME event from Ohio to New York costs about 8.7 ms one way (half of 17.3 ms).
  So sending PM US orders from New York would be slower than sending them from Ohio. My
  earlier suggestion to fire from New York is withdrawn.
- If an order POST takes about as long as these GETs, an order sent from Ohio would be at the
  venue roughly 10 to 13 ms after the CME event (6 ms CME to Ohio plus up to one GET round
  trip). That is an estimate, not a measurement: a GET does not pass through order checks or
  the matching engine. Part B is still needed.
- Ohio holds no PM US order credential, only a market-data one. Sending from Ohio needs the
  owner to place an order credential there.
- Databento on nyc1: nyc1 holds a different Databento key from Ohio's. Not pursued, since
  New York is no longer the place to send from.

## Part B: not run

Neon found no open PM US BTC 15-minute market and sent 0 orders. Open orders 0, positions
unchanged.

My check of the public market list (metadata only): 15-minute windows are normally listed in
hourly batches about 12 hours ahead. The last batch ran at 2026-12-16T23:00Z and covered
windows up to 10:45Z. Windows from 11:00Z on did not exist for BTC, ETH or SOL. From 12:47Z
PM US began listing windows late, one coin at a time and after the window had started (DOGE
12:47Z, HYPE 12:49Z, ETH 12:50Z, ZEC 12:52Z). At 12:55Z BTC, SOL and XRP short windows were
still missing. This looks like a listing failure at the venue that is being repaired.

Consequences:

- Run part B only once BTC 15-minute windows are listed normally again.
- Ohio's CME replay design day (2026-12-17 05:00Z to 12-18 05:00Z) has a hole in PM US BTC
  from 11:00Z until the windows return.
- Neon's export for 2026-12-16 to 12-20 will have the same hole.

## Disclosure

The days 2026-12-16 to 12-20 are the holdout for the amended delta-taker one look. While
checking the outage I read market-list metadata (slug, start and end time, status), the state
and number of book levels of some windows, and by accident the first characters of one expired
window's opening price (`cpc-btc-updown-15m-2026-12-17-0345z`, "0.4"). I did not read prices,
trades or outcomes otherwise. Separately, Ohio's pasted reports showed me timing and replay
summaries of PM US BTC for 2026-12-16 23:30Z to 2026-12-17 03:40Z (a CME-trigger rule, not the
delta-taker rule).
