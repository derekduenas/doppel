//! Unified Event-Driven Sub-Microsecond Execution State Machine (`ExecutionCore`).
//!
//! Shared identically across Twin v2 replay, NPE simulation, Shadow, and Live OMS so
//! research and production execute the exact same zero-allocation Rust hot path.

use crate::engines::{
    eval_maker_quote, eval_s6_arb, eval_taker_snipe, BookTop, MakerConfig, MakerQuoteIntent, S6ArbIntent, TakerConfig, TakerOrderIntent,
};
use crate::fair_spine::{evaluate_spine, FairSpineConfig, SpineInput};
use crate::oms::{ReconcileGuard, RiskLatch, SeqAction, SeqGuard, TokenBucket};
use crate::toxicity::{FlowRegime, ToxicityConfig, ToxicityShield};

#[derive(Clone, Copy, Debug)]
pub struct CoreConfig {
    pub spine: FairSpineConfig,
    pub toxicity: ToxicityConfig,
    pub taker: TakerConfig,
    pub maker: MakerConfig,
    pub enable_taker_b: bool,
    pub enable_maker_a: bool,
    pub enable_arb_c: bool,
    pub arb_qty: f64,
    pub arb_min_lock_c: f64,
    pub rate_per_sec: f64,
    pub burst: f64,
    pub cancel_reserve: f64,
}

