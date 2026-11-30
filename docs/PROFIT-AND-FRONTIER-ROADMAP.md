# DOPPEL · Profit-Machine & Frontier-Intelligence Roadmap

> Status 2026-11-30: ideas, not commitments. Nothing here is preregistered, and no item may change an
> acceptance rule without a preregistration. See `docs/V4-SYSTEMS-AUDIT-20261130.md`.

Saved from the 2026-11-29 layer-by-layer code audit. This document captures the post-freeze architecture upgrades needed to turn DOPPEL from a rigorous research lab into a **world-class, self-evolving, frontier-intelligent trading system**.

---

## Part 1 — Turning DOPPEL Into a World-Class Profit Machine

### 1. Pivot Primary Alpha From Exact Rule Cloning to Latent Fair-Value & Meta-Oracle Extraction
- **Why:** Fast makers have ~99.7% unfilled quotes invisible on public tape; cloning private constraints (bankroll caps, off-venue hedges, manual pauses) adds noise.
- **Build:**
  - Make `lab/inversion.py` (revealed-preference fair value) the primary extraction engine: recover each persistent wallet's implied probability $p_w(S) = \sigma(\text{fair}_{v1} + g(\text{lead}, \text{basis}, \text{book}, \text{tte}))$.
  - Combine top orthogonal persistent wallets into a **skill-weighted meta-oracle** (weighted by rolling out-of-sample Brier/log-loss skill) and feed it into our own optimal US-venue execution engine.

### 2. Rust Maker-First Execution & Queue-Priority Engine
- **Why:** After the Dec 31 PM US API taker rebate ends, paying taker fees on marginal edge is fatal. Latency, queue priority, and adverse-selection avoidance are the entire margin.
- **Build:**
  - Move the live hot path (L2 book, BRTI/perps lead-lag, fair-value pricing, OMS, `riskd`) into Rust (`crates/`).
  - **Maker-first, taker-when-urgent:** Quote passively at 0% fee when edge is moderate; cross the spread only when edge exceeds `fee + adverse_selection_buffer`.
  - **Cancel-on-toxic-lead:** Auto-cancel resting US quotes within <10 ms when US-lawful perps (Coinbase Derivatives / Kalshi BTCPERP) or Kalshi/PM-Intl lead moves against our quote.

### 3. Dedicated Structural & Cross-Venue Arbitrage Lane
- **Build:**
  - **PM US ↔ Kalshi basis & resolution-rule arb** (exploiting the measured ~80 ms Kalshi lead and cross-venue spread dislocations).
  - **Final-minute BRTI ("Asian") settlement mispricing:** Trade retail lag against shrinking variance in the final 60s of BRTI-settled windows.

### 4. Automated Capital Ladder & Continuous Promote/Demote Loop
- **Build:**
  - Lifecycle: `DISCOVER -> SHADOW ($0) -> CANARY ($50/window) -> SCALED -> FULL -> DEMOTE/RE-ABSORB`.
  - Automated promotion via `lab/promotion.py` (DSR + PBO < 0.15 + e-value) and automated demotion via `paper/watchdog.py` (Page–Hinkley on post-fee markout + rolling Brier skill decay).
  - **Portfolio-level netting & orthogonality:** Enforce pairwise return correlation $\rho < 0.30$ across active genomes; net opposing orders internally before hitting the exchange; size with uncertainty-scaled fractional Kelly.

### 5. Separate Production Recording From Research Compute
- Keep Apex for production recording and paper. **Not planned (owner, 2026-11-30): no AWS, no Modal, no other burst or paid compute.** Heavy jobs run on Apex at low priority or on free GitHub Actions.

### 6. Close the Feedback Loop With Our Own Decision Journals
- Feed our own hash-chained `paper/runtime.py` decision journals (100% ground-truth posts, cancels, skips, fills) back into `orderreplay.py` to calibrate fill/queue models to <1% error.

---

## Part 2 — Making DOPPEL a Frontier Intelligent System

To move beyond static rule fitting into **frontier autonomous intelligence** (while preserving every anti-overfitting and cryptographic guardrail):

1. **Online Bayesian / Contextual-Bandit Meta-Controller (Regime-Aware Capital Allocation)**
   - Maintain a live posterior over *which* wallets/genomes are currently in-regime across market states (volatility, liquidity, time-to-expiry, cross-venue basis).
   - Continuously reweight the meta-oracle and capital allocation in real time using discounted Thompson Sampling / EXP3 with hard e-value safety floors, rather than waiting for slow binary demotions.

2. **Neural Posterior Estimation (Amortized SBI) + Causal Representation Learning**
   - Upgrade `lab/simulator.py` from rejection ABC to **amortized Neural Posterior Estimation (`sbi`)** trained on millions of synthetic Rust-simulated trajectories. Once trained, inferring a new wallet's strategy posterior takes milliseconds instead of hours.
   - Learn shared latent embeddings of trader behavior (e.g., toxicity sensitivity, inventory aversion, lead-lag horizon) to cluster **operator families** across multiple wallets automatically.

3. **Autonomous Hypothesis-Generation & Self-Testing Research Loop (Bounded by Preregistration)**
   - An autonomous research agent continuously monitors the live cohort, identifies newly persistent wallets or decaying edges, proposes new feature/mechanism hypotheses, **automatically preregisters** them in `registry/genomes.jsonl`, runs the Layer 5 answer-key + PBO/DSR gauntlet, and promotes only cryptographic survivors to Shadow.
   - Zero human bottleneck in discovery; 100% human/cryptographic gate (`riskd`) on live capital.

4. **Adversarial & Game-Theoretic Self-Play (Crowding & Impact Awareness)**
   - Model the market as a multi-agent game: simulate what happens when DOPPEL + the source wallet + rival bots compete for the same US-venue queue depth.
   - Detect when our own footprint or rival crowding is eroding a wallet's edge (via `fidelity up + P&L down` in the watchdog matrix) and automatically shift from aggressive taking to passive liquidity provision or exit the niche.

5. **Real-Time Multi-Modal Microstructure Foundation Model (Order-Flow + Cross-Venue Lead)**
   - Train a compact, low-latency sequence model (e.g., quantized causal Transformer / State-Space Model running in Rust via ONNX/burn) over synchronized L2 order books + BRTI + US perps + Kalshi ticks to predict **short-horizon adverse selection (2s/10s markout)**—acting as a universal **toxicity shield** that vetoes bad fills for every genome in the book.
