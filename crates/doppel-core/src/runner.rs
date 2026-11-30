//! Unified Event-Driven Sub-Microsecond Execution State Machine (`ExecutionCore`).
//!
//! Shared identically across Twin v2 replay, NPE simulation, Shadow, and Live OMS so
//! research and production execute the exact same zero-allocation Rust hot path.

use crate::engines::{
    eval_maker_quote, eval_s6_arb, eval_taker_snipe, BookTop, MakerConfig, MakerQuoteIntent, S6ArbIntent, Side, TakerConfig,
    TakerOrderIntent,
};
use crate::fair_spine::{evaluate_spine, FairSpineConfig, SpineInput};
use crate::oms::{ReconcileGuard, RiskLatch, SeqAction, SeqGuard, TokenBucket};
use crate::predatory::{
    eval_donor_fade, eval_endgame_lock, eval_sweep_and_reload, AverageCostRatchet, PredatoryConfig, SweepAndReloadIntent,
};
use crate::toxicity::{FlowRegime, ToxicityConfig, ToxicityShield};

#[derive(Clone, Copy, Debug)]
pub struct CoreConfig {
    pub spine: FairSpineConfig,
    pub toxicity: ToxicityConfig,
    pub taker: TakerConfig,
    pub maker: MakerConfig,
    pub predatory: PredatoryConfig,
    pub enable_predatory: bool,
    pub enable_taker_b: bool,
    pub enable_maker_a: bool,
    pub enable_arb_c: bool,
    pub arb_qty: f64,
    pub arb_min_lock_c: f64,
    pub ratchet_min_lock_c: f64,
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
            predatory: PredatoryConfig::default(),
            enable_predatory: true,
            enable_taker_b: true,
            enable_maker_a: true,
            enable_arb_c: true,
            arb_qty: 25.0,
            arb_min_lock_c: 1.0,
            ratchet_min_lock_c: 1.5,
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
    Fill { ts_ns: i64, side: Side, price_up_c: f64, qty: f64, fee_usd: f64 },
    WindowReset,
    ReconcileSnapshot { ts_ns: i64, venue_pos: f64, venue_cash_usd: f64 },
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum CoreAction {
    None,
    CancelAll { reason: &'static str },
    PlaceTaker(TakerOrderIntent),
    PlaceSweepReload(SweepAndReloadIntent),
    PlaceRatchetLock(TakerOrderIntent),
    PlaceMaker(MakerQuoteIntent),
    PlaceS6Arb(S6ArbIntent),
    PlaceS6KalshiHedge { pmus_filled_side: Side, kalshi_hedge_ask_c: f64, qty: f64 },
    EmergencyKill { latch: RiskLatch },
}

pub struct ExecutionCore {
    cfg: CoreConfig,
    shield: ToxicityShield,
    tb: TokenBucket,
    seq: SeqGuard,
    reconcile: ReconcileGuard,
    ratchet: AverageCostRatchet,
    pmus_book: Option<BookTop>,
    kalshi_up_ask_c: Option<f64>,
    kalshi_down_ask_c: Option<f64>,
    cancel_all_sent: bool,
    needs_book_resync: bool,
    working_bid_c: Option<f64>,
    working_ask_c: Option<f64>,
    pub reserved_buy_qty: f64,
    pub reserved_sell_qty: f64,
    active_s6: Option<S6ArbIntent>,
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
            ratchet: AverageCostRatchet::default(),
            pmus_book: None,
            kalshi_up_ask_c: None,
            kalshi_down_ask_c: None,
            cancel_all_sent: false,
            needs_book_resync: false,
            working_bid_c: None,
            working_ask_c: None,
            reserved_buy_qty: 0.0,
            reserved_sell_qty: 0.0,
            active_s6: None,
            internal_pos: 0.0,
            internal_cash_usd: 0.0,
            cfg,
        }
    }

    #[inline]
    fn clear_working_reservations(&mut self) {
        self.working_bid_c = None;
        self.working_ask_c = None;
        self.reserved_buy_qty = 0.0;
        self.reserved_sell_qty = 0.0;
        self.active_s6 = None;
    }

    pub fn risk_latch(&self) -> RiskLatch {
        self.reconcile.status()
    }

