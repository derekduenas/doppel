# The system I would build

A design for one owner working with AI agents, trading event contracts on Kalshi and
Polymarket US. Written 2026-12-15. It is a design, not a result: nothing tested so far makes
money after fees, and this document does not claim otherwise. Measured numbers come from
`evidence/2026-12-15-mm-speed/RESULT.md` and from the operations agents' reports.

## The idea in one paragraph

Profit is edge times size times frequency, minus fees and mistakes. Firms beat us on speed and
capital. We can beat them on breadth (AI can price thousands of small markets), on small
capacity (an edge worth $100 a day is not worth a firm's time), on reading rules exactly, and
on how fast we test and discard ideas. So the system is a machine that finds small edges,
proves them before money is at risk, executes them without mistakes, and sizes them by what
has been measured live. Speed is bought only where a measurement shows it pays.

## Six planes

### 1. Data: record everything, lose nothing
- Every feed stored raw and append-only, with the venue's timestamp and our receive time.
- Feeds that cannot be bought later (order books on PM US and Kalshi) are recorded on two
  hosts.
- A completeness report every day and an alert within minutes of any gap, crash loop, clock
  drift or low disk. A recorder that restarts 150,000 times unnoticed must be impossible.
- Readers refuse sealed test periods in code, not by memory.

### 2. Truth: know the venue better than the competition
- For every contract family, a settlement function written from the rulebook and checked
  against real outcomes (PM US BTC windows: 160 of 160).
- Fees taken from statements, not from the published schedule alone.
- A latency book: measured time for every hop to every venue, refreshed daily.
- One simulator that matches orders at venue time. It is trusted for a venue only after it
  reproduces our own real fills trade by trade.

### 3. Intelligence: where the AI earns its place
- **Fair value** for every market: a probability with an uncertainty, scored daily against the
  market's own price. A model that cannot beat the price on Brier score trades nothing.
- **Scanner** across all markets, ranking by expected dollars a day after fees: spread, how
  often we would be picked off, how many fast competitors are present, incentive payments.
- **Research team of agents** with fixed roles: one proposes mechanisms, one attacks them, one
  reduces them to an equation, one audits runs. Every trial is logged, tests are corrected for
  how many were tried, and each rule gets one look at sealed data.
- **Slow-market forecasting**: agents read news, filings and rules and write timestamped
  probabilities to an append-only ledger, scored against the market price at that moment.
  This is where language models have a real advantage, because the horizon is minutes to days.
- Language-model output is never executed and never sizes a trade. It produces forecasts and
  hypotheses, which the rest of the system scores.

### 4. Execution: correct first, then fast
- One process per venue, in the venue's region: Northern Virginia for PM US and Coinbase, Ohio
  for Kalshi and for Binance (66 to 68 ms).
- Event-driven, orders prepared ahead and signed fresh, connections kept warm, duplicate
  feed connections raced. Cancels always go before new orders.
- The best order entry the venue allows us: REST or gRPC now, FIX if we qualify.
- The same strategy code runs in the simulator, in shadow and live.
- Every order carries stamps for each hop, so slippage can be split into latency, queue and
  model error.

### 5. Risk: a separate process that fails closed
- Only the risk process can approve an order. Strategies can only ask.
- Limits per market, per strategy and per day. A drawdown ladder. Halts that stay on until a
  person clears them.
- The order ID is written to disk before the order is sent. On every start, positions and
  open orders are rebuilt from the venue before anything trades.
- Size is a fraction of Kelly on the lower confidence bound of the edge measured live. A
  simulated edge sizes nothing.

### 6. Operations and governance
- One owner per host. Separate keys for recording and trading, each with the least permission
  the venue offers.
- Everything deployed comes from a pinned commit.
- A one-page daily report: profit split into edge, fees and slippage against what the
  simulator predicted; data completeness; latency.
- A monthly cost cap and a stop date.

## The promotion ladder

| Stage | Evidence required | Who decides |
|---|---|---|
| Idea | A mechanism: who loses money and why | Research agents |
| Design | Positive on design data after fees, survives the adversary | Research agents |
| Sealed test | One look at untouched data, rule committed first | Owner approves the look |
| Forward shadow | At least 14 days live data, no orders, rule committed first | Automatic |
| Tiny live | Real fills match the simulator | Owner approves |
| Scale | Size follows the lower bound of live edge | Owner sets limits |

Anything that fails a stage is recorded and not retried with small changes.

## Where to look for edge, in order

1. **Rules and structure.** Contracts whose settlement others model wrongly; sets of related
   markets whose prices cannot all be true.
2. **Quoting where someone pays for it.** Thin markets with wide spreads and incentive
   programmes, quoted with a guard feed. Our best guarded maker reached break-even without any
   incentive.
3. **Slow information.** Markets that resolve on news or data releases, where the forecast
   ledger shows we beat the price.
4. **Speed.** Only where the latency book shows we are in the first group. On PM US BTC
   windows we are not: our orders land 78 to 110 ms after a move and the fast path is closed
   to our volume tier.

## What exists and what does not

| Plane | State |
|---|---|
| Data | Recording on two hosts; no gap alerts; PM US book with prints not archived since 8 Dec |
| Truth | Settlement rule, latency measurements and venue-time simulator done; fills unverified |
| Intelligence | BTC fair value and race study done; no scanner; no forecast ledger in this repo |
| Execution | Shadow path at 0.1 ms internal; no live fills |
| Risk | Write-before-send prototype; not connected to a strategy |
| Operations | Weakest: no alerts, shared keys, small disk |

## Build order

1. Alerts, key separation and disk.
2. Order test and a one-contract live test, to learn whether we get the price shown.
3. Forward shadow test of the BTC taker (expected to fail; proves the path).
4. Scanner across all markets.
5. Forecast ledger for slow markets.
6. First strategy through the ladder.

## Shared rules for the two builds

Two builds work on this system. They stay separate codebases and share these rules.

| | Neon | Ohio |
|---|---|---|
| Repo | `atlas-os`, branch `feat/neon-system-v1` | `atlas-omega`, `main` |
| Host | Apex (New York) | AWS Ohio |
| Planes | Data archive, operations, scanner, forecast ledger, research | Execution, risk, live recording of PM US and Kalshi, forward tests |

1. **One owner per host.** A build changes only its own host. Neon's watchdog runs on both;
   any other change on the other host is requested, not made.
2. **Sealed periods.** Nobody reads or summarises archive data from 2026-11-27 01:00 to
   2026-11-28 03:00 UTC or from 2026-12-03 00:00 to 2026-12-08 12:00 UTC. Offline checks use
   2026-11-28 03:00 to 2026-12-03 00:00 UTC, or data recorded from 2026-12-15 onward.
3. **Keys.** No trading key is read outside a signer. Recording uses read-only access. The
   file `pmus-riskd-retail-trading-key.cred` is never read.
4. **No orders** from either build until a strategy has passed the promotion ladder and the
   owner approves in writing for that strategy.
5. **Rules before results.** A pass rule and sample are committed before any score is read,
   and sent to the research agent for review. A code change restarts the count.
6. **One data path.** Ohio records and ships to Apex `ohio-archive/`. Apex archives and
   prunes. Research gets data as dated exports from Apex.
7. **One handoff into execution.** Research produces a rule as code plus a replay that the
   execution engine must match exactly, as was done for `jumpdef.py`. Strategy code never
   sends orders; it asks Ohio's risk gate.
8. **Reports** give measured numbers only, each with host, time and sample size, and say
   plainly what was not done.