impl Default for CoreConfig {
    fn default() -> Self {
        Self {
            spine: FairSpineConfig::default(),
            toxicity: ToxicityConfig::default(),
            taker: TakerConfig::default(),
            maker: MakerConfig::default(),
            enable_taker_b: true,
            enable_maker_a: true,
            enable_arb_c: true,
            arb_qty: 25.0,
            arb_min_lock_c: 1.0,
            rate_per_sec: 20.0,
            burst: 20.0,
            cancel_reserve: 6.0,
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub enum MarketEvent {
    PmusBook { ts_ns: i64, seq: u64, book: BookTop },
    KalshiBook { ts_ns: i64, up_ask_c: f64, down_ask_c: f64, mid_up_c: f64 },
    PublicTrade { ts_ns: i64, qty: f64, is_buy_up: bool, is_donor: bool },
    FairTick { ts_ns: i64, spine: SpineInput },
    ReconcileSnapshot { ts_ns: i64, venue_pos: f64, venue_cash_usd: f64 },
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum CoreAction {
    None,
    CancelAll { reason: &'static str },
    PlaceTaker(TakerOrderIntent),
    PlaceMaker(MakerQuoteIntent),
    PlaceS6Arb(S6ArbIntent),
    EmergencyKill { latch: RiskLatch },
}

pub struct ExecutionCore {
    cfg: CoreConfig,
    shield: ToxicityShield,
    tb: TokenBucket,
    seq: SeqGuard,
    reconcile: ReconcileGuard,
    pmus_book: Option<BookTop>,
    kalshi_up_ask_c: Option<f64>,
    kalshi_down_ask_c: Option<f64>,
    pub internal_pos: f64,
    pub internal_cash_usd: f64,
}

impl ExecutionCore {
    pub fn new(cfg: CoreConfig, start_ns: i64) -> Self {
        Self {
            shield: ToxicityShield::new(cfg.toxicity),
            tb: TokenBucket::new(cfg.rate_per_sec, cfg.burst, cfg.cancel_reserve, start_ns),
            seq: SeqGuard::default(),
            reconcile: ReconcileGuard::new(start_ns),
            pmus_book: None,
            kalshi_up_ask_c: None,
            kalshi_down_ask_c: None,
            internal_pos: 0.0,
            internal_cash_usd: 0.0,
            cfg,
        }
    }

    pub fn risk_latch(&self) -> RiskLatch {
        self.reconcile.status()
    }

    /// Check the 5-second reconciliation heartbeat without invoking any trading engines.
    #[inline]
    pub fn check_reconcile_heartbeat(&mut self, now_ns: i64) -> CoreAction {
        let hb = self.reconcile.check_heartbeat(now_ns);
        if hb != RiskLatch::Armed {
            let _ = self.tb.allow_cancel(now_ns);
            CoreAction::EmergencyKill { latch: hb }
        } else {
            CoreAction::None
        }
    }

    #[inline]
    pub fn on_event(&mut self, ev: MarketEvent) -> CoreAction {
        if self.reconcile.status() != RiskLatch::Armed {
            return CoreAction::EmergencyKill { latch: self.reconcile.status() };
        }

        match ev {
            MarketEvent::ReconcileSnapshot { ts_ns, venue_pos, venue_cash_usd } => {
                let status = self.reconcile.reconcile(ts_ns, self.internal_pos, venue_pos, self.internal_cash_usd, venue_cash_usd);
                if status != RiskLatch::Armed {
                    let _ = self.tb.allow_cancel(ts_ns);
                    return CoreAction::EmergencyKill { latch: status };
                }
                CoreAction::None
            }
            MarketEvent::PmusBook { ts_ns, seq, book } => {
                if let SeqAction::GapCancelAll { .. } = self.seq.observe(seq) {
                    let _ = self.tb.allow_cancel(ts_ns);
                    self.pmus_book = Some(book);
                    return CoreAction::CancelAll { reason: "pmus_ws_sequence_gap" };
                }
                self.pmus_book = Some(book);
                CoreAction::None
            }
            MarketEvent::KalshiBook { ts_ns, up_ask_c, down_ask_c, mid_up_c } => {
                self.kalshi_up_ask_c = Some(up_ask_c);
                self.kalshi_down_ask_c = Some(down_ask_c);
                if self.shield.on_lead_tick(ts_ns, mid_up_c) {
                    let _ = self.tb.allow_cancel(ts_ns);
                    return CoreAction::CancelAll { reason: "kalshi_lead_toxic_jump" };
                }
                CoreAction::None
            }
            MarketEvent::PublicTrade { ts_ns, qty, is_buy_up, is_donor } => {
                self.shield.on_trade(ts_ns, qty, is_buy_up, is_donor);
                if self.shield.regime(ts_ns) == FlowRegime::ToxicVeto {
                    let _ = self.tb.allow_cancel(ts_ns);
                    return CoreAction::CancelAll { reason: "vpin_toxicity_veto" };
                }
                CoreAction::None
            }
            MarketEvent::FairTick { ts_ns, spine } => {
                let hb = self.reconcile.check_heartbeat(ts_ns);
                if hb != RiskLatch::Armed {
                    let _ = self.tb.allow_cancel(ts_ns);
                    return CoreAction::EmergencyKill { latch: hb };
                }
                let Some(book) = self.pmus_book else {
                    return CoreAction::None;
                };
                let regime = self.shield.regime(ts_ns);
                let out = evaluate_spine(&self.cfg.spine, &spine);

                // Priority 1: Engine B (urgent IOC taker snipe when edge beats fee + buffer).
                if self.cfg.enable_taker_b {
                    if let Some(intent) = eval_taker_snipe(&self.cfg.taker, out.p_star_up, &book, self.internal_pos, ts_ns) {
                        if self.tb.allow_new_order(ts_ns) {
                            return CoreAction::PlaceTaker(intent);
                        }
                    }
                }

                // Priority 2: Engine C (S6 inverted cross-venue locked-pair arb).
                if self.cfg.enable_arb_c && regime != FlowRegime::ToxicVeto {
                    if let (Some(k_up), Some(k_dn)) = (self.kalshi_up_ask_c, self.kalshi_down_ask_c) {
                        if let Some(arb) = eval_s6_arb(&book, k_up, k_dn, self.cfg.arb_qty, self.cfg.arb_min_lock_c) {
                            if self.tb.allow_new_order(ts_ns) {
                                return CoreAction::PlaceS6Arb(arb);
                            }
                        }
                    }
                }

                // Priority 3: Engine A (selective >= 2c passive maker + Liquidity Rewards).
                if self.cfg.enable_maker_a {
                    if regime == FlowRegime::ToxicVeto {
                        let _ = self.tb.allow_cancel(ts_ns);
                        return CoreAction::CancelAll { reason: "maker_toxic_regime" };
                    }
                    if let Some(quote) = eval_maker_quote(&self.cfg.maker, out.p_star_up, &book, self.internal_pos, regime) {
                        if self.tb.allow_new_order(ts_ns) {
                            return CoreAction::PlaceMaker(quote);
                        }
                    }
                }

                CoreAction::None
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::fair_spine::REBATE_CUTOFF_NS;

    #[test]
    fn chaos_outage_drill_cancels_on_seq_gap_and_kills_on_drift() {
        let t0 = REBATE_CUTOFF_NS - 10_000_000_000;
        let mut core = ExecutionCore::new(CoreConfig::default(), t0);
        let book = BookTop { best_bid_c: 48.0, best_ask_c: 50.0, bid_size: 100.0, ask_size: 100.0 };

        // Normal book sequence 1 -> 2.
        assert_eq!(core.on_event(MarketEvent::PmusBook { ts_ns: t0 + 100, seq: 1, book }), CoreAction::None);
        // Dropped frame 2 -> seq 3 triggers instant CancelAll!
        assert_eq!(
            core.on_event(MarketEvent::PmusBook { ts_ns: t0 + 200, seq: 3, book }),
            CoreAction::CancelAll { reason: "pmus_ws_sequence_gap" }
        );

        // Kalshi lead jump >= 1.25c triggers instant CancelAll!
        assert_eq!(
            core.on_event(MarketEvent::KalshiBook { ts_ns: t0 + 300, up_ask_c: 51.0, down_ask_c: 51.0, mid_up_c: 50.0 }),
            CoreAction::None
        );
        assert_eq!(
            core.on_event(MarketEvent::KalshiBook { ts_ns: t0 + 350, up_ask_c: 53.0, down_ask_c: 49.0, mid_up_c: 52.0 }),
            CoreAction::CancelAll { reason: "kalshi_lead_toxic_jump" }
        );

        // Venue position drift of 2 contracts triggers permanent EmergencyKill latch!
        assert_eq!(
            core.on_event(MarketEvent::ReconcileSnapshot { ts_ns: t0 + 1_000_000_000, venue_pos: 2.0, venue_cash_usd: 0.0 }),
            CoreAction::EmergencyKill { latch: RiskLatch::KilledPositionDrift }
        );
        // Any subsequent fair tick stays permanently killed.
        assert_eq!(
            core.on_event(MarketEvent::FairTick {
                ts_ns: t0 + 2_000_000_000,
                spine: SpineInput {
                    brti_fair_up: 0.55,
                    delta_meta_logit: 0.0,
                    delta_kalshi_logit: 0.0,
                    delta_perp_logit: 0.0,
                    tte_s: 120.0,
                    oracle_basis_abs_c: 0.0,
                },
            }),
            CoreAction::EmergencyKill { latch: RiskLatch::KilledPositionDrift }
        );
    }
}