    pub fn ratchet_state(&self) -> AverageCostRatchet {
        self.ratchet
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
            MarketEvent::Fill { side, price_up_c, qty, fee_usd, .. } => {
                if qty.is_finite() && qty > 0.0 && price_up_c.is_finite() && fee_usd.is_finite() {
                    let fee_c = 100.0 * fee_usd.max(0.0) / qty;
                    match side {
                        Side::BuyUp => {
                            self.internal_pos += qty;
                            self.reserved_buy_qty = (self.reserved_buy_qty - qty).max(0.0);
                            self.internal_cash_usd -= (price_up_c / 100.0) * qty + fee_usd.max(0.0);
                        }
                        Side::SellUp => {
                            self.internal_pos -= qty;
                            self.reserved_sell_qty = (self.reserved_sell_qty - qty).max(0.0);
                            self.internal_cash_usd += (price_up_c / 100.0) * qty - fee_usd.max(0.0);
                        }
                    }
                    self.ratchet.on_fill_with_fee(side, price_up_c, qty, fee_c);
                    // Immediate S6 Kalshi IOC hedge dispatch upon PM US passive arb fill!
                    if let Some(s6) = self.active_s6 {
                        if s6.pmus_maker_side == side {
                            let hedge_qty = qty.min(s6.qty);
                            self.active_s6 = None;
                            return CoreAction::PlaceS6KalshiHedge {
                                pmus_filled_side: side,
                                kalshi_hedge_ask_c: s6.kalshi_hedge_ask_c,
                                qty: hedge_qty,
                            };
                        }
                    }
                }
                CoreAction::None
            }
            MarketEvent::WindowReset => {
                self.ratchet.reset();
                self.cancel_all_sent = false;
                self.needs_book_resync = false;
                self.clear_working_reservations();
                self.pmus_book = None;
                CoreAction::None
            }
            MarketEvent::PmusBook { ts_ns, seq, book } => match self.seq.observe(seq) {
                SeqAction::DuplicateOrOld => CoreAction::None,
                SeqAction::GapCancelAll { .. } => {
                    let _ = self.tb.allow_cancel(ts_ns);
                    self.pmus_book = None;
                    self.needs_book_resync = true;
                    self.clear_working_reservations();
                    self.cancel_all_sent = true;
                    CoreAction::CancelAll { reason: "pmus_ws_sequence_gap" }
                }
                SeqAction::Ok => {
                    self.pmus_book = Some(book);
                    self.needs_book_resync = false;
                    CoreAction::None
                }
            },
            MarketEvent::KalshiBook { ts_ns, up_ask_c, down_ask_c, mid_up_c } => {
                self.kalshi_up_ask_c = Some(up_ask_c);
                self.kalshi_down_ask_c = Some(down_ask_c);
                if self.shield.on_lead_tick(ts_ns, mid_up_c) {
                    let _ = self.tb.allow_cancel(ts_ns);
                    self.clear_working_reservations();
                    self.cancel_all_sent = true;
                    return CoreAction::CancelAll { reason: "kalshi_lead_toxic_jump" };
                }
                CoreAction::None
            }
            MarketEvent::PublicTrade { ts_ns, qty, is_buy_up, is_donor } => {
                self.shield.on_trade(ts_ns, qty, is_buy_up, is_donor);
                if self.shield.regime(ts_ns) == FlowRegime::ToxicVeto && !self.cancel_all_sent {
                    let _ = self.tb.allow_cancel(ts_ns);
                    self.clear_working_reservations();
                    self.cancel_all_sent = true;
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
                if self.needs_book_resync {
                    return CoreAction::None;
                }
                let Some(book) = self.pmus_book else {
                    return CoreAction::None;
                };
                let regime = self.shield.regime(ts_ns);
                let out = evaluate_spine(&self.cfg.spine, &spine);
                let eff_buy_pos = self.internal_pos + self.reserved_buy_qty;
                let eff_sell_pos = self.internal_pos - self.reserved_sell_qty;

                // Priority 0: Predatory Stack (Complete-Set Ratchet -> Endgame Lock 3x -> Donor Fade -> Sweep-and-Reload).
                if self.cfg.enable_predatory {
                    if let Some(lock) = self.ratchet.eval_lock(&book, self.cfg.ratchet_min_lock_c, ts_ns) {
                        if self.tb.allow_new_order(ts_ns) {
                            self.cancel_all_sent = false;
                            return CoreAction::PlaceRatchetLock(lock);
                        }
                    }
                    // Strictly refuse post-expiry trades (tte_s <= 0.0).
                    let known_brti_samples = if spine.tte_s.is_finite() && spine.tte_s > 0.0 && spine.tte_s <= 60.0 {
                        (60.0 - spine.tte_s).clamp(0.0, 60.0) as usize
                    } else {
                        0
                    };
                    if let Some(endgame) =
                        eval_endgame_lock(&self.cfg.predatory, out.p_star_up, known_brti_samples, &book, self.internal_pos, ts_ns)
                    {
                        if self.tb.allow_new_order(ts_ns) {
                            self.cancel_all_sent = false;
                            return CoreAction::PlaceTaker(endgame);
                        }
                    }
                    if let Some(mut fade) = eval_donor_fade(&self.cfg.predatory, regime, out.p_star_up, &book, self.internal_pos, ts_ns) {
                        if regime == FlowRegime::ToxicVeto {
                            fade.reload_qty = 0.0;
                        }
                        if self.tb.allow_new_order(ts_ns) {
                            self.cancel_all_sent = false;
                            return CoreAction::PlaceSweepReload(fade);
                        }
                    }
                    if let Some(mut sr) = eval_sweep_and_reload(&self.cfg.predatory, out.p_star_up, &book, self.internal_pos, ts_ns) {
                        if regime == FlowRegime::ToxicVeto {
                            sr.reload_qty = 0.0;
                        }
                        if self.tb.allow_new_order(ts_ns) {
                            self.cancel_all_sent = false;
                            return CoreAction::PlaceSweepReload(sr);
                        }
                    }
                }

                // Priority 1: Engine B (urgent IOC taker snipe when edge beats fee + buffer).
                if self.cfg.enable_taker_b {
                    if let Some(intent) = eval_taker_snipe(&self.cfg.taker, out.p_star_up, &book, self.internal_pos, ts_ns) {
                        if self.tb.allow_new_order(ts_ns) {
                            self.cancel_all_sent = false;
                            return CoreAction::PlaceTaker(intent);
                        }
                    }
                }

                // Priority 2: Engine C (S6 inverted cross-venue locked-pair arb).
                if self.cfg.enable_arb_c && regime != FlowRegime::ToxicVeto && self.active_s6.is_none() {
                    if let (Some(k_up), Some(k_dn)) = (self.kalshi_up_ask_c, self.kalshi_down_ask_c) {
                        if let Some(arb) = eval_s6_arb(&book, k_up, k_dn, self.cfg.arb_qty, self.cfg.arb_min_lock_c) {
                            if self.tb.allow_new_order(ts_ns) {
                                self.cancel_all_sent = false;
                                self.active_s6 = Some(arb);
                                match arb.pmus_maker_side {
                                    Side::BuyUp => self.reserved_buy_qty += arb.qty,
                                    Side::SellUp => self.reserved_sell_qty += arb.qty,
                                }
                                return CoreAction::PlaceS6Arb(arb);
                            }
                        }
                    }
                }

                // Priority 3: Engine A (selective >= 2c passive maker + Liquidity Rewards) with exposure reservation.
                if self.cfg.enable_maker_a {
                    if regime == FlowRegime::ToxicVeto {
                        if !self.cancel_all_sent {
                            let _ = self.tb.allow_cancel(ts_ns);
                            self.clear_working_reservations();
                            self.cancel_all_sent = true;
                            return CoreAction::CancelAll { reason: "maker_toxic_regime" };
                        }
                        return CoreAction::None;
                    }
                    if let Some(mut quote) = eval_maker_quote(&self.cfg.maker, out.p_star_up, &book, self.internal_pos, regime) {
                        let rem_buy = (self.cfg.maker.max_inventory - eff_buy_pos).max(0.0);
                        let rem_sell = (self.cfg.maker.max_inventory + eff_sell_pos).max(0.0);
                        if quote.bid_c == self.working_bid_c || rem_buy < 1.0 {
                            quote.bid_c = None;
                            quote.bid_size = 0.0;
                        } else if quote.bid_c.is_some() {
                            quote.bid_size = quote.bid_size.min(rem_buy);
                        }
                        if quote.ask_c == self.working_ask_c || rem_sell < 1.0 {
                            quote.ask_c = None;
                            quote.ask_size = 0.0;
                        } else if quote.ask_c.is_some() {
                            quote.ask_size = quote.ask_size.min(rem_sell);
                        }
                        if (quote.bid_c.is_some() || quote.ask_c.is_some()) && self.tb.allow_new_order(ts_ns) {
                            self.cancel_all_sent = false;
                            if let Some(b) = quote.bid_c {
                                self.working_bid_c = Some(b);
                                self.reserved_buy_qty += quote.bid_size;
                            }
                            if let Some(a) = quote.ask_c {
                                self.working_ask_c = Some(a);
                                self.reserved_sell_qty += quote.ask_size;
                            }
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

    #[test]
    fn predatory_pipeline_wired_end_to_end_in_execution_core() {
        let t0 = REBATE_CUTOFF_NS - 10_000_000_000;
        let mut core = ExecutionCore::new(CoreConfig::default(), t0);
        let book = BookTop { best_bid_c: 48.0, best_ask_c: 50.0, bid_size: 200.0, ask_size: 200.0 };
        assert_eq!(core.on_event(MarketEvent::PmusBook { ts_ns: t0 + 10, seq: 1, book }), CoreAction::None);

        // Duplicate/old sequence frame must NOT overwrite pmus_book.
        let stale_book = BookTop { best_bid_c: 10.0, best_ask_c: 90.0, bid_size: 1.0, ask_size: 1.0 };
        assert_eq!(core.on_event(MarketEvent::PmusBook { ts_ns: t0 + 20, seq: 1, book: stale_book }), CoreAction::None);

        // 1. Bullish dislocation -> Sweep-and-Reload fires.
        let act = core.on_event(MarketEvent::FairTick {
            ts_ns: t0 + 30,
            spine: SpineInput {
                brti_fair_up: 0.56,
                delta_meta_logit: 0.0,
                delta_kalshi_logit: 0.0,
                delta_perp_logit: 0.0,
                tte_s: 120.0,
                oracle_basis_abs_c: 0.0,
            },
        });
        assert!(matches!(act, CoreAction::PlaceSweepReload(_)));

        // 2. Record fill at 48c -> when bid moves to 56c, AverageCostRatchet fires PlaceRatchetLock.
        core.on_event(MarketEvent::Fill { ts_ns: t0 + 40, side: Side::BuyUp, price_up_c: 48.0, qty: 25.0, fee_usd: 0.13 });
        assert_eq!(core.internal_pos, 25.0);
        let book_up = BookTop { best_bid_c: 56.0, best_ask_c: 58.0, bid_size: 200.0, ask_size: 200.0 };
        core.on_event(MarketEvent::PmusBook { ts_ns: t0 + 50, seq: 2, book: book_up });
        let lock = core.on_event(MarketEvent::FairTick {
            ts_ns: t0 + 60,
            spine: SpineInput {
                brti_fair_up: 0.57,
                delta_meta_logit: 0.0,
                delta_kalshi_logit: 0.0,
                delta_perp_logit: 0.0,
                tte_s: 110.0,
                oracle_basis_abs_c: 0.0,
            },
        });
        assert!(matches!(lock, CoreAction::PlaceRatchetLock(_)));

        // 3. WindowReset clears ratchet & stale book; fresh book + final-25s BRTI endgame fires 3x taker lock.
        core.on_event(MarketEvent::WindowReset);
        assert_eq!(core.ratchet_state().net_up_qty, 0.0);
        core.on_event(MarketEvent::PmusBook { ts_ns: t0 + 65, seq: 3, book: book_up });
        let end_act = core.on_event(MarketEvent::FairTick {
            ts_ns: t0 + 70,
            spine: SpineInput {
                brti_fair_up: 0.80,
                delta_meta_logit: 0.0,
                delta_kalshi_logit: 0.0,
                delta_perp_logit: 0.0,
                tte_s: 25.0,
                oracle_basis_abs_c: 0.0,
            },
        });
        match end_act {
            CoreAction::PlaceTaker(t) => assert_eq!(t.qty, 75.0),
            other => panic!("expected 3x endgame PlaceTaker, got {other:?}"),
        }

        // 4. Post-expiry tte_s = -1.0 must NEVER fire endgame taker!
        let post_exp = core.on_event(MarketEvent::FairTick {
            ts_ns: t0 + 80,
            spine: SpineInput {
                brti_fair_up: 0.80,
                delta_meta_logit: 0.0,
                delta_kalshi_logit: 0.0,
                delta_perp_logit: 0.0,
                tte_s: -1.0,
                oracle_basis_abs_c: 0.0,
            },
        });
        assert!(!matches!(post_exp, CoreAction::PlaceTaker(t) if t.qty == 75.0));

        // 5. S6 PM US fill immediately dispatches PlaceS6KalshiHedge!
        let mut s6_core = ExecutionCore::new(
            CoreConfig { enable_predatory: false, enable_taker_b: false, enable_maker_a: false, ..CoreConfig::default() },
            t0,
        );
        s6_core.on_event(MarketEvent::PmusBook {
            ts_ns: t0 + 10,
            seq: 1,
            book: BookTop { best_bid_c: 44.0, best_ask_c: 46.0, bid_size: 100.0, ask_size: 100.0 },
        });
        s6_core.on_event(MarketEvent::KalshiBook { ts_ns: t0 + 20, up_ask_c: 55.0, down_ask_c: 50.0, mid_up_c: 52.0 });
        let arb_act = s6_core.on_event(MarketEvent::FairTick {
            ts_ns: t0 + 30,
            spine: SpineInput {
                brti_fair_up: 0.50,
                delta_meta_logit: 0.0,
                delta_kalshi_logit: 0.0,
                delta_perp_logit: 0.0,
                tte_s: 120.0,
                oracle_basis_abs_c: 0.0,
            },
        });
        assert!(matches!(arb_act, CoreAction::PlaceS6Arb(_)));
        let hedge_act =
            s6_core.on_event(MarketEvent::Fill { ts_ns: t0 + 40, side: Side::BuyUp, price_up_c: 44.0, qty: 25.0, fee_usd: 0.0 });
        assert!(matches!(hedge_act, CoreAction::PlaceS6KalshiHedge { qty, .. } if qty == 25.0));
    }
}
