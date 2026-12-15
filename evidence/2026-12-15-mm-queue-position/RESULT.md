# Maker profit by queue position, PM US BTC 5m and 15m windows

Date: 2026-12-15. Measurement and replay on recorded design data; no orders were sent.
Data: DEV + SPENT + K-DESIGN and DESIGN2, 3.5 days, 1,343 windows. Sealed periods untouched.

## Verdict

Queue position matters, but it is not what stops us. A maker that joins the best price loses
at every place in the queue, including always-first, because about two thirds of its fills
come from being run over when the price moves, not from the queue.

## 1. Where the resting side earns (all makers, public prints; `profit-by-queue-position.txt`)

Resting side of every printed trade, zero maker fee, price received against the mid 5 s later:

| | 15m | 5m |
|---|---|---|
| Printed contracts per day | 8.5 million | 31.1 million |
| All makers, 5 s | +$53,000/day (+0.63¢/contract) | +$222,000/day (+0.72¢) |
| All makers, held to settlement | −$28,000/day (−0.33¢, t about −1) | +$285,000/day (+0.92¢) |

Fills at the best price shown just before the taker burst, against fills behind it:

| | Share of volume | 15m, 5 s | 5m, 5 s |
|---|---|---|---|
| At the best price | 63% | +0.16¢ (16% of the profit) | +0.32¢ (28%) |
| Behind the best price | 32% | +1.52¢ (79% of the profit) | +1.44¢ (64%) |

One contract always resting at the best price, by its place in that queue (5 s):

| Place in the queue | Filled in | 15m per fill | 15m per day | 5m per fill | 5m per day |
|---|---|---|---|---|---|
| First | 100% of bursts | +0.28¢ | +$336 | +0.43¢ | +$1,422 |
| 10% back | 39-44% | +0.11¢ | +$59 | +0.27¢ | +$344 |
| 25% back | 27-31% | +0.04¢ | +$14 | +0.17¢ | +$151 |
| Half way | 20-22% | −0.01¢ | −$2 | +0.10¢ | +$64 |
| At the back | 14% | −0.04¢ | −$7 | +0.05¢ | +$24 |

- At the best price nearly all the value is at the very front. The first tenth of the queue
  takes 36-38% of the volume; the back half earns nothing in 15m and little in 5m.
- "First" is an upper bound nobody holds: after each fill a real order rejoins behind others.
- Most of the money is behind the best price, paid by takers who sweep several levels.

## 2. What a maker joining the best price would get (`touch-maker-by-queue-place.txt`)

Replay: rest 100 contracts at the best bid and the best ask, rejoin after every fill or
price change, 100 ms order latency, the public 10 Hz book. "Place" is how much of the size
shown is ahead of us each time we join.

| Place when joining | 15m, 5 s | 15m per day | 5m, 5 s | 5m per day |
|---|---|---|---|---|
| Back (realistic) | −0.80¢ | −$48,000 | −0.85¢ | −$92,000 |
| Half way | −0.77¢ | −$48,000 | −0.81¢ | −$90,000 |
| 10% back | −0.68¢ | −$44,000 | −0.66¢ | −$80,000 |
| Always first (upper bound) | −0.58¢ | −$40,000 | −0.50¢ | −$67,000 |

Where the fills come from (5m, always first): 36% are queue fills at our price (+0.54¢),
35% are trades that went through our price (−1.07¢), 29% are the book moving through us
(−1.13¢). At the back of the queue only 10% are queue fills.

- Moving from the back to the front is worth 0.2 to 0.35¢ per contract. The loss from being
  run over is about 1¢ per contract on two thirds of the fills.
- 20 ms order latency is no better than 100 ms. The limit is how old our view of the book
  is (about 50 ms feed delay plus 100 ms between snapshots), not how fast the order travels.
- 10-contract orders lose less per contract (−0.16¢ to −0.28¢ when first) and still lose.

## 3. Does the Kalshi feed stop us being run over? (`touch-maker-kalshi-guard.txt`)

Same maker on the 5 hours with both venues (20 windows of 15m): quote a side only while
Kalshi's mid is at least 1¢ on the safe side of our price.

| Setup | Contracts in 5 h | 5 s per contract | 5 s total | t (20 windows) |
|---|---|---|---|---|
| No guard, back of queue, 100 ms | 1,082,000 | −0.86¢ | −$9,348 | −7.3 |
| No guard, always first, 100 ms | 1,229,000 | −0.63¢ | −$7,753 | −7.1 |
| Kalshi guard, back, 100 ms | 214,000 | −0.46¢ | −$985 | −1.2 |
| Kalshi guard, always first, 100 ms | 283,000 | −0.05¢ | −$153 | −0.2 |
| Kalshi guard, back, 20 ms | 189,000 | −0.10¢ | −$196 | −0.2 |
| Kalshi guard, always first, 20 ms | 266,000 | +0.20¢ | +$522 | +0.6 |

- The Kalshi guard removes about 80% of the volume and most of the loss. It is the biggest
  single lever found so far.
- Even with the guard, the fastest order entry and the best possible queue place, the result
  is about break-even at 5 s and negative at 30 s and at settlement. Seeing Kalshi 100 ms
  late gives back about a third of the gain.

## Limits

- No order ids: queue place is inferred from the book just before each burst and
  price-time priority is assumed. About a quarter of executions never print.
- The replay treats a quote as filled when the book moves through it. That is what would
  happen to a quote left in place, but it has not been checked against live orders.
- The Kalshi test is 5 hours on one evening. It was explored on design data with several
  thresholds, so the best row is flattered.
- 5 s markouts assume inventory can be valued at the mid. Getting out costs a taker fee or
  another passive fill.
