//! Sub-millisecond Rust OMS & `riskd` Safety Primitives.
//!
//! - [`TokenBucket`]: zero-alloc rate-limit governor with a hard-reserved cancel budget so
//!   emergency cancels can never be starved by new-order placement.
//! - [`SeqGuard`]: WebSocket sequence-gap detector emitting immediate `CancelAll`.
//! - [`ReconcileGuard`]: 5-second venue position/cash reconciliation latch (permanent `Killed` on
//!   drift > 1 contract, cash drift > $1 against the balance seen at the first reconcile, or a missed
//!   reconciliation heartbeat). The latch lives in memory; the runtime also writes a kill file so a
//!   restart cannot clear it.
//! - [`velocity_score_bps_per_min`]: return-per-dollar-minute capital-velocity ranker.

#[derive(Clone, Copy, Debug)]
pub struct TokenBucket {
    capacity: f64,
    cancel_reserve: f64,
    tokens: f64,
    refill_per_ns: f64,
    last_ns: i64,
}

impl TokenBucket {
    /// Create a token bucket with `rate_per_sec` refill, `burst` max tokens, and `cancel_reserve`
    /// tokens strictly reserved for cancels (new orders cannot consume below `cancel_reserve`).
    pub fn new(rate_per_sec: f64, burst: f64, cancel_reserve: f64, start_ns: i64) -> Self {
        let cap = burst.max(cancel_reserve).max(1.0);
        Self {
            capacity: cap,
            cancel_reserve: cancel_reserve.clamp(0.0, cap),
            tokens: cap,
            refill_per_ns: rate_per_sec.max(0.0) / 1e9,
            last_ns: start_ns,
        }
    }

    #[inline]
    fn refill(&mut self, now_ns: i64) {
        if now_ns > self.last_ns {
            let dt = (now_ns - self.last_ns) as f64;
            self.tokens = (self.tokens + dt * self.refill_per_ns).min(self.capacity);
            self.last_ns = now_ns;
        }
    }

    /// Consume 1 token for a new order (respects `cancel_reserve`).
    #[inline]
    pub fn allow_new_order(&mut self, now_ns: i64) -> bool {
        self.allow_orders(1, now_ns)
    }

    /// Consume `n` tokens at once for `n` new-order requests, or none if they do not all fit above the
    /// cancel reserve. Every wire request costs one token.
    #[inline]
    pub fn allow_orders(&mut self, n: u32, now_ns: i64) -> bool {
        self.refill(now_ns);
        let need = f64::from(n);
        if self.tokens - need >= self.cancel_reserve {
            self.tokens -= need;
            true
        } else {
            false
        }
    }

