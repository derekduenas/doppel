# DOPPEL · Subscription product and design brief for Claude Code

## Build the product people are paying for

Build DOPPEL’s public subscription site and member experience. DOPPEL analyzes a prediction-market wallet, reconstructs the trader’s decision rules where the evidence permits, and gives the subscriber a **portable strategy playbook**. A subscriber should be able to take the playbook away, watch the relevant market conditions, and make independent entry and exit decisions. This experience should work for different traders, venues, and strategy families.

Open the companion `DOPPEL_Design_Study.html` first. Use it for art direction, interaction and visual hierarchy. Build the product through the repository’s normal entry points. Start with an end-to-end local slice covering the storefront, plans, demo, wallet analysis and playbook export. The existing offline operator desk has a separate audience.

## What a visitor should understand in ten seconds

**Headline:** Find the strategy behind the wallet.  
**Supporting line:** Analyze a prediction-market trader’s entries, sizing and exits. Take the rules into your own research and see when they apply.  
**Actions:** Explore demo · Compare plans.

Show the chain **wallet → evidence → decision rules → independent replay** on the public page. Keep the wordmark and hero statement broad enough to apply to a new wallet or strategy. Use actual addresses and individual strategy names inside examples. Let returning members go directly to their workspace.

## Translate the two references

| Reference | Design decision for DOPPEL |
| --- | --- |
| Futurist-IQ opens with a large left-aligned statement, generous negative space and two visually distinct actions. Its capabilities unfold below the fold in a numbered sequence. | Use one concise promise and two clear actions. Below the hero, explain what the member gets through three steps: **Analyze a wallet**, **Inspect the rules**, **Test them independently**. Show a small piece of the output at each step. [Futurist-IQ](https://www.futurist-iq.com/) |
| Huxley places oversized typography over cinematic artwork, gives individual subjects an illustrated index, and offers both guided progression and direct access to its timeline. | Commission the same attention for DOPPEL’s original artwork. Give strategy playbooks recognizable covers. Inside each one, let a reader jump directly to Entries, Sizing, Exits, Evidence or Replay. [Huxley](https://www.huxleysaga.com/) · [Story timeline](https://www.huxleysaga.com/story) · [Studio Freight’s design gallery](https://me.muz.li/studiofreight/huxley-home-2) |

**Signature object.** Use the paired fingerprint in the study. A solid, engraved impression catches a sidelight. An offset amber impression breaks into segments. It expresses the distance between an observed trade and a reconstructed explanation. Treat the opening image as brand artwork. In analytical charts, every mark must correspond to data and carry a clear label.

**Visual system.** Gallery black, warm bone-white type, thin graphite rules and one burnt-orange accent. Use tightly set display type for the brand, a readable sans for explanations and tabular monospace for market data. At desktop, let the artwork occupy roughly half the first viewport. At 390 px, put the promise and both actions within immediate reach. Reduce the wordmark to a compact header in the member area. Use motion once on entry and briefly on selection; respect reduced motion. The playbook should be readable as a printed field guide.

## Proposed member tiers

The subscription buys increasing depth and portability across eligible wallets. Keep names, entitlements, limits and prices configurable. Commercial amounts, billing intervals and analysis quotas need owner approval before checkout goes live.

| Proposed tier | Who buys it | What the member takes away |
| --- | --- | --- |
| **Explorer** | “I want to understand how this wallet trades.” | Wallet search, historical activity, market and holding-period breakdowns where available, and evidence behind the profile. |
| **Pro** | “I want the trader’s playbook so I can use it myself.” | Explorer plus supported entry, sizing and exit rules; uncertainty by rule; independent paper replay; saved versions and a human-readable or machine-readable strategy export. |
| **Team** | “We research multiple traders together.” | Pro plus shared workspaces, team seats, shared notes and side-by-side wallet or playbook comparison. |

Offer a freely downloadable synthetic example. Member exports of supported wallet reconstructions belong to Pro and Team. The Pro column should show an example of the downloadable product. Keep the useful rule export in the individual plan. For a wallet-specific upgrade, preview its coverage and whether a playbook is available. Give the subscription ongoing value through saved wallets, dated reconstructions and a change history as additional evidence arrives. For the public prototype, label the plans as proposed. Plan comparison and the public demo must work before billing is configured. Activate purchase and renewal copy only when the corresponding flow is working.

## The screens and the job of each

1. **Public home and plans.** Let visitors see the deliverable before picking a tier. Show a small playbook excerpt with an entry and exit side by side. Comparing tiers should answer three questions: Can I analyze a wallet? Can I take its rule set away? Can my team work together? Give each plan a clear action and preserve the selection through signup or hosted checkout when available.
2. **Demo and member workspace.** Demo opens a curated sample directory. Members can enter a supported venue and wallet address or open a saved wallet. Show available coverage, last analysis time and status. Handle unsupported venues, malformed addresses, insufficient history, work in progress and failed analyses honestly. In a fixture-only build, accept the supplied sample aliases and explain the available coverage for other inputs.
3. **Wallet analysis.** Present market selection, trading side, entry timing, price, size, inventory and exit behavior when evidenced. Every inferred rule opens the relevant records, eligible window count, strongest competing explanation and held-out result if available. Show coverage dates, gaps, trading fees and unresolved inventory wherever they affect a conclusion.
4. **Strategy playbook.** Put a plain-English entry and exit at the top. Then show eligible markets, inputs, entry conditions, order type and price, position sizing, risk limits, exits, cancellation, invalidation and when to skip. Give each rule its status and evidence. Distinguish observed behavior, inferred rules and unknowns. Show whether a rule generalized on later data separately from how well it fit the original trades. Distinguish selling to exit from holding to settlement. If an exit trigger or bankroll-based size cannot be established, say what was observable. Label subscriber risk overrides separately from the reconstructed trader rules. An unknown exit prevents a “complete playbook” label.
5. **Independent paper replay and export.** Evaluate the rules against market information available at decision time, using a frozen rule version, later windows and a simple baseline where available. The signal must be computable using the exported inputs, without a subsequent trade from the source wallet. Show entry triggers, skipped opportunities, exits and assumptions. A real performance panel requires supported results and stated costs. Give Pro members a useful export in plain English and/or structured JSON, with version, units, parameters, data requirements, lineage, limitations and replay status.
6. **Account and subscription.** Include sign-in, plan review, billing management, upgrade and cancellation paths in the production design. Separate a selected plan from an active entitlement. For preview mode, make it clear when someone is exploring sample features. Keep all public-plan CTAs actionable without inventing checkout success.

## Two samples the first build must handle

**A. A complete illustrative playbook.** Use a conspicuously labeled synthetic example so visitors can inspect what the paid deliverable looks like. A simple fixture is “Threshold entry.” Allow one YES entry attempt per market at the first eligible quote when the ask is at most 40¢, the spread is at most 2¢, and at least 120 seconds remain. Size is one share at the displayed ask, with an unfilled limit order expiring after five seconds. After a fill, exit at the available bid when it first reaches 45¢, falls to 35¢, or the contract reaches 30 seconds remaining. Skip missing quotes and quotes more than two seconds old. Require at least one share at the executable side for the illustrative fill. A stale exit quote keeps the position open until a fresh executable bid appears. After close use an observed settlement when available, or mark the outcome unresolved. Expiry without a fill consumes the one attempt. The sample walkthrough can assume immediate fills at quoted size and should state that assumption. Export the same rules and units shown on screen. Identify the source as an illustrative fixture and show performance as unevaluated. For the walkthrough, fresh quotes alone should be enough to explain one skipped entry, one qualifying entry and one exit after an assumed paper fill.

**B. A real wallet with a partial reconstruction.** A checked-in inspection of `0xf9b7…a37c` contains 30 mapped maker fills and zero qualified placements in its 25 Nov 2026, 18:00–18:15 UTC sample. A signed buy for 60 shares at 7¢ is linked to a public print of 934.2 aggregate shares. Two anonymous depth additions also match the 60-share size. The records support the wallet trade and the two venue events. Ownership of either addition remains unresolved. Show the wallet analytics and the reason no strategy was emitted. A subscriber can inspect that finding without being offered a runnable inferred strategy for the case. [Trade inspection](https://github.com/derekduenas/doppel/blob/fea2ede/evidence/2026-11-27-wallet-inspection/first-trade.json) · [Wallet fit results](https://github.com/derekduenas/doppel/blob/fea2ede/evidence/2026-11-27-wallet-inspection/consumer-first15.json)

Use the same templates for both examples. A new strategy family should arrive as a new research record. The navigation, pricing and positioning should continue to work unchanged.

## Implementation path

**1 · Isolate the subscriber product.** At the reviewed `main` revision `fea2ede`, `derekduenas/doppel` had static documentation under `docs/site/` and an offline Python-generated operator desk under `desk/` and `src/doppel/desk/`. Read the current `CLAUDE.md` and inspect the checkout for a newer customer app first. Reuse it if one exists. Otherwise create an isolated web app such as `apps/web/`. A TypeScript app with server-rendered pages and native CSS is a reasonable default. Keep the public storefront, member workspace and operator desk distinct. The operator artifact embeds its full `desk.json`; keep that artifact and raw research input outside public assets. [Reviewed repo](https://github.com/derekduenas/doppel/tree/fea2ede)

**2 · Deliver one working path.** Build home → plans or demo → wallet analysis → playbook → downloadable rules. Give the sample programmatic fields for wallet, venue, family, version, coverage, evidence references, rule statuses, reconstruction status and replay status. Drive the cards, detail view and export from the same record. Store demo data separately from private member records. A user-facing conditional trigger must specify its required observable inputs. Wallet fills can be research evidence; future fills from the target cannot be a runtime input to the independent strategy.

**3 · Connect member services.** Use configured identity and billing providers. Map provider price IDs to server-owned features such as wallet analytics, playbook access, replay, export and team collaboration. Enforce access on reads, jobs, exports and team membership; send only allowed fields to the client. Treat checkout return as a navigation event. Grant or revoke paid access from verified subscription state and handle repeated or delayed notifications. Respect the provider’s effective date for scheduled cancellations and downgrades. Use test mode for integration. Keep unconfigured purchase actions in clearly labeled preview mode. Publicly deployable fixtures must contain only approved public examples.

## Acceptance and handoff

- A new visitor can explain what a subscription buys, compare all three plans, open a demo and download the public synthetic playbook in under a minute.
- On the complete sample, give a fresh market snapshot to a reviewer. The rule sheet alone lets them determine whether to enter, how much, and under what conditions to exit. The UI and export agree, the reviewer can tell the record is synthetic, and no subsequent wallet fill is needed.
- On the partial case, the page explains why a signed fill supports analytics while unresolved placement attribution limits reconstruction. Missing P&L or a missing rule displays as unavailable.
- Demonstrate anonymous, Explorer, Pro and Team views. Check a direct request for a Pro export from an Explorer account and a cross-workspace read with two different teams. Client-side visibility must match actual server permissions when membership is connected.
- Check 1440×900 and 390×844, keyboard navigation, focus, browser Back, legible tables, reduced motion and download behavior. Run the web app’s build and relevant tests. Keep the repo’s existing desk checks passing.
- Return the local run command, changed paths, screenshots of the homepage, plans and playbook, tested flows, and any production dependency still awaiting credentials, pricing or research data. Leave live billing, production deployment and trading execution outside the design-preview run.