    /// Consume 1 token for a cancel (can draw down into `cancel_reserve`).
    #[inline]
    pub fn allow_cancel(&mut self, now_ns: i64) -> bool {
        self.refill(now_ns);
        if self.tokens >= 1.0 {
            self.tokens -= 1.0;
            true
        } else {
            false
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SeqAction {
    Ok,
    Duplicate,
    GapCancelAll {
        expected: u64,
        got: u64,
    },
    /// The sequence went backwards: the feed reconnected and restarted its numbering. Everything
    /// resting must be cancelled and the book rebuilt from the new connection.
    ResetCancelAll {
        last: u64,
        got: u64,
    },
}

/// Detects dropped WebSocket sequence frames and triggers instant `CancelAll`.
#[derive(Clone, Copy, Debug, Default)]
pub struct SeqGuard {
    last_seq: Option<u64>,
}

impl SeqGuard {
    #[inline]
    pub fn observe(&mut self, seq: u64) -> SeqAction {
        match self.last_seq {
            None => {
                self.last_seq = Some(seq);
                SeqAction::Ok
            }
            Some(prev) if prev.checked_add(1) == Some(seq) => {
                self.last_seq = Some(seq);
                SeqAction::Ok
            }
            Some(prev) if seq == prev => SeqAction::Duplicate,
            Some(prev) if seq < prev => {
                self.last_seq = Some(seq);
                SeqAction::ResetCancelAll { last: prev, got: seq }
            }
            Some(prev) => {
                self.last_seq = Some(seq);
                SeqAction::GapCancelAll { expected: prev.saturating_add(1), got: seq }
            }
        }
    }

    #[inline]
    pub fn reset(&mut self) {
        self.last_seq = None;
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum RiskLatch {
    Armed,
    KilledPositionDrift,
    KilledCashDrift,
    KilledReconcileTimeout,
    /// Repeated order-request failures: the runtime cannot tell what is resting at the venue.
    KilledTransport,
    /// Operator kill file or signal.
    KilledOperator,
}

/// 5-second live venue reconciliation guard (`riskd` hard latch).
#[derive(Clone, Copy, Debug)]
pub struct ReconcileGuard {
    pub max_pos_drift: f64,
    pub max_cash_drift_usd: f64,
    pub max_interval_ns: i64,
    /// When true (rolling multi-window / multi-stream mode), unexpected positive cash inflows
    /// (e.g. prior-window settlement payouts or deposits) ratchet `cash_offset_usd` upward instead of
    /// latching `KilledCashDrift`, while locking in the higher floor against any subsequent shortfall.
    pub allow_positive_cash_inflow: bool,
    last_ok_ns: i64,
    latch: RiskLatch,
    /// venue cash minus internal cash at the first successful reconcile: internal cash starts at 0,
    /// the venue balance does not.
    cash_offset_usd: Option<f64>,
}

impl ReconcileGuard {
    pub fn new(start_ns: i64) -> Self {
        Self {
            max_pos_drift: 1.0,
            max_cash_drift_usd: 1.0,
            max_interval_ns: 5_000_000_000, // 5 s
            allow_positive_cash_inflow: false,
            last_ok_ns: start_ns,
            latch: RiskLatch::Armed,
            cash_offset_usd: None,
        }
    }

    #[inline]
    pub fn status(&self) -> RiskLatch {
        self.latch
    }

    #[inline]
    pub fn has_baseline(&self) -> bool {
        self.cash_offset_usd.is_some()
    }

    #[inline]
    pub fn check_heartbeat(&mut self, now_ns: i64) -> RiskLatch {
        if self.latch != RiskLatch::Armed {
            return self.latch;
        }
        if now_ns - self.last_ok_ns > self.max_interval_ns {
            self.latch = RiskLatch::KilledReconcileTimeout;
        }
        self.latch
    }

    /// Latch a kill from outside the reconciliation (operator, transport failure). Permanent.
    #[inline]
    pub fn kill(&mut self, latch: RiskLatch) -> RiskLatch {
        if self.latch == RiskLatch::Armed && latch != RiskLatch::Armed {
            self.latch = latch;
        }
        self.latch
    }

    /// Compare internal inventory/cash against live venue snapshot; permanently latches on drift.
    #[inline]
    pub fn reconcile(&mut self, now_ns: i64, internal_pos: f64, venue_pos: f64, internal_cash_usd: f64, venue_cash_usd: f64) -> RiskLatch {
        self.reconcile_with_rebate_headroom(now_ns, internal_pos, venue_pos, internal_cash_usd, venue_cash_usd, 0.0)
    }

    /// Reconcile allowing positive-only headroom for inline venue taker rebates (`>= 0`), while keeping
    /// the strict `-max_cash_drift_usd` hard latch on any unexpected cash shortfall.
    #[inline]
    pub fn reconcile_with_rebate_headroom(
        &mut self,
        now_ns: i64,
        internal_pos: f64,
        venue_pos: f64,
        internal_cash_usd: f64,
        venue_cash_usd: f64,
        positive_rebate_headroom_usd: f64,
    ) -> RiskLatch {
        if self.latch != RiskLatch::Armed {
            return self.latch;
        }
        if !internal_pos.is_finite() || !venue_pos.is_finite() || (internal_pos - venue_pos).abs() > self.max_pos_drift {
            self.latch = RiskLatch::KilledPositionDrift;
            return self.latch;
        }
        if !internal_cash_usd.is_finite() || !venue_cash_usd.is_finite() || !positive_rebate_headroom_usd.is_finite() {
            self.latch = RiskLatch::KilledCashDrift;
            return self.latch;
        }
        let offset = *self.cash_offset_usd.get_or_insert(venue_cash_usd - internal_cash_usd);
        let diff = venue_cash_usd - (internal_cash_usd + offset);
        let pos_allow = self.max_cash_drift_usd + positive_rebate_headroom_usd.max(0.0);
        if diff < -self.max_cash_drift_usd {
            self.latch = RiskLatch::KilledCashDrift;
            return self.latch;
        }
        if diff > pos_allow {
            if self.allow_positive_cash_inflow {
                if let Some(off) = self.cash_offset_usd.as_mut() {
                    *off += diff - pos_allow;
                }
            } else {
                self.latch = RiskLatch::KilledCashDrift;
                return self.latch;
            }
        }
        self.last_ok_ns = now_ns;
        self.latch
    }
}

/// Return-per-dollar-minute capital-velocity score in basis points per minute.
/// Ranks opportunities by expected net edge divided by locked collateral * lockup duration.
#[inline]
pub fn velocity_score_bps_per_min(expected_net_edge_c: f64, locked_collateral_c: f64, tte_s: f64) -> f64 {
    if !expected_net_edge_c.is_finite()
        || !locked_collateral_c.is_finite()
        || !tte_s.is_finite()
        || locked_collateral_c <= 0.0
        || tte_s <= 0.0
    {
        return 0.0;
    }
    let minutes = (tte_s / 60.0).max(1.0 / 60.0);
    let return_bps = 10_000.0 * (expected_net_edge_c / locked_collateral_c);
    return_bps / minutes
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::engines::{eval_maker_quote, eval_s6_arb, eval_taker_snipe, BookTop, MakerConfig, Side, TakerConfig};
    use crate::fair_spine::{evaluate_spine, pmus_taker_fee_cents, FairSpineConfig, SpineInput, REBATE_CUTOFF_NS};
    use crate::toxicity::{FlowRegime, ToxicityConfig, ToxicityShield};
    use std::time::Instant;

    #[test]
    fn spine_quarantines_final_60s_basis_divergence() {
        let cfg = FairSpineConfig::default();
        let inp = SpineInput {
            brti_fair_up: 0.50,
            delta_meta_logit: 1.0,
            delta_kalshi_logit: 0.0,
            delta_perp_logit: 0.0,
            tte_s: 45.0,
            oracle_basis_abs_c: 0.8,
        };
        let out = evaluate_spine(&cfg, &inp);
        assert!(out.quarantined_meta);
        assert!((out.p_star_up - 0.50).abs() < 1e-9);
    }

    #[test]
    fn taker_fee_switches_at_dec31_rebate_cutoff() {
        let pre = pmus_taker_fee_cents(0.50, 100.0, REBATE_CUTOFF_NS);
        let post = pmus_taker_fee_cents(0.50, 100.0, REBATE_CUTOFF_NS + 1);
        assert!(pre < 0.60, "expected rebated fee ~0.52c, got {pre}");
        assert!(post > 1.70, "expected base fee ~1.74c, got {post}");
    }

    #[test]
    fn toxicity_shield_vetoes_lead_jump_and_recognizes_donor_surplus() {
        let mut shield = ToxicityShield::new(ToxicityConfig::default());
        assert_eq!(shield.regime(1_000), FlowRegime::Normal);
        shield.on_trade(2_000, 50.0, true, true);
        assert_eq!(shield.regime(3_000), FlowRegime::DonorSurplus);

        assert!(!shield.on_lead_tick(4_000, 50.0));
        assert!(shield.on_lead_tick(5_000, 51.5)); // 1.5c jump >= 1.25c -> instant CancelAll
        assert_eq!(shield.regime(6_000), FlowRegime::ToxicVeto);
    }

    #[test]
    fn engines_a_b_c_produce_expected_intents() {
        let book = BookTop { best_bid_c: 48.0, best_ask_c: 50.0, bid_size: 100.0, ask_size: 100.0 };
        // Engine B: 53c fair vs 50c ask with rebated fee (~0.52c) -> fires BuyUp IOC.
        let snipe = eval_taker_snipe(&TakerConfig::default(), 0.53, &book, 0.0, REBATE_CUTOFF_NS).expect("should snipe");
        assert_eq!(snipe.side, Side::BuyUp);
        assert!(snipe.net_edge_c > 2.0);

        // Engine A: ToxicVeto returns None; Normal posts >=2c edge with LR score.
        assert!(eval_maker_quote(&MakerConfig::default(), 0.50, &book, 0.0, FlowRegime::ToxicVeto).is_none());
        let q = eval_maker_quote(&MakerConfig::default(), 0.50, &book, 0.0, FlowRegime::Normal).expect("should quote");
        assert_eq!(q.bid_c, Some(48.0));
        assert_eq!(q.ask_c, Some(52.0));
        assert!(q.lr_score_bid > 0.0);

        // Engine C (S6): PM US bid 48c + Kalshi Down ask 48c + ~1.75c Kalshi fee -> >2c riskless lock!
        let arb = eval_s6_arb(&book, 52.0, 48.0, 100.0, 1.0).expect("should lock S6 arb");
        assert_eq!(arb.pmus_maker_side, Side::BuyUp);
        assert!(arb.locked_profit_c > 2.0);
    }

    #[test]
    fn oms_token_bucket_reserves_cancel_budget_and_riskd_latches_on_drift() {
        let mut tb = TokenBucket::new(10.0, 5.0, 2.0, 0);
        // Only 3 new orders allowed; 2 tokens remain strictly reserved for cancels.
        assert!(tb.allow_new_order(0));
        assert!(tb.allow_new_order(0));
        assert!(tb.allow_new_order(0));
        assert!(!tb.allow_new_order(0));
        assert!(tb.allow_cancel(0));
        assert!(tb.allow_cancel(0));

        let mut seq = SeqGuard::default();
        assert_eq!(seq.observe(10), SeqAction::Ok);
        assert_eq!(seq.observe(11), SeqAction::Ok);
        assert_eq!(seq.observe(13), SeqAction::GapCancelAll { expected: 12, got: 13 });

        let mut rec = ReconcileGuard::new(0);
        assert_eq!(rec.reconcile(1_000, 10.0, 10.0, 500.0, 500.0), RiskLatch::Armed);
        assert_eq!(rec.reconcile(2_000, 10.0, 12.0, 500.0, 500.0), RiskLatch::KilledPositionDrift);
        // Permanent latch even if later snapshot matches.
        assert_eq!(rec.reconcile(3_000, 10.0, 10.0, 500.0, 500.0), RiskLatch::KilledPositionDrift);

        // Shorter TTE window yields higher capital velocity for equal edge/collateral.
        assert!(velocity_score_bps_per_min(2.0, 50.0, 300.0) > velocity_score_bps_per_min(2.0, 50.0, 900.0));
    }

    #[test]
    fn hot_path_tick_to_decision_runs() {
        let cfg = FairSpineConfig::default();
        let mcfg = MakerConfig::default();
        let mut shield = ToxicityShield::new(ToxicityConfig::default());
        let book = BookTop { best_bid_c: 48.0, best_ask_c: 50.0, bid_size: 100.0, ask_size: 100.0 };
        let iters = 100_000usize;
        let t0 = Instant::now();
        let mut acc = 0.0f64;
        for i in 0..iters {
            let ts = i as i64 * 1_000_000;
            shield.on_lead_tick(ts, 50.0 + (i % 3) as f64 * 0.1);
            let out = evaluate_spine(
                &cfg,
                &SpineInput {
                    brti_fair_up: 0.50,
                    delta_meta_logit: 0.1,
                    delta_kalshi_logit: 0.05,
                    delta_perp_logit: 0.02,
                    tte_s: 120.0,
                    oracle_basis_abs_c: 0.1,
                },
            );
            if let Some(q) = eval_maker_quote(&mcfg, out.p_star_up, &book, 0.0, shield.regime(ts)) {
                acc += q.lr_score_bid;
            }
        }
        let elapsed_ns = t0.elapsed().as_nanos() as f64 / iters as f64;
        assert!(acc >= 0.0);
        // Must comfortably beat 50 microseconds (50,000 ns) per full tick-to-decision cycle.
        // Timing is reported, not asserted: a wall-clock bound fails on a loaded CI runner (audit M8).
        eprintln!("hot path: {elapsed_ns:.1} ns/tick");
    }
}
