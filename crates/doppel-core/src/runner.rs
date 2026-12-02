//! Event-driven execution state machine (`ExecutionCore`).
//!
//! One instance trades one PM US window (and, for the cross-venue pair, the Kalshi market that closes
//! at the same instant). It turns market events into at most one [`CoreAction`] per event. Safety
//! properties, each with a regression test (audit 2026-11-30, findings P1-P15):
//!
//! - Every engine is OFF by default (P9): a caller must enable each one explicitly.
//! - Position limits count filled inventory PLUS resting quotes PLUS in-flight IOC orders (P4), so a
//!   persistent edge cannot fire orders faster than fills come back.
//! - No new order on a PM US book older than `max_book_age_ns` (P5); resting quotes are cancelled.
//! - A sequence that goes backwards (feed reconnect) cancels everything and waits for a fresh book (P2).
//! - A changed maker quote is a cancel-and-replace, never a second resting quote (P12).
//! - Every wire request costs one rate-limit token (P7).
//! - The cross-venue pair runs only when the Kalshi market closes at the PM US window's end (H3). The
//!   hedge is priced from the Kalshi book at FILL time, and a pair leg cancelled less than
//!   `pair_cancel_grace_ns` ago is still hedged if its fill arrives late (P14, P15). A hedge that would
//!   lose more than `pair_max_hedge_loss_c` is replaced by flattening the PM US leg.
//! - Reconciliation compares cash against the balance seen at the first reconcile (P1).

use std::fs::OpenOptions;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::Duration;

use crate::engines::{
    eval_maker_quote, eval_s6_arb, eval_taker_snipe_impulse, eval_theta_leader_sweep, BookTop, MakerConfig, MakerQuoteIntent, S6ArbIntent,
    Side, TakerConfig, TakerOrderIntent, ThetaSweepConfig,
};
use crate::fair_spine::{evaluate_spine, kalshi_taker_fee_usd, FairSpineConfig, SpineInput};
use crate::oms::{ReconcileGuard, RiskLatch, SeqAction, SeqGuard, TokenBucket};
use crate::tactics::{eval_endgame_lock, eval_sweep_and_reload, AverageCostRatchet, SweepAndReloadIntent, TacticsConfig};
use crate::toxicity::{FlowRegime, ToxicityConfig, ToxicityShield};
use crate::venue_oms::Venue;

const NS: i64 = 1_000_000_000;

#[derive(Clone, Copy, Debug)]
pub struct CoreConfig {
    pub spine: FairSpineConfig,
    pub toxicity: ToxicityConfig,
    pub taker: TakerConfig,
    pub theta_sweep: ThetaSweepConfig,
    pub maker: MakerConfig,
    pub tactics: TacticsConfig,
    pub enable_tactics: bool,
    pub enable_taker: bool,
    pub enable_theta_sweep: bool,
    pub enable_maker: bool,
    pub enable_pair: bool,
    pub pair_qty: f64,
    pub pair_min_lock_c: f64,
    /// Largest loss per contract (cents) accepted to complete a pair at fill time; worse -> flatten.
    pub pair_max_hedge_loss_c: f64,
    /// How long a cancelled pair leg is still hedged if its fill arrives (cancel and fill can cross).
    pub pair_cancel_grace_ns: i64,
    pub ratchet_min_lock_c: f64,
    pub rate_per_sec: f64,
    pub burst: f64,
    pub cancel_reserve: f64,
    /// No new order on a PM US book older than this.
    pub max_book_age_ns: i64,
    /// An IOC order's quantity counts against the position limit until this long after it was sent.
    pub ioc_inflight_ns: i64,
    /// When > 0, automatically flattens open PM US inventory via IOC after this many ns (e.g. 2s/5s snipe-and-exit).
    pub taker_exit_after_ns: i64,
    /// When > 0, minimum nanoseconds between actual taker IOC entries (only armed when an opening fill executes).
    pub taker_cooldown_ns: i64,
    /// When true alongside `taker_exit_after_ns > 0`, takes profit early (`>= 400ms`) on fair convergence,
    /// stops out on `-1.5c` spot reversal, and extends up to `2 * taker_exit_after_ns` while `target - bid >= 3.0c`.
    pub enable_edge_conv_exit: bool,
    /// Spot-impulse lookback window (ns) used to subtract already-repriced PM US book moves.
    pub spot_lookback_ns: i64,
    /// When true, holds decisive final-40s snipes (`tte_s <= 40s`, `fair_side_c >= 72c`) to binary settlement.
    pub enable_endgame_hold: bool,
    /// Maximum unexpected downside cash drift (USD) allowed before `ReconcileGuard` latches `KilledCashDrift`.
    pub max_cash_drift_usd: f64,
    /// When true, positive cash inflows (e.g. prior-window settlements) ratchet the cash floor upward instead of killing.
    pub allow_positive_cash_inflow: bool,
    /// Cross-stream shock de-duplication cooldown (ns) sharing `shock_lock_file` across sibling maturities.
    pub shock_lock_cooldown_ns: i64,
    /// Maximum interval (ns) allowed between successful venue reconciliations before `KilledReconcileTimeout`.
    pub reconcile_timeout_ns: i64,
    /// Primary execution venue (`Venue::Pmus` or `Venue::Kalshi`).
    pub primary_venue: Venue,
}

impl Default for CoreConfig {
    fn default() -> Self {
        Self {
            spine: FairSpineConfig::default(),
            toxicity: ToxicityConfig::default(),
            taker: TakerConfig::default(),
            theta_sweep: ThetaSweepConfig::default(),
            maker: MakerConfig::default(),
            tactics: TacticsConfig::default(),
            enable_tactics: false,
            enable_taker: false,
            enable_theta_sweep: false,
            enable_maker: false,
            enable_pair: false,
            pair_qty: 25.0,
            pair_min_lock_c: 1.0,
            pair_max_hedge_loss_c: 2.0,
            pair_cancel_grace_ns: 5 * NS,
            ratchet_min_lock_c: 1.5,
            rate_per_sec: 20.0,
            burst: 20.0,
            cancel_reserve: 6.0,
            max_book_age_ns: 2 * NS,
            ioc_inflight_ns: 2 * NS,
            taker_exit_after_ns: 0,
            taker_cooldown_ns: 0,
            enable_edge_conv_exit: false,
            spot_lookback_ns: 500_000_000,
            enable_endgame_hold: false,
            max_cash_drift_usd: 1.0,
            allow_positive_cash_inflow: false,
            shock_lock_cooldown_ns: 10 * NS,
            reconcile_timeout_ns: 5 * NS,
            primary_venue: Venue::Pmus,
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub enum MarketEvent {
    PmusBook {
        ts_ns: i64,
        seq: u64,
        book: BookTop,
    },
    /// The PM US feed reconnected: sequence numbering restarts and the old book is void.
    PmusFeedReset {
        ts_ns: i64,
    },
    /// Primary Kalshi WS L2 orderbook (`orderbook_snapshot` + contiguous `orderbook_delta`).
    KalshiPrimaryBook {
        ts_ns: i64,
        seq: u64,
        book: BookTop,
    },
    /// The primary Kalshi WS feed reconnected or hit a sequence gap: old book is void.
    KalshiFeedReset {
        ts_ns: i64,
    },
    /// Kalshi book of the market closing at `close_s` (UTC seconds), YES prices in cents.
    KalshiBook {
        ts_ns: i64,
        close_s: i64,
        up_ask_c: f64,
        down_ask_c: f64,
        mid_up_c: f64,
    },
    PublicTrade {
        ts_ns: i64,
        qty: f64,
        is_buy_up: bool,
        is_donor: bool,
    },
    FairTick {
        ts_ns: i64,
        spine: SpineInput,
    },
    /// Spot-impulse fair tick restricting any IOC snipe to the direction of the spot breakout.
    DirectedFairTick {
        ts_ns: i64,
        spine: SpineInput,
        allowed_side: Side,
        impulse_delta_c: f64,
    },
    Fill {
        ts_ns: i64,
        venue: Venue,
        side: Side,
        price_up_c: f64,
        qty: f64,
        fee_usd: f64,
    },
    /// A new PM US window starts; it ends at `end_s` (UTC seconds).
    WindowReset {
        end_s: i64,
    },
    ReconcileSnapshot {
        ts_ns: i64,
        venue: Venue,
        venue_pos: f64,
        venue_cash_usd: f64,
    },
    /// Periodic wall-clock tick driving time-stopped IOC exits (`taker_exit_after_ns`).
    TimerTick {
        ts_ns: i64,
    },
    /// Passive spot fair-probability update used to evaluate adaptive edge-convergence exits.
    SpotFairUpdate {
        ts_ns: i64,
        fair_up: f64,
    },
    /// Late-window Playbook #2 Theta Leader probe (no 500ms jump needed when spot sits solidly ITM).
    ThetaLeaderTick {
        ts_ns: i64,
        fair_up: f64,
        tte_s: f64,
        allowed_side: Side,
    },
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum CoreAction {
    None,
    CancelAll {
        reason: &'static str,
    },
    PlaceTaker(TakerOrderIntent),
    PlaceSweepReload(SweepAndReloadIntent),
    PlaceRatchetLock(TakerOrderIntent),
    /// Post a quote. `replace`: cancel the resting quote first (one cancel-all request).
    PlaceMaker {
        quote: MakerQuoteIntent,
        replace: bool,
    },
    PlacePairLeg(S6ArbIntent),
    /// Complete a filled pair leg on Kalshi at the current ask (`limit_c`, cents of the side bought).
    PlacePairHedge {
        pmus_filled_side: Side,
        limit_c: f64,
        qty: f64,
    },
    /// The hedge was too expensive: close the PM US leg instead.
    FlattenPmus(TakerOrderIntent),
    EmergencyKill {
        latch: RiskLatch,
    },
}

impl CoreAction {
    /// Wire requests this action sends (each costs one rate-limit token).
    pub fn requests(&self) -> u32 {
        match self {
            CoreAction::None | CoreAction::EmergencyKill { .. } => 0,
            CoreAction::CancelAll { .. } => 1,
            CoreAction::PlaceTaker(_) | CoreAction::PlaceRatchetLock(_) | CoreAction::PlacePairLeg(_) => 1,
            CoreAction::PlacePairHedge { .. } | CoreAction::FlattenPmus(_) => 1,
            CoreAction::PlaceSweepReload(sr) => 2 + u32::from(sr.reload_qty >= 1.0),
            CoreAction::PlaceMaker { quote, replace } => {
                u32::from(*replace) + u32::from(quote.bid_c.is_some()) + u32::from(quote.ask_c.is_some())
            }
        }
    }
}

#[derive(Clone, Copy, Debug)]
struct Inflight {
    until_ns: i64,
    side: Side,
    qty: f64,
}

const MAX_INFLIGHT: usize = 16;
const BOOK_HIST_CAP: usize = 64;

struct ClaimGuard<'a>(&'a Path);

impl Drop for ClaimGuard<'_> {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(self.0);
    }
}

fn acquire_claim_guard(guard_path: &Path) -> Option<ClaimGuard<'_>> {
    match OpenOptions::new().write(true).create_new(true).open(guard_path) {
        Ok(_) => Some(ClaimGuard(guard_path)),
        Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {
            let stale = std::fs::metadata(guard_path)
                .and_then(|m| m.modified())
                .ok()
                .and_then(|t| t.elapsed().ok())
                .is_some_and(|d| d > Duration::from_secs(2));
            if stale {
                let _ = std::fs::remove_file(guard_path);
                OpenOptions::new().write(true).create_new(true).open(guard_path).ok().map(|_| ClaimGuard(guard_path))
            } else {
                None
            }
        }
        Err(_) => None,
    }
}

fn is_shock_ts_active(prev_ns: i64, ts_ns: i64, cooldown_ns: i64) -> bool {
    let age = i128::from(ts_ns) - i128::from(prev_ns);
    age >= -5_000_000_000 && age < i128::from(cooldown_ns)
}

#[derive(Clone, Copy, Debug)]
struct PendingTakerCtx {
    fair_side_c: f64,
    unpriced_imp_c: f64,
    tte_s: f64,
}

pub struct ExecutionCore {
    cfg: CoreConfig,
    shield: ToxicityShield,
    tb: TokenBucket,
    seq: SeqGuard,
    reconcile: ReconcileGuard,
    kalshi_reconcile: ReconcileGuard,
    ratchet: AverageCostRatchet,
    pmus_book: Option<BookTop>,
    pmus_book_ns: i64,
    book_hist: [Option<(i64, BookTop)>; BOOK_HIST_CAP],
    book_hist_head: usize,
    last_book_hist_ns: i64,
    needs_book_resync: bool,
    kalshi: Option<(i64, f64, f64)>,
    window_end_s: Option<i64>,
    resting_cancel_pending: bool,
    working: Option<MakerQuoteIntent>,
    pub reserved_buy_qty: f64,
    pub reserved_sell_qty: f64,
    inflight: [Option<Inflight>; MAX_INFLIGHT],
    pair_leg: Option<S6ArbIntent>,
    pair_cancelled: Option<(i64, S6ArbIntent)>,
    pub internal_pos: f64,
    pub internal_cash_usd: f64,
    pub cum_pmus_fees_usd: f64,
    pub kalshi_pos: f64,
    pub kalshi_cash_usd: f64,
    pos_opened_ns: Option<i64>,
    pos_entry_side_c: Option<f64>,
    pos_anchor_target_c: Option<(f64, f64)>,
    pos_hold_to_expiry: bool,
    pending_taker_ctx: Option<PendingTakerCtx>,
    last_spot_fair_up: Option<(i64, f64)>,
    last_theta_tick: Option<(i64, f64, f64, Side)>,
    last_exit_sent_ns: i64,
    last_taker_sent_ns: i64,
    last_taker_fill_ns: i64,
    shock_lock_file: Option<PathBuf>,
    active_shock_claim_ns: Option<i64>,
}

impl ExecutionCore {
    pub fn new(cfg: CoreConfig, start_ns: i64) -> Self {
        let mut reconcile = ReconcileGuard::new(start_ns);
        reconcile.max_cash_drift_usd = cfg.max_cash_drift_usd.max(0.01);
        reconcile.allow_positive_cash_inflow = cfg.allow_positive_cash_inflow;
        reconcile.max_interval_ns = cfg.reconcile_timeout_ns.max(NS);
        let mut kalshi_reconcile = ReconcileGuard::new(start_ns);
        kalshi_reconcile.max_interval_ns = cfg.reconcile_timeout_ns.max(NS);
        Self {
            shield: ToxicityShield::new(cfg.toxicity),
            tb: TokenBucket::new(cfg.rate_per_sec, cfg.burst, cfg.cancel_reserve, start_ns),
            seq: SeqGuard::default(),
            reconcile,
            kalshi_reconcile,
            ratchet: AverageCostRatchet::default(),
            pmus_book: None,
            pmus_book_ns: 0,
            book_hist: [None; BOOK_HIST_CAP],
            book_hist_head: 0,
            last_book_hist_ns: i64::MIN / 2,
            needs_book_resync: false,
            kalshi: None,
            window_end_s: None,
            resting_cancel_pending: false,
            working: None,
            reserved_buy_qty: 0.0,
            reserved_sell_qty: 0.0,
            inflight: [None; MAX_INFLIGHT],
            pair_leg: None,
            pair_cancelled: None,
            internal_pos: 0.0,
            internal_cash_usd: 0.0,
            cum_pmus_fees_usd: 0.0,
            kalshi_pos: 0.0,
            kalshi_cash_usd: 0.0,
            pos_opened_ns: None,
            pos_entry_side_c: None,
            pos_anchor_target_c: None,
            pos_hold_to_expiry: false,
            pending_taker_ctx: None,
            last_spot_fair_up: None,
            last_theta_tick: None,
            last_exit_sent_ns: i64::MIN / 2,
            last_taker_sent_ns: i64::MIN / 2,
            last_taker_fill_ns: i64::MIN / 2,
            shock_lock_file: None,
            active_shock_claim_ns: None,
            cfg,
        }
    }

    pub fn with_shock_lock(mut self, path: Option<PathBuf>) -> Self {
        self.shock_lock_file = path;
        self
    }

    fn read_shock_ts(lock_path: &Path) -> Option<i64> {
        std::fs::read_to_string(lock_path).ok()?.trim().parse::<i64>().ok()
    }

    fn try_claim_shock_lock(&mut self, ts_ns: i64) -> bool {
        if self.cfg.shock_lock_cooldown_ns <= 0 {
            return true;
        }
        let Some(lock_path) = self.shock_lock_file.as_ref() else {
            return true;
        };
        if let Some(prev_ns) = Self::read_shock_ts(lock_path) {
            if is_shock_ts_active(prev_ns, ts_ns, self.cfg.shock_lock_cooldown_ns) {
                return false;
            }
        }
        if let Some(parent) = lock_path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        let guard_path = lock_path.with_extension("claiming");
        let Some(_guard) = acquire_claim_guard(&guard_path) else {
            return false;
        };
        if let Some(prev_ns) = Self::read_shock_ts(lock_path) {
            if is_shock_ts_active(prev_ns, ts_ns, self.cfg.shock_lock_cooldown_ns) {
                return false;
            }
        }
        let tmp_path = lock_path.with_extension(format!("tmp.{}", std::process::id()));
        let Ok(mut f) = OpenOptions::new().write(true).create(true).truncate(true).open(&tmp_path) else {
            return false;
        };
        if writeln!(f, "{ts_ns}").is_err() || std::fs::rename(&tmp_path, lock_path).is_err() {
            let _ = std::fs::remove_file(&tmp_path);
            return false;
        }
        self.active_shock_claim_ns = Some(ts_ns);
        true
    }

    /// Clear pending taker metadata and release any unclaimed cross-stream shock lock when an
    /// opening synchronous IOC order returns `0` filled shares or fails to send.
    pub fn on_taker_ioc_unfilled(&mut self) {
        self.pending_taker_ctx = None;
        if self.internal_pos.abs() < 1e-6 {
            self.inflight = [None; MAX_INFLIGHT];
        }
        if let (Some(lock_path), Some(claimed_ns)) = (&self.shock_lock_file, self.active_shock_claim_ns.take()) {
            let guard_path = lock_path.with_extension("claiming");
            let _guard = acquire_claim_guard(&guard_path);
            if Self::read_shock_ts(lock_path) == Some(claimed_ns) {
                let _ = std::fs::remove_file(lock_path);
            }
        }
    }

    fn record_book_hist(&mut self, ts_ns: i64, book: BookTop) {
        if ts_ns.saturating_sub(self.last_book_hist_ns) >= 30_000_000 {
            self.book_hist[self.book_hist_head] = Some((ts_ns, book));
            self.book_hist_head = (self.book_hist_head + 1) % BOOK_HIST_CAP;
            self.last_book_hist_ns = ts_ns;
        }
    }

    fn book_at_or_before(&self, target_ns: i64) -> Option<BookTop> {
        let mut best: Option<(i64, BookTop)> = None;
        for (t, b) in self.book_hist.iter().flatten() {
            if *t <= target_ns && target_ns.saturating_sub(*t) <= self.cfg.max_book_age_ns && best.is_none_or(|(bt, _)| *t > bt) {
                best = Some((*t, *b));
            }
        }
        best.map(|(_, b)| b)
    }

    pub fn config(&self) -> &CoreConfig {
        &self.cfg
    }

    pub fn risk_latch(&self) -> RiskLatch {
        match self.reconcile.status() {
            RiskLatch::Armed => self.kalshi_reconcile.status(),
            other => other,
        }
    }

    pub fn ratchet_state(&self) -> AverageCostRatchet {
        self.ratchet
    }

    pub fn has_resting(&self) -> bool {
        self.working.is_some() || self.pair_leg.is_some()
    }

    pub fn has_reconcile_baseline(&self) -> bool {
        self.reconcile.has_baseline() && (!self.cfg.enable_pair || self.kalshi_reconcile.has_baseline())
    }

    /// Latch a kill decided outside the core (operator, transport). Permanent.
    pub fn kill(&mut self, latch: RiskLatch) -> CoreAction {
        self.reconcile.kill(latch);
        self.forget_resting(0);
        CoreAction::EmergencyKill { latch: self.risk_latch() }
    }

    /// Check the reconciliation heartbeat without invoking any trading engine.
    pub fn check_reconcile_heartbeat(&mut self, now_ns: i64) -> CoreAction {
        let hb = self.reconcile.check_heartbeat(now_ns);
        let hb = if hb == RiskLatch::Armed && self.cfg.enable_pair { self.kalshi_reconcile.check_heartbeat(now_ns) } else { hb };
        if hb != RiskLatch::Armed {
            let _ = self.tb.allow_cancel(now_ns);
            self.forget_resting(now_ns);
            CoreAction::EmergencyKill { latch: hb }
        } else {
            CoreAction::None
        }
    }

    /// Everything resting is being cancelled: drop the reservations, keep the pair leg for the grace period.
    fn forget_resting(&mut self, now_ns: i64) {
        self.working = None;
        self.reserved_buy_qty = 0.0;
        self.reserved_sell_qty = 0.0;
        if let Some(leg) = self.pair_leg.take() {
            self.pair_cancelled = Some((now_ns, leg));
        }
    }

    fn cancel_all(&mut self, now_ns: i64, reason: &'static str) -> CoreAction {
        let _ = self.tb.allow_cancel(now_ns);
        self.forget_resting(now_ns);
        self.resting_cancel_pending = true;
        CoreAction::CancelAll { reason }
    }

    fn inflight_qty(&mut self, now_ns: i64) -> (f64, f64) {
        let (mut buy, mut sell) = (0.0, 0.0);
        for slot in self.inflight.iter_mut() {
            if let Some(f) = *slot {
                if f.until_ns <= now_ns {
                    *slot = None;
                } else if f.side == Side::BuyUp {
                    buy += f.qty;
                } else {
                    sell += f.qty;
                }
            }
        }
        (buy, sell)
    }

    fn track_ioc(&mut self, now_ns: i64, side: Side, qty: f64) {
        let until_ns = now_ns + self.cfg.ioc_inflight_ns;
        let slot = self.inflight.iter().position(|s| s.is_none()).unwrap_or(0);
        self.inflight[slot] = Some(Inflight { until_ns, side, qty });
    }

    /// Spend the action's tokens; `None` when the rate limit does not allow all of its requests.
    fn spend(&mut self, now_ns: i64, action: CoreAction) -> Option<CoreAction> {
        let n = action.requests();
        let cancels = match action {
            CoreAction::PlaceMaker { replace: true, .. } | CoreAction::PlaceSweepReload(_) => 1,
            _ => 0,
        };
        if cancels > 0 && !self.tb.allow_cancel(now_ns) {
            return None;
        }
        if self.tb.allow_orders(n - cancels, now_ns) {
            Some(action)
        } else {
            None
        }
    }

    fn reconcile_kill(&mut self, ts_ns: i64, status: RiskLatch) -> CoreAction {
        let _ = self.tb.allow_cancel(ts_ns);
        self.forget_resting(ts_ns);
        CoreAction::EmergencyKill { latch: status }
    }

    fn on_primary_feed_reset(&mut self, ts_ns: i64) -> CoreAction {
        self.seq.reset();
        self.pmus_book = None;
        self.book_hist = [None; BOOK_HIST_CAP];
        self.book_hist_head = 0;
        self.last_book_hist_ns = i64::MIN / 2;
        self.needs_book_resync = true;
        if self.has_resting() {
            return self.cancel_all(ts_ns, "primary_feed_reconnect");
        }
        CoreAction::None
    }

    fn on_primary_book_event(&mut self, ts_ns: i64, seq: u64, book: BookTop) -> CoreAction {
        match self.seq.observe(seq) {
            SeqAction::Duplicate => CoreAction::None,
            SeqAction::GapCancelAll { .. } | SeqAction::ResetCancelAll { .. } => {
                // The book stream skipped or restarted: this snapshot is the new baseline, but
                // everything resting was priced off a book we may have missed updates of.
                self.pmus_book = Some(book);
                self.pmus_book_ns = ts_ns;
                self.book_hist = [None; BOOK_HIST_CAP];
                self.book_hist_head = 0;
                self.last_book_hist_ns = i64::MIN / 2;
                self.record_book_hist(ts_ns, book);
                self.needs_book_resync = false;
                if self.has_resting() || !self.resting_cancel_pending {
                    let reason = match self.cfg.primary_venue {
                        Venue::Pmus => "pmus_ws_sequence_break",
                        Venue::Kalshi => "kalshi_ws_sequence_break",
                    };
                    return self.cancel_all(ts_ns, reason);
                }
                CoreAction::None
            }
            SeqAction::Ok => {
                self.pmus_book = Some(book);
                self.pmus_book_ns = ts_ns;
                self.record_book_hist(ts_ns, book);
                self.needs_book_resync = false;
                if self.cfg.enable_edge_conv_exit && self.internal_pos.abs() >= 1.0 {
                    return self.on_timer(ts_ns);
                }
                if self.cfg.enable_theta_sweep && self.internal_pos.abs() < 1.0 {
                    if let Some((t_th, fair_up, th_tte_s, side)) = self.last_theta_tick {
                        let dt_ns = ts_ns.saturating_sub(t_th);
                        if dt_ns <= 500_000_000 {
                            let live_tte_s = th_tte_s - (dt_ns as f64 / NS as f64);
                            if live_tte_s >= 6.0 {
                                return self.on_theta_leader(ts_ns, fair_up, live_tte_s, side);
                            }
                        }
                    }
                }
                CoreAction::None
            }
        }
    }

    pub fn on_event(&mut self, ev: MarketEvent) -> CoreAction {
        let latch = self.risk_latch();
        if latch != RiskLatch::Armed {
            return CoreAction::EmergencyKill { latch };
        }
        match ev {
            MarketEvent::ReconcileSnapshot { ts_ns, venue, venue_pos, venue_cash_usd } => {
                let status = if venue == self.cfg.primary_venue {
                    let expected_cash = self.internal_cash_usd - (-self.internal_pos).max(0.0);
                    let headroom = if venue == Venue::Pmus { 0.75 * self.cum_pmus_fees_usd } else { 0.0 };
                    self.reconcile.reconcile_with_rebate_headroom(
                        ts_ns,
                        self.internal_pos,
                        venue_pos,
                        expected_cash,
                        venue_cash_usd,
                        headroom,
                    )
                } else {
                    self.kalshi_reconcile.reconcile(ts_ns, self.kalshi_pos, venue_pos, self.kalshi_cash_usd, venue_cash_usd)
                };
                if status != RiskLatch::Armed {
                    return self.reconcile_kill(ts_ns, status);
                }
                CoreAction::None
            }
            MarketEvent::Fill { ts_ns, venue, side, price_up_c, qty, fee_usd } => {
                self.on_fill(ts_ns, venue, side, price_up_c, qty, fee_usd)
            }
            MarketEvent::WindowReset { end_s } => {
                self.ratchet.reset();
                self.pmus_book = None;
                self.book_hist = [None; BOOK_HIST_CAP];
                self.book_hist_head = 0;
                self.last_book_hist_ns = i64::MIN / 2;
                self.kalshi = None;
                self.window_end_s = Some(end_s);
                self.working = None;
                self.reserved_buy_qty = 0.0;
                self.reserved_sell_qty = 0.0;
                self.pair_leg = None;
                self.pair_cancelled = None;
                self.inflight = [None; MAX_INFLIGHT];
                self.resting_cancel_pending = false;
                self.pos_opened_ns = None;
                self.pos_entry_side_c = None;
                self.pos_anchor_target_c = None;
                self.pos_hold_to_expiry = false;
                self.pending_taker_ctx = None;
                self.last_spot_fair_up = None;
                self.last_theta_tick = None;
                self.last_exit_sent_ns = i64::MIN / 2;
                self.last_taker_sent_ns = i64::MIN / 2;
                self.last_taker_fill_ns = i64::MIN / 2;
                self.active_shock_claim_ns = None;
                CoreAction::None
            }
            MarketEvent::PmusFeedReset { ts_ns } => {
                if self.cfg.primary_venue == Venue::Pmus {
                    self.on_primary_feed_reset(ts_ns)
                } else {
                    CoreAction::None
                }
            }
            MarketEvent::PmusBook { ts_ns, seq, book } => {
                if self.cfg.primary_venue == Venue::Pmus {
                    self.on_primary_book_event(ts_ns, seq, book)
                } else {
                    CoreAction::None
                }
            }
            MarketEvent::KalshiFeedReset { ts_ns } => {
                if self.cfg.primary_venue == Venue::Kalshi {
                    self.on_primary_feed_reset(ts_ns)
                } else {
                    CoreAction::None
                }
            }
            MarketEvent::KalshiPrimaryBook { ts_ns, seq, book } => {
                if self.cfg.primary_venue == Venue::Kalshi {
                    self.on_primary_book_event(ts_ns, seq, book)
                } else {
                    CoreAction::None
                }
            }
            MarketEvent::KalshiBook { ts_ns, close_s, up_ask_c, down_ask_c, mid_up_c } => {
                self.kalshi = Some((close_s, up_ask_c, down_ask_c));
                if self.shield.on_lead_tick(ts_ns, mid_up_c) && self.has_resting() {
                    return self.cancel_all(ts_ns, "kalshi_lead_jump");
                }
                CoreAction::None
            }
            MarketEvent::PublicTrade { ts_ns, qty, is_buy_up, is_donor } => {
                self.shield.on_trade(ts_ns, qty, is_buy_up, is_donor);
                if self.shield.regime(ts_ns) == FlowRegime::ToxicVeto && self.has_resting() {
                    return self.cancel_all(ts_ns, "vpin_toxicity_veto");
                }
                CoreAction::None
            }
            MarketEvent::FairTick { ts_ns, spine } => {
                if spine.brti_fair_up.is_finite() {
                    self.last_spot_fair_up = Some((ts_ns, spine.brti_fair_up));
                }
                self.on_fair(ts_ns, spine, None, None)
            }
            MarketEvent::DirectedFairTick { ts_ns, spine, allowed_side, impulse_delta_c } => {
                if spine.brti_fair_up.is_finite() {
                    self.last_spot_fair_up = Some((ts_ns, spine.brti_fair_up));
                }
                self.on_fair(ts_ns, spine, Some(allowed_side), Some(impulse_delta_c))
            }
            MarketEvent::TimerTick { ts_ns } => self.on_timer(ts_ns),
            MarketEvent::SpotFairUpdate { ts_ns, fair_up } => {
                if fair_up.is_finite() {
                    self.last_spot_fair_up = Some((ts_ns, fair_up.clamp(0.001, 0.999)));
                }
                if self.cfg.enable_edge_conv_exit && self.internal_pos.abs() >= 1.0 {
                    return self.on_timer(ts_ns);
                }
                CoreAction::None
            }
            MarketEvent::ThetaLeaderTick { ts_ns, fair_up, tte_s, allowed_side } => {
                if fair_up.is_finite() {
                    let clamped = fair_up.clamp(0.001, 0.999);
                    self.last_spot_fair_up = Some((ts_ns, clamped));
                    self.last_theta_tick = Some((ts_ns, clamped, tte_s, allowed_side));
                }
                self.on_theta_leader(ts_ns, fair_up, tte_s, allowed_side)
            }
        }
    }

    fn on_theta_leader(&mut self, ts_ns: i64, fair_up: f64, tte_s: f64, allowed_side: Side) -> CoreAction {
        if !self.cfg.enable_theta_sweep {
            return CoreAction::None;
        }
        let hb = self.check_reconcile_heartbeat(ts_ns);
        if hb != CoreAction::None {
            return hb;
        }
        let Some(book) = self.pmus_book else {
            return CoreAction::None;
        };
        if self.needs_book_resync || ts_ns - self.pmus_book_ns > self.cfg.max_book_age_ns {
            return CoreAction::None;
        }
        let (ioc_buy, ioc_sell) = self.inflight_qty(ts_ns);
        let eff_long = self.internal_pos + self.reserved_buy_qty + ioc_buy;
        let eff_short = self.internal_pos - self.reserved_sell_qty - ioc_sell;
        let worst_pos = if eff_long.abs() >= eff_short.abs() { eff_long } else { eff_short };
        if worst_pos.abs() >= 1.0 {
            return CoreAction::None;
        }
        let miss_retry_ns = (5 * NS).min(self.cfg.taker_cooldown_ns.max(0));
        if self.cfg.taker_cooldown_ns > 0
            && (ts_ns.saturating_sub(self.last_taker_fill_ns) < self.cfg.taker_cooldown_ns
                || ts_ns.saturating_sub(self.last_taker_sent_ns) < miss_retry_ns)
        {
            return CoreAction::None;
        }
        if let Some(intent) = eval_theta_leader_sweep(&self.cfg.theta_sweep, &self.cfg.taker, fair_up, &book, worst_pos, allowed_side) {
            if !self.try_claim_shock_lock(ts_ns) {
                return CoreAction::None;
            }
            if let Some(a) = self.spend(ts_ns, CoreAction::PlaceTaker(intent)) {
                let fair_side_c = if intent.side == Side::BuyUp { 100.0 * fair_up } else { 100.0 * (1.0 - fair_up) };
                self.pending_taker_ctx = Some(PendingTakerCtx { fair_side_c, unpriced_imp_c: intent.net_edge_c, tte_s });
                self.last_taker_sent_ns = ts_ns;
                self.track_ioc(ts_ns, intent.side, intent.qty);
                return a;
            }
            self.on_taker_ioc_unfilled();
        }
        CoreAction::None
    }

    fn on_timer(&mut self, ts_ns: i64) -> CoreAction {
        if self.cfg.taker_exit_after_ns <= 0 || self.internal_pos.abs() < 1.0 {
            return CoreAction::None;
        }
        let Some(opened_ns) = self.pos_opened_ns else {
            return CoreAction::None;
        };
        let age_ns = ts_ns.saturating_sub(opened_ns);
        if ts_ns.saturating_sub(self.last_exit_sent_ns) < NS {
            return CoreAction::None;
        }
        let Some(book) = self.pmus_book else {
            return CoreAction::None;
        };
        if self.needs_book_resync || ts_ns - self.pmus_book_ns > self.cfg.max_book_age_ns {
            return CoreAction::None;
        }
        if self.pos_hold_to_expiry {
            if age_ns < 400_000_000 {
                return CoreAction::None;
            }
            let crash_stop = match (self.last_spot_fair_up.filter(|(t, _)| ts_ns.saturating_sub(*t) <= 2 * NS), self.pos_anchor_target_c) {
                (Some((_, fair_up)), Some((_, entry_fair_c))) => {
                    let fair_side_c = if self.internal_pos > 0.0 { 100.0 * fair_up } else { 100.0 * (1.0 - fair_up) };
                    fair_side_c < entry_fair_c - 6.0
                }
                _ => false,
            };
            if !crash_stop {
                return CoreAction::None;
            }
        } else if self.cfg.enable_edge_conv_exit {
            if age_ns < 400_000_000 {
                return CoreAction::None;
            }
            let max_hold_ns = (2 * self.cfg.taker_exit_after_ns).max(4 * NS);
            let side_bid_c = if self.internal_pos > 0.0 { book.best_bid_c } else { 100.0 - book.best_ask_c };
            let should_exit = match self.last_spot_fair_up.filter(|(t, _)| ts_ns.saturating_sub(*t) <= 2 * NS) {
                Some((_, fair_up)) => {
                    let fair_side_c = if self.internal_pos > 0.0 { 100.0 * fair_up } else { 100.0 * (1.0 - fair_up) };
                    let target_side_c = match self.pos_anchor_target_c {
                        Some((target_base_c, entry_fair_c)) => target_base_c + (fair_side_c - entry_fair_c),
                        None => fair_side_c,
                    };
                    let entry_c = self.pos_entry_side_c.unwrap_or(target_side_c);
                    let take_profit = side_bid_c >= target_side_c - 0.5;
                    let stop_reversal = target_side_c < entry_c - 1.5;
                    let time_up = age_ns >= self.cfg.taker_exit_after_ns && ((target_side_c - side_bid_c) < 3.0 || age_ns >= max_hold_ns);
                    take_profit || stop_reversal || time_up
                }
                None => age_ns >= self.cfg.taker_exit_after_ns,
            };
            if !should_exit {
                return CoreAction::None;
            }
        } else if age_ns < self.cfg.taker_exit_after_ns {
            return CoreAction::None;
        }
        let slip = self.cfg.taker.slippage_c.max(0.0);
        let (side, limit_c) = if self.internal_pos > 0.0 {
            if !(1.0..=99.0).contains(&book.best_bid_c) {
                return CoreAction::None;
            }
            (Side::SellUp, (book.best_bid_c - slip).max(1.0))
        } else {
            if !(1.0..=99.0).contains(&book.best_ask_c) {
                return CoreAction::None;
            }
            (Side::BuyUp, (book.best_ask_c + slip).min(99.0))
        };
        let qty = self.internal_pos.abs();
        self.last_exit_sent_ns = ts_ns;
        let _ = self.tb.allow_cancel(ts_ns);
        self.track_ioc(ts_ns, side, qty);
        CoreAction::FlattenPmus(TakerOrderIntent { side, limit_c, qty, net_edge_c: 0.0 })
    }

    fn on_fill(&mut self, ts_ns: i64, venue: Venue, side: Side, price_up_c: f64, qty: f64, fee_usd: f64) -> CoreAction {
        if !(qty.is_finite() && qty > 0.0 && price_up_c.is_finite() && fee_usd.is_finite()) {
            return CoreAction::None;
        }
        let fee = fee_usd.max(0.0);
        let signed = if side == Side::BuyUp { qty } else { -qty };
        if venue != self.cfg.primary_venue {
            self.kalshi_pos += signed;
            self.kalshi_cash_usd -= signed * price_up_c / 100.0 + fee;
            return CoreAction::None;
        }
        let prev_pos = self.internal_pos;
        self.internal_pos += signed;
        if self.internal_pos.abs() < 1e-6 {
            self.pos_opened_ns = None;
            self.pos_entry_side_c = None;
            self.pos_anchor_target_c = None;
            self.pos_hold_to_expiry = false;
            self.pending_taker_ctx = None;
        } else if prev_pos.abs() < 1e-6 || prev_pos.signum() != self.internal_pos.signum() {
            self.active_shock_claim_ns = None;
            let entry_side_c = if self.internal_pos > 0.0 { price_up_c } else { 100.0 - price_up_c };
            self.pos_opened_ns = Some(ts_ns);
            self.pos_entry_side_c = Some(entry_side_c);
            if let Some(ctx) = self.pending_taker_ctx.take() {
                if self.cfg.taker.min_unpriced_impulse_c > 0.0 {
                    let target_base_c = (entry_side_c + ctx.unpriced_imp_c.max(2.0)).clamp(1.0, 99.0);
                    self.pos_anchor_target_c = Some((target_base_c, ctx.fair_side_c));
                } else {
                    self.pos_anchor_target_c = None;
                }
                if self.cfg.enable_endgame_hold && ctx.tte_s <= 40.0 && ctx.fair_side_c >= 72.0 {
                    self.pos_hold_to_expiry = true;
                    if self.pos_anchor_target_c.is_none() {
                        self.pos_anchor_target_c = Some((ctx.fair_side_c, ctx.fair_side_c));
                    }
                } else {
                    self.pos_hold_to_expiry = false;
                }
            } else {
                self.pos_anchor_target_c = None;
                self.pos_hold_to_expiry = false;
            }
            self.last_taker_fill_ns = ts_ns;
        }
        self.internal_cash_usd -= signed * price_up_c / 100.0 + fee;
        self.cum_pmus_fees_usd += fee;
        self.ratchet.on_fill_with_fee(side, price_up_c, qty, 100.0 * fee / qty);
        // Release the reservation this fill consumed (resting quote, then in-flight IOC).
        match side {
            Side::BuyUp => self.reserved_buy_qty = (self.reserved_buy_qty - qty).max(0.0),
            Side::SellUp => self.reserved_sell_qty = (self.reserved_sell_qty - qty).max(0.0),
        }
        let mut left = qty;
        for slot in self.inflight.iter_mut() {
            if let Some(mut f) = *slot {
                if f.side == side && left > 0.0 {
                    let take = f.qty.min(left);
                    f.qty -= take;
                    left -= take;
                    *slot = if f.qty > 1e-9 { Some(f) } else { None };
                }
            }
        }
        // A pair leg that filled (also one cancelled less than the grace period ago) must be completed.
        let leg = match (self.pair_leg, self.pair_cancelled) {
            (Some(l), _) if l.pmus_maker_side == side => {
                self.pair_leg = None;
                Some(l)
            }
            (_, Some((at, l))) if l.pmus_maker_side == side && ts_ns - at <= self.cfg.pair_cancel_grace_ns => {
                self.pair_cancelled = None;
                Some(l)
            }
            _ => None,
        };
        match leg {
            Some(l) => self.complete_pair(ts_ns, l, price_up_c, qty.min(l.qty)),
            None => CoreAction::None,
        }
    }

    /// Price the hedge from the Kalshi book NOW, not from the book seen when the leg was posted.
    fn complete_pair(&mut self, ts_ns: i64, leg: S6ArbIntent, fill_px_c: f64, qty: f64) -> CoreAction {
        let hedge_ask = self.kalshi.and_then(|(close_s, up, dn)| {
            if Some(close_s) != self.window_end_s {
                return None;
            }
            Some(if leg.pmus_maker_side == Side::BuyUp { dn } else { up })
        });
        // Cost of the completed pair per contract: PM US leg + Kalshi opposite leg + Kalshi taker fee.
        let pmus_cost = if leg.pmus_maker_side == Side::BuyUp { fill_px_c } else { 100.0 - fill_px_c };
        if let Some(ask) = hedge_ask.filter(|a| a.is_finite() && (1.0..=99.0).contains(a)) {
            let fee_c = 100.0 * kalshi_taker_fee_usd(ask / 100.0, qty) / qty;
            if pmus_cost + ask + fee_c <= 100.0 + self.cfg.pair_max_hedge_loss_c {
                let _ = self.tb.allow_cancel(ts_ns); // a hedge must never be starved by the order budget
                return CoreAction::PlacePairHedge { pmus_filled_side: leg.pmus_maker_side, limit_c: ask, qty };
            }
        }
        // No matching Kalshi book, or completing would lose too much: close the PM US leg at the touch.
        let flatten = match (self.pmus_book, leg.pmus_maker_side) {
            (Some(b), Side::BuyUp) if b.best_bid_c > 0.0 => {
                Some(TakerOrderIntent { side: Side::SellUp, limit_c: b.best_bid_c, qty, net_edge_c: b.best_bid_c - fill_px_c })
            }
            (Some(b), Side::SellUp) if b.best_ask_c < 100.0 => {
                Some(TakerOrderIntent { side: Side::BuyUp, limit_c: b.best_ask_c, qty, net_edge_c: fill_px_c - b.best_ask_c })
            }
            _ => None,
        };
        match flatten {
            Some(f) => {
                let _ = self.tb.allow_cancel(ts_ns);
                self.track_ioc(ts_ns, f.side, f.qty);
                CoreAction::FlattenPmus(f)
            }
            // Neither leg can be closed (no PM US book): stop, the operator must act.
            None => self.kill(RiskLatch::KilledPositionDrift),
        }
    }

    fn on_fair(&mut self, ts_ns: i64, spine: SpineInput, allowed_side: Option<Side>, impulse_delta_c: Option<f64>) -> CoreAction {
        let hb = self.check_reconcile_heartbeat(ts_ns);
        if hb != CoreAction::None {
            return hb;
        }
        let Some(book) = self.pmus_book else {
            return CoreAction::None;
        };
        if self.needs_book_resync || ts_ns - self.pmus_book_ns > self.cfg.max_book_age_ns {
            if self.has_resting() {
                return self.cancel_all(ts_ns, "stale_pmus_book");
            }
            return CoreAction::None;
        }
        let regime = self.shield.regime(ts_ns);
        let out = evaluate_spine(&self.cfg.spine, &spine);
        let (ioc_buy, ioc_sell) = self.inflight_qty(ts_ns);
        // Effective position: what we hold plus everything that could still fill.
        let eff_long = self.internal_pos + self.reserved_buy_qty + ioc_buy;
        let eff_short = self.internal_pos - self.reserved_sell_qty - ioc_sell;
        let worst_pos = if eff_long.abs() >= eff_short.abs() { eff_long } else { eff_short };

        if self.cfg.enable_tactics {
            if let Some(lock) = self.ratchet.eval_lock(&book, self.cfg.ratchet_min_lock_c, ts_ns) {
                if let Some(a) = self.spend(ts_ns, CoreAction::PlaceRatchetLock(lock)) {
                    self.track_ioc(ts_ns, lock.side, lock.qty);
                    return a;
                }
            }
            let known = if spine.tte_s.is_finite() && spine.tte_s > 0.0 && spine.tte_s <= 60.0 {
                (60.0 - spine.tte_s).clamp(0.0, 60.0) as usize
            } else {
                0
            };
            if let Some(eg) = eval_endgame_lock(&self.cfg.tactics, out.p_star_up, known, out.quarantined_meta, &book, worst_pos, ts_ns) {
                if let Some(a) = self.spend(ts_ns, CoreAction::PlaceTaker(eg)) {
                    self.track_ioc(ts_ns, eg.side, eg.qty);
                    return a;
                }
            }
            if let Some(mut sr) = eval_sweep_and_reload(&self.cfg.tactics, out.p_star_up, &book, worst_pos, ts_ns) {
                if regime == FlowRegime::ToxicVeto {
                    sr.reload_qty = 0.0;
                }
                if let Some(a) = self.spend(ts_ns, CoreAction::PlaceSweepReload(sr)) {
                    // The sweep cancels everything resting first, then reloads one side.
                    self.forget_resting(ts_ns);
                    self.track_ioc(ts_ns, sr.sweep.side, sr.sweep.qty);
                    if sr.reload_qty >= 1.0 {
                        match sr.reload_side {
                            Side::BuyUp => self.reserved_buy_qty += sr.reload_qty,
                            Side::SellUp => self.reserved_sell_qty += sr.reload_qty,
                        }
                    }
                    return a;
                }
            }
        }

        let miss_retry_ns = (10 * NS).min(self.cfg.taker_cooldown_ns.max(0));
        if self.cfg.enable_taker
            && (self.cfg.taker_cooldown_ns <= 0
                || (ts_ns.saturating_sub(self.last_taker_fill_ns) >= self.cfg.taker_cooldown_ns
                    && ts_ns.saturating_sub(self.last_taker_sent_ns) >= miss_retry_ns))
        {
            let unpriced_imp_c = impulse_delta_c.map(|imp_c| {
                let pre_book = self.book_at_or_before(ts_ns.saturating_sub(self.cfg.spot_lookback_ns.max(0)));
                let repriced_c = match (allowed_side, pre_book) {
                    (Some(Side::BuyUp), Some(pb)) => (book.best_ask_c - pb.best_ask_c).max(0.0),
                    (Some(Side::SellUp), Some(pb)) => ((100.0 - book.best_bid_c) - (100.0 - pb.best_bid_c)).max(0.0),
                    _ => 0.0,
                };
                (imp_c - repriced_c).max(0.0)
            });
            if let Some(intent) =
                eval_taker_snipe_impulse(&self.cfg.taker, out.p_star_up, &book, worst_pos, ts_ns, allowed_side, unpriced_imp_c)
            {
                if !self.try_claim_shock_lock(ts_ns) {
                    return CoreAction::None;
                }
                if let Some(a) = self.spend(ts_ns, CoreAction::PlaceTaker(intent)) {
                    let fair_side_c = if intent.side == Side::BuyUp { 100.0 * out.p_star_up } else { 100.0 * (1.0 - out.p_star_up) };
                    self.pending_taker_ctx = Some(PendingTakerCtx {
                        fair_side_c,
                        unpriced_imp_c: unpriced_imp_c.unwrap_or(intent.net_edge_c),
                        tte_s: spine.tte_s,
                    });
                    self.last_taker_sent_ns = ts_ns;
                    self.track_ioc(ts_ns, intent.side, intent.qty);
                    return a;
                }
                self.on_taker_ioc_unfilled();
            }
        }

        if self.cfg.enable_pair && regime != FlowRegime::ToxicVeto && self.pair_leg.is_none() {
            if let (Some((close_s, k_up, k_dn)), Some(end_s)) = (self.kalshi, self.window_end_s) {
                // Only the Kalshi market that closes at this PM US window's end can complete a pair (H3).
                if close_s == end_s {
                    let room = (self.cfg.maker.max_inventory - eff_long.abs().max(eff_short.abs())).max(0.0);
                    let qty = self.cfg.pair_qty.min(room);
                    if let Some(arb) = eval_s6_arb(&book, k_up, k_dn, qty, self.cfg.pair_min_lock_c) {
                        if let Some(a) = self.spend(ts_ns, CoreAction::PlacePairLeg(arb)) {
                            self.pair_leg = Some(arb);
                            match arb.pmus_maker_side {
                                Side::BuyUp => self.reserved_buy_qty += arb.qty,
                                Side::SellUp => self.reserved_sell_qty += arb.qty,
                            }
                            return a;
                        }
                    }
                }
            }
        }

        if self.cfg.enable_maker {
            if regime == FlowRegime::ToxicVeto {
                return if self.working.is_some() { self.cancel_all(ts_ns, "maker_toxic_regime") } else { CoreAction::None };
            }
            // Size the quote against filled inventory only; the old quote is cancelled in the same action.
            if let Some(mut quote) = eval_maker_quote(&self.cfg.maker, out.p_star_up, &book, self.internal_pos, regime) {
                let pair_buy = self.pair_leg.filter(|l| l.pmus_maker_side == Side::BuyUp).map_or(0.0, |l| l.qty);
                let pair_sell = self.pair_leg.filter(|l| l.pmus_maker_side == Side::SellUp).map_or(0.0, |l| l.qty);
                let room_buy = (self.cfg.maker.max_inventory - (self.internal_pos + ioc_buy + pair_buy)).max(0.0);
                let room_sell = (self.cfg.maker.max_inventory + (self.internal_pos - ioc_sell - pair_sell)).max(0.0);
                if quote.bid_c.is_some() {
                    quote.bid_size = quote.bid_size.min(room_buy);
                    if quote.bid_size < 1.0 {
                        quote.bid_c = None;
                        quote.bid_size = 0.0;
                    }
                }
                if quote.ask_c.is_some() {
                    quote.ask_size = quote.ask_size.min(room_sell);
                    if quote.ask_size < 1.0 {
                        quote.ask_c = None;
                        quote.ask_size = 0.0;
                    }
                }
                let same = self.working.is_some_and(|w| w.bid_c == quote.bid_c && w.ask_c == quote.ask_c);
                if same || (quote.bid_c.is_none() && quote.ask_c.is_none() && self.working.is_none()) {
                    return CoreAction::None;
                }
                let replace = self.working.is_some() || self.pair_leg.is_some();
                if let Some(a) = self.spend(ts_ns, CoreAction::PlaceMaker { quote, replace }) {
                    if replace {
                        self.forget_resting(ts_ns);
                    }
                    self.working = Some(quote);
                    self.reserved_buy_qty += quote.bid_size;
                    self.reserved_sell_qty += quote.ask_size;
                    self.resting_cancel_pending = false;
                    return a;
                }
            } else if self.working.is_some() {
                return self.cancel_all(ts_ns, "maker_no_edge");
            }
        }
        CoreAction::None
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::fair_spine::REBATE_CUTOFF_NS;

    const T0: i64 = REBATE_CUTOFF_NS - 3_600 * NS;

    fn spine(fair: f64, tte_s: f64, basis_c: f64) -> SpineInput {
        SpineInput {
            brti_fair_up: fair,
            delta_meta_logit: 0.0,
            delta_kalshi_logit: 0.0,
            delta_perp_logit: 0.0,
            tte_s,
            oracle_basis_abs_c: basis_c,
        }
    }

    fn book(bid: f64, ask: f64) -> BookTop {
        BookTop { best_bid_c: bid, best_ask_c: ask, bid_size: 500.0, ask_size: 500.0 }
    }

    fn all_on() -> CoreConfig {
        CoreConfig { enable_tactics: true, enable_taker: true, enable_maker: true, enable_pair: true, ..CoreConfig::default() }
    }

    #[test]
    fn engines_are_off_by_default() {
        let d = CoreConfig::default();
        assert!(!d.enable_tactics && !d.enable_taker && !d.enable_maker && !d.enable_pair);
        let mut core = ExecutionCore::new(d, T0);
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 1, seq: 1, book: book(48.0, 50.0) });
        assert_eq!(core.on_event(MarketEvent::FairTick { ts_ns: T0 + 2, spine: spine(0.70, 200.0, 0.0) }), CoreAction::None);
    }

    #[test]
    fn p1_funded_account_reconciles_against_its_first_balance() {
        let mut core = ExecutionCore::new(CoreConfig::default(), T0);
        let ok = |c: &mut ExecutionCore, t, cash| {
            c.on_event(MarketEvent::ReconcileSnapshot { ts_ns: t, venue: Venue::Pmus, venue_pos: 0.0, venue_cash_usd: cash })
        };
        assert_eq!(ok(&mut core, T0 + NS, 1250.50), CoreAction::None);
        assert_eq!(ok(&mut core, T0 + 2 * NS, 1250.40), CoreAction::None);
        assert_eq!(ok(&mut core, T0 + 3 * NS, 1240.0), CoreAction::EmergencyKill { latch: RiskLatch::KilledCashDrift });
    }

    #[test]
    fn p2_sequence_restart_cancels_and_uses_the_new_book() {
        let mut cfg = CoreConfig { enable_maker: true, ..CoreConfig::default() };
        cfg.maker.min_edge_c = 1.0;
        let mut core = ExecutionCore::new(cfg, T0);
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 1, seq: 1000, book: book(48.0, 52.0) });
        assert!(matches!(
            core.on_event(MarketEvent::FairTick { ts_ns: T0 + 2, spine: spine(0.50, 200.0, 0.0) }),
            CoreAction::PlaceMaker { .. }
        ));
        let act = core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 3, seq: 1, book: book(68.0, 72.0) });
        assert_eq!(act, CoreAction::CancelAll { reason: "pmus_ws_sequence_break" });
        match core.on_event(MarketEvent::FairTick { ts_ns: T0 + 4, spine: spine(0.70, 200.0, 0.0) }) {
            CoreAction::PlaceMaker { quote, .. } => assert!(quote.bid_c.unwrap() > 60.0, "priced off the new 68/72 book"),
            other => panic!("expected a fresh quote, got {other:?}"),
        }
    }

    #[test]
    fn p4_inflight_iocs_count_against_the_position_cap() {
        let mut core = ExecutionCore::new(CoreConfig { enable_taker: true, ..CoreConfig::default() }, T0);
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 1, seq: 1, book: book(48.0, 50.0) });
        let mut qty = 0.0;
        for i in 0..2000i64 {
            let ts = T0 + 2 + i * 1_000_000; // 1 kHz for 2 s, no fills come back
            if i % 400 == 0 {
                core.on_event(MarketEvent::PmusBook { ts_ns: ts, seq: 2 + i as u64 / 400, book: book(48.0, 50.0) });
            }
            if let CoreAction::PlaceTaker(t) = core.on_event(MarketEvent::FairTick { ts_ns: ts, spine: spine(0.56, 200.0, 0.0) }) {
                qty += t.qty;
            }
        }
        assert!(qty <= core.config().taker.max_inventory, "sent {qty} against a cap of {}", core.config().taker.max_inventory);
    }

    #[test]
    fn p5_stale_book_sends_nothing_new_and_cancels_resting() {
        let mut core = ExecutionCore::new(CoreConfig { enable_maker: true, ..CoreConfig::default() }, T0);
        core.on_event(MarketEvent::PmusBook { ts_ns: T0, seq: 1, book: book(48.0, 52.0) });
        assert!(matches!(
            core.on_event(MarketEvent::FairTick { ts_ns: T0 + 1, spine: spine(0.50, 200.0, 0.0) }),
            CoreAction::PlaceMaker { .. }
        ));
        core.on_event(MarketEvent::ReconcileSnapshot { ts_ns: T0 + 2 * NS, venue: Venue::Pmus, venue_pos: 0.0, venue_cash_usd: 0.0 });
        let act = core.on_event(MarketEvent::FairTick { ts_ns: T0 + 3 * NS, spine: spine(0.50, 200.0, 0.0) });
        assert_eq!(act, CoreAction::CancelAll { reason: "stale_pmus_book" });
        assert_eq!(core.on_event(MarketEvent::FairTick { ts_ns: T0 + 3 * NS + 1, spine: spine(0.50, 200.0, 0.0) }), CoreAction::None);
    }

    #[test]
    fn p7_each_request_costs_a_token() {
        let q =
            MakerQuoteIntent { bid_c: Some(48.0), ask_c: Some(52.0), bid_size: 1.0, ask_size: 1.0, lr_score_bid: 0.0, lr_score_ask: 0.0 };
        assert_eq!(CoreAction::PlaceMaker { quote: q, replace: true }.requests(), 3);
    }

    #[test]
    fn p10_endgame_waits_out_the_oracle_quarantine() {
        let mut core = ExecutionCore::new(CoreConfig { enable_tactics: true, ..CoreConfig::default() }, T0);
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 1, seq: 1, book: book(48.0, 50.0) });
        let act = core.on_event(MarketEvent::FairTick { ts_ns: T0 + 2, spine: spine(0.80, 25.0, 5.0) });
        assert!(!matches!(act, CoreAction::PlaceTaker(t) if t.qty == 75.0), "endgame fired under quarantine: {act:?}");
    }

    #[test]
    fn p12_a_changed_quote_replaces_the_old_one() {
        let mut core = ExecutionCore::new(CoreConfig { enable_maker: true, ..CoreConfig::default() }, T0);
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 1, seq: 1, book: book(30.0, 70.0) });
        let mut replaced = 0;
        for i in 0..20i64 {
            let ts = T0 + 2 + i * 50_000_000;
            if let CoreAction::PlaceMaker { replace, .. } =
                core.on_event(MarketEvent::FairTick { ts_ns: ts, spine: spine(0.60 - 0.01 * i as f64, 200.0, 0.0) })
            {
                replaced += usize::from(replace);
            }
            assert!(core.reserved_buy_qty <= core.config().maker.quote_size + 1e-9, "only one bid may rest at a time");
        }
        assert!(replaced > 5);
    }

    fn pair_core() -> ExecutionCore {
        let mut core = ExecutionCore::new(CoreConfig { enable_pair: true, ..CoreConfig::default() }, T0);
        core.on_event(MarketEvent::WindowReset { end_s: 1_800_000_000 });
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 10, seq: 1, book: book(44.0, 46.0) });
        core
    }

    #[test]
    fn h3_pair_needs_the_kalshi_market_closing_with_the_window() {
        let mut core = pair_core();
        core.on_event(MarketEvent::KalshiBook {
            ts_ns: T0 + 20,
            close_s: 1_800_000_000 - 600,
            up_ask_c: 55.0,
            down_ask_c: 50.0,
            mid_up_c: 52.0,
        });
        assert_eq!(core.on_event(MarketEvent::FairTick { ts_ns: T0 + 30, spine: spine(0.50, 120.0, 0.0) }), CoreAction::None);
        core.on_event(MarketEvent::KalshiBook { ts_ns: T0 + 40, close_s: 1_800_000_000, up_ask_c: 55.0, down_ask_c: 50.0, mid_up_c: 52.0 });
        assert!(matches!(
            core.on_event(MarketEvent::FairTick { ts_ns: T0 + 50, spine: spine(0.50, 120.0, 0.0) }),
            CoreAction::PlacePairLeg(_)
        ));
    }

    #[test]
    fn p14_hedge_is_priced_at_fill_time_and_flattens_when_too_dear() {
        let mut core = pair_core();
        core.on_event(MarketEvent::KalshiBook { ts_ns: T0 + 20, close_s: 1_800_000_000, up_ask_c: 55.0, down_ask_c: 50.0, mid_up_c: 52.0 });
        assert!(matches!(
            core.on_event(MarketEvent::FairTick { ts_ns: T0 + 30, spine: spine(0.50, 120.0, 0.0) }),
            CoreAction::PlacePairLeg(_)
        ));
        for (i, dn) in (51..=62).enumerate() {
            core.on_event(MarketEvent::KalshiBook {
                ts_ns: T0 + 40 + i as i64,
                close_s: 1_800_000_000,
                up_ask_c: 105.0 - dn as f64,
                down_ask_c: dn as f64,
                mid_up_c: 51.0 - i as f64,
            });
        }
        let act = core.on_event(MarketEvent::Fill {
            ts_ns: T0 + 100,
            venue: Venue::Pmus,
            side: Side::BuyUp,
            price_up_c: 44.0,
            qty: 25.0,
            fee_usd: 0.0,
        });
        assert!(matches!(act, CoreAction::FlattenPmus(f) if f.side == Side::SellUp), "44 + 62 > 100 + 2: flatten, got {act:?}");
    }

    #[test]
    fn p14_cheap_hedge_uses_the_current_ask() {
        let mut core = pair_core();
        core.on_event(MarketEvent::KalshiBook { ts_ns: T0 + 20, close_s: 1_800_000_000, up_ask_c: 55.0, down_ask_c: 50.0, mid_up_c: 52.0 });
        core.on_event(MarketEvent::FairTick { ts_ns: T0 + 30, spine: spine(0.50, 120.0, 0.0) });
        core.on_event(MarketEvent::KalshiBook { ts_ns: T0 + 40, close_s: 1_800_000_000, up_ask_c: 54.0, down_ask_c: 51.0, mid_up_c: 51.5 });
        let act = core.on_event(MarketEvent::Fill {
            ts_ns: T0 + 50,
            venue: Venue::Pmus,
            side: Side::BuyUp,
            price_up_c: 44.0,
            qty: 25.0,
            fee_usd: 0.0,
        });
        assert_eq!(act, CoreAction::PlacePairHedge { pmus_filled_side: Side::BuyUp, limit_c: 51.0, qty: 25.0 });
    }

    #[test]
    fn p15_fill_after_cancel_is_still_completed() {
        let mut core = pair_core();
        core.on_event(MarketEvent::KalshiBook { ts_ns: T0 + 20, close_s: 1_800_000_000, up_ask_c: 55.0, down_ask_c: 50.0, mid_up_c: 52.0 });
        core.on_event(MarketEvent::FairTick { ts_ns: T0 + 30, spine: spine(0.50, 120.0, 0.0) });
        let cancel = core.on_event(MarketEvent::KalshiBook {
            ts_ns: T0 + 40,
            close_s: 1_800_000_000,
            up_ask_c: 51.0,
            down_ask_c: 49.0,
            mid_up_c: 48.0,
        });
        assert!(matches!(cancel, CoreAction::CancelAll { .. }));
        let act = core.on_event(MarketEvent::Fill {
            ts_ns: T0 + 41,
            venue: Venue::Pmus,
            side: Side::BuyUp,
            price_up_c: 44.0,
            qty: 25.0,
            fee_usd: 0.0,
        });
        assert!(matches!(act, CoreAction::PlacePairHedge { .. } | CoreAction::FlattenPmus(_)), "late fill left naked: {act:?}");
    }

    #[test]
    fn drift_kill_is_permanent() {
        let mut core = ExecutionCore::new(all_on(), T0);
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 1, seq: 1, book: book(48.0, 50.0) });
        assert_eq!(
            core.on_event(MarketEvent::ReconcileSnapshot { ts_ns: T0 + NS, venue: Venue::Pmus, venue_pos: 2.0, venue_cash_usd: 0.0 }),
            CoreAction::EmergencyKill { latch: RiskLatch::KilledPositionDrift }
        );
        assert_eq!(
            core.on_event(MarketEvent::FairTick { ts_ns: T0 + 2 * NS, spine: spine(0.55, 120.0, 0.0) }),
            CoreAction::EmergencyKill { latch: RiskLatch::KilledPositionDrift }
        );
    }

    #[test]
    fn taker_auto_ioc_exit_flattens_after_time_stop() {
        let cfg = CoreConfig { enable_taker: true, taker_exit_after_ns: 2 * NS, ..CoreConfig::default() };
        let mut core = ExecutionCore::new(cfg, T0);
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 1, seq: 1, book: book(50.0, 52.0) });
        core.on_event(MarketEvent::Fill {
            ts_ns: T0 + 10,
            venue: Venue::Pmus,
            side: Side::BuyUp,
            price_up_c: 52.0,
            qty: 25.0,
            fee_usd: 0.13,
        });

        // Before 2s elapsed: hold position.
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + NS, seq: 2, book: book(55.0, 57.0) });
        assert_eq!(core.on_event(MarketEvent::TimerTick { ts_ns: T0 + NS }), CoreAction::None);

        // At +2s: auto-IOC FlattenPmus at live best_bid_c (56.0) for full 25 contracts!
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 2 * NS + 10, seq: 3, book: book(56.0, 58.0) });
        match core.on_event(MarketEvent::TimerTick { ts_ns: T0 + 2 * NS + 10 }) {
            CoreAction::FlattenPmus(intent) => {
                assert_eq!(intent.side, Side::SellUp);
                assert!((intent.limit_c - 56.0).abs() < 1e-9);
                assert!((intent.qty - 25.0).abs() < 1e-9);
            }
            other => panic!("expected FlattenPmus, got {other:?}"),
        }

        // After exit fill flattens position, further ticks do nothing.
        core.on_event(MarketEvent::Fill {
            ts_ns: T0 + 2 * NS + 50,
            venue: Venue::Pmus,
            side: Side::SellUp,
            price_up_c: 56.0,
            qty: 25.0,
            fee_usd: 0.13,
        });
        assert_eq!(core.on_event(MarketEvent::TimerTick { ts_ns: T0 + 5 * NS }), CoreAction::None);
    }

    #[test]
    fn p1b_short_no_position_reconciles_pmus_buying_power_collateral() {
        let mut core = ExecutionCore::new(CoreConfig { enable_taker: true, ..CoreConfig::default() }, T0);
        // Initial venue balance: $250.00 flat.
        assert_eq!(
            core.on_event(MarketEvent::ReconcileSnapshot { ts_ns: T0 + 1, venue: Venue::Pmus, venue_pos: 0.0, venue_cash_usd: 250.0 }),
            CoreAction::None
        );
        // BuyShort 25 No @ 48c (equivalent to SellUp @ 52c), upfront fee $0.43:
        // PM US buyingPower drops by 25 * $0.48 + $0.43 = $12.43 -> $237.57, netPositionDecimal = -25.0.
        core.on_event(MarketEvent::Fill {
            ts_ns: T0 + 100,
            venue: Venue::Pmus,
            side: Side::SellUp,
            price_up_c: 52.0,
            qty: 25.0,
            fee_usd: 0.43,
        });
        assert_eq!(
            core.on_event(MarketEvent::ReconcileSnapshot { ts_ns: T0 + NS, venue: Venue::Pmus, venue_pos: -25.0, venue_cash_usd: 237.57 }),
            CoreAction::None
        );
        assert_eq!(core.risk_latch(), RiskLatch::Armed);
    }

    #[test]
    fn directed_fair_tick_never_trades_against_impulse_direction() {
        let mut core = ExecutionCore::new(CoreConfig { enable_taker: true, ..CoreConfig::default() }, T0);
        // Book is 48/50, fair is 0.40 (below bid), so an undirected tick would SellUp @ 48c.
        // With allowed_side = BuyUp (because Coinbase spiked UP), SellUp MUST be vetoed.
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 1, seq: 1, book: book(48.0, 50.0) });
        let act = core.on_event(MarketEvent::DirectedFairTick {
            ts_ns: T0 + 2,
            spine: spine(0.40, 150.0, 0.0),
            allowed_side: Side::BuyUp,
            impulse_delta_c: 5.0,
        });
        assert_eq!(act, CoreAction::None);
    }

    #[test]
    fn p1c_inline_70pct_rebate_at_q300_reconciles_while_downside_shortfall_kills() {
        let mut core = ExecutionCore::new(CoreConfig { enable_taker: true, ..CoreConfig::default() }, T0);
        core.on_event(MarketEvent::ReconcileSnapshot { ts_ns: T0 + 1, venue: Venue::Pmus, venue_pos: 0.0, venue_cash_usd: 1000.0 });
        // Round-trip 300 shares @ 50c with $10.42 upfront billed fees, but venue credited 70% rebate ($7.29) inline:
        core.on_event(MarketEvent::Fill {
            ts_ns: T0 + 10,
            venue: Venue::Pmus,
            side: Side::BuyUp,
            price_up_c: 50.0,
            qty: 300.0,
            fee_usd: 5.21,
        });
        core.on_event(MarketEvent::Fill {
            ts_ns: T0 + 20,
            venue: Venue::Pmus,
            side: Side::SellUp,
            price_up_c: 54.0,
            qty: 300.0,
            fee_usd: 5.19,
        });
        // Expected upfront cash = 1000 + 12.00 - 10.40 = 1001.60; inline-rebated venue cash = 1001.60 + 7.28 = 1008.88.
        assert_eq!(
            core.on_event(MarketEvent::ReconcileSnapshot { ts_ns: T0 + NS, venue: Venue::Pmus, venue_pos: 0.0, venue_cash_usd: 1008.88 }),
            CoreAction::None
        );
        // Any unexpected downside cash loss > $1.00 ($999.00 vs $1001.60 expected) STILL kills immediately!
        assert!(matches!(
            core.on_event(MarketEvent::ReconcileSnapshot {
                ts_ns: T0 + 2 * NS,
                venue: Venue::Pmus,
                venue_pos: 0.0,
                venue_cash_usd: 999.00
            }),
            CoreAction::EmergencyKill { latch: RiskLatch::KilledCashDrift }
        ));
    }

    #[test]
    fn taker_cooldown_only_arms_when_order_actually_fires() {
        let mut cfg = CoreConfig { enable_taker: true, taker_cooldown_ns: 60 * NS, ..CoreConfig::default() };
        cfg.taker.adverse_buffer_c = 3.0;
        let mut core = ExecutionCore::new(cfg, T0);
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 1, seq: 1, book: book(48.0, 50.0) });
        // Rejected tick (insufficient edge: fair 0.51 vs 50c ask) must NOT arm the 60s trade cooldown.
        assert_eq!(
            core.on_event(MarketEvent::DirectedFairTick {
                ts_ns: T0 + 2,
                spine: spine(0.51, 150.0, 0.0),
                allowed_side: Side::BuyUp,
                impulse_delta_c: 1.0,
            }),
            CoreAction::None
        );
        // 5s later (with fresh book & reconcile heartbeat), real breakout (fair 0.58 vs 50c ask) MUST still fire!
        core.on_event(MarketEvent::ReconcileSnapshot { ts_ns: T0 + 4 * NS, venue: Venue::Pmus, venue_pos: 0.0, venue_cash_usd: 100.0 });
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 5 * NS - 1, seq: 2, book: book(48.0, 50.0) });
        assert!(matches!(
            core.on_event(MarketEvent::DirectedFairTick {
                ts_ns: T0 + 5 * NS,
                spine: spine(0.58, 145.0, 0.0),
                allowed_side: Side::BuyUp,
                impulse_delta_c: 8.0,
            }),
            CoreAction::PlaceTaker(_)
        ));
        // 4s later (inside 10s miss retry debounce), another breakout is suppressed.
        core.on_event(MarketEvent::ReconcileSnapshot { ts_ns: T0 + 8 * NS, venue: Venue::Pmus, venue_pos: 0.0, venue_cash_usd: 100.0 });
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 9 * NS - 1, seq: 3, book: book(48.0, 50.0) });
        assert_eq!(
            core.on_event(MarketEvent::DirectedFairTick {
                ts_ns: T0 + 9 * NS,
                spine: spine(0.62, 141.0, 0.0),
                allowed_side: Side::BuyUp,
                impulse_delta_c: 8.0,
            }),
            CoreAction::None
        );
        // 11s after an UNFILLED IOC miss (still inside 60s full cooldown), bot MUST re-arm and fire again!
        core.on_event(MarketEvent::ReconcileSnapshot { ts_ns: T0 + 12 * NS, venue: Venue::Pmus, venue_pos: 0.0, venue_cash_usd: 100.0 });
        core.on_event(MarketEvent::ReconcileSnapshot { ts_ns: T0 + 15 * NS, venue: Venue::Pmus, venue_pos: 0.0, venue_cash_usd: 100.0 });
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 16 * NS - 1, seq: 4, book: book(48.0, 50.0) });
        assert!(matches!(
            core.on_event(MarketEvent::DirectedFairTick {
                ts_ns: T0 + 16 * NS,
                spine: spine(0.62, 134.0, 0.0),
                allowed_side: Side::BuyUp,
                impulse_delta_c: 8.0,
            }),
            CoreAction::PlaceTaker(_)
        ));
        // Once an opening FILL arrives, the full 60s cooldown arms (suppressed even 15s later after flat!).
        core.on_event(MarketEvent::Fill {
            ts_ns: T0 + 16 * NS + 10,
            venue: Venue::Pmus,
            side: Side::BuyUp,
            price_up_c: 50.0,
            qty: 10.0,
            fee_usd: 0.17,
        });
        core.on_event(MarketEvent::Fill {
            ts_ns: T0 + 18 * NS,
            venue: Venue::Pmus,
            side: Side::SellUp,
            price_up_c: 55.0,
            qty: 10.0,
            fee_usd: 0.17,
        });
        for k in (20..=32).step_by(4) {
            core.on_event(MarketEvent::ReconcileSnapshot {
                ts_ns: T0 + k * NS,
                venue: Venue::Pmus,
                venue_pos: 0.0,
                venue_cash_usd: 100.16,
            });
        }
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 32 * NS, seq: 5, book: book(48.0, 50.0) });
        assert_eq!(
            core.on_event(MarketEvent::DirectedFairTick {
                ts_ns: T0 + 32 * NS + 1,
                spine: spine(0.64, 118.0, 0.0),
                allowed_side: Side::BuyUp,
                impulse_delta_c: 8.0,
            }),
            CoreAction::None
        );
    }

    #[test]
    fn edge_conv_takes_profit_early_stops_reversals_and_extends_momentum_to_4s() {
        let cfg = CoreConfig { enable_taker: true, taker_exit_after_ns: 2 * NS, enable_edge_conv_exit: true, ..CoreConfig::default() };
        let mut core = ExecutionCore::new(cfg, T0);

        // 1) Early take-profit (>= 400ms) when PM US bid catches up to fair_up - 0.5c:
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 1, seq: 1, book: book(48.0, 50.0) });
        let _ = core.on_event(MarketEvent::DirectedFairTick {
            ts_ns: T0 + 2,
            spine: spine(0.56, 180.0, 0.0),
            allowed_side: Side::BuyUp,
            impulse_delta_c: 6.0,
        });
        core.on_event(MarketEvent::Fill {
            ts_ns: T0 + 10,
            venue: Venue::Pmus,
            side: Side::BuyUp,
            price_up_c: 50.0,
            qty: 15.0,
            fee_usd: 0.08,
        });
        // At +250ms (< 400ms min hold), even converged book does not exit yet.
        assert_eq!(core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 250_000_000, seq: 2, book: book(56.0, 58.0) }), CoreAction::None);
        // At +550ms, converged book (bid 55.6 >= 56.0 - 0.5) triggers immediate FlattenPmus!
        assert!(matches!(
            core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 550_000_000, seq: 3, book: book(55.6, 57.6) }),
            CoreAction::FlattenPmus(t) if t.side == Side::SellUp && (t.qty - 15.0).abs() < 1e-9
        ));
        core.on_event(MarketEvent::Fill {
            ts_ns: T0 + 560_000_000,
            venue: Venue::Pmus,
            side: Side::SellUp,
            price_up_c: 55.6,
            qty: 15.0,
            fee_usd: 0.08,
        });

        // 2) Momentum extension to 4.0s while fair_side_c - side_bid_c >= 3.0c:
        let t1 = T0 + 10 * NS;
        core.on_event(MarketEvent::PmusBook { ts_ns: t1, seq: 4, book: book(49.0, 51.0) });
        core.on_event(MarketEvent::SpotFairUpdate { ts_ns: t1, fair_up: 0.60 });
        core.on_event(MarketEvent::Fill {
            ts_ns: t1 + 10,
            venue: Venue::Pmus,
            side: Side::BuyUp,
            price_up_c: 51.0,
            qty: 15.0,
            fee_usd: 0.08,
        });
        // At +2.1s, book bid is 55c while spot fair is still 60c (5.0c remaining edge >= 3.0c) -> hold!
        core.on_event(MarketEvent::SpotFairUpdate { ts_ns: t1 + 2_100_000_000, fair_up: 0.60 });
        assert_eq!(core.on_event(MarketEvent::PmusBook { ts_ns: t1 + 2_100_000_000, seq: 5, book: book(55.0, 57.0) }), CoreAction::None);
        assert_eq!(core.on_event(MarketEvent::TimerTick { ts_ns: t1 + 2_100_000_000 }), CoreAction::None);
        // At +3.5s, still inside 4.0s momentum extension -> hold; then at +4.05s (max_hold_ns = 4s), TimerTick exits!
        assert_eq!(core.on_event(MarketEvent::SpotFairUpdate { ts_ns: t1 + 3_500_000_000, fair_up: 0.60 }), CoreAction::None);
        assert_eq!(core.on_event(MarketEvent::PmusBook { ts_ns: t1 + 3_500_000_000, seq: 6, book: book(55.0, 57.0) }), CoreAction::None);
        assert!(matches!(core.on_event(MarketEvent::TimerTick { ts_ns: t1 + 4_050_000_000 }), CoreAction::FlattenPmus(_)));
        core.on_event(MarketEvent::Fill {
            ts_ns: t1 + 4_060_000_000,
            venue: Venue::Pmus,
            side: Side::SellUp,
            price_up_c: 55.0,
            qty: 15.0,
            fee_usd: 0.08,
        });

        // 3) Reversal stop on Short Up (No bought @ 52c -> entry_side_c = 52c, price_up_c = 48c):
        let t2 = T0 + 20 * NS;
        core.on_event(MarketEvent::PmusBook { ts_ns: t2, seq: 7, book: book(48.0, 50.0) });
        core.on_event(MarketEvent::SpotFairUpdate { ts_ns: t2, fair_up: 0.42 }); // fair_no = 58c
        core.on_event(MarketEvent::Fill {
            ts_ns: t2 + 10,
            venue: Venue::Pmus,
            side: Side::SellUp,
            price_up_c: 48.0,
            qty: 15.0,
            fee_usd: 0.08,
        });
        // At +700ms, BTC snaps back up so fair_up jumps to 0.50 (fair_no = 50.0c < 52.0 - 1.5 = 50.5c) -> immediate stop!
        core.on_event(MarketEvent::PmusBook { ts_ns: t2 + 700_000_000, seq: 8, book: book(49.0, 51.0) });
        assert!(matches!(
            core.on_event(MarketEvent::SpotFairUpdate { ts_ns: t2 + 700_000_000, fair_up: 0.50 }),
            CoreAction::FlattenPmus(t) if t.side == Side::BuyUp && (t.limit_c - 51.0).abs() < 1e-9
        ));
    }

    #[test]
    fn unpriced_impulse_vetoes_phantom_wing_edge_repriced_books_and_anchors_exit() {
        let mut cfg = CoreConfig {
            enable_taker: true,
            taker_exit_after_ns: 2 * NS,
            enable_edge_conv_exit: true,
            spot_lookback_ns: 500_000_000,
            ..CoreConfig::default()
        };
        cfg.taker.adverse_buffer_c = 3.0;
        cfg.taker.min_entry_c = 25.0;
        cfg.taker.max_entry_c = 75.0;
        cfg.taker.max_spread_c = 3.0;
        cfg.taker.min_unpriced_impulse_c = 2.5;
        let mut core = ExecutionCore::new(cfg, T0);

        // Case A (0040z live bug): YES is 70/72 (NO ask = 30c), static fair_up = 0.56 (NO fair = 44c, +14c phantom edge!),
        // but actual 500ms impulse only shifted fair by 1.2c -> MUST BE VETOED!
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 10_000_000, seq: 1, book: book(70.0, 72.0) });
        assert_eq!(
            core.on_event(MarketEvent::DirectedFairTick {
                ts_ns: T0 + 500_000_000,
                spine: spine(0.56, 170.0, 0.0),
                allowed_side: Side::SellUp,
                impulse_delta_c: 1.2,
            }),
            CoreAction::None
        );

        // Case B (wide spread > 3.0c): book 46/51 (5c spread) -> VETOED even on 6c impulse!
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 600_000_000, seq: 2, book: book(46.0, 51.0) });
        assert_eq!(
            core.on_event(MarketEvent::DirectedFairTick {
                ts_ns: T0 + 650_000_000,
                spine: spine(0.60, 169.0, 0.0),
                allowed_side: Side::BuyUp,
                impulse_delta_c: 6.0,
            }),
            CoreAction::None
        );

        // Case C (already repriced book): 500ms ago ask was 50c; now ask is 54c (+4c already repriced!), impulse was 5.0c
        // -> unpriced_imp_c = 1.0c < 2.5c -> VETOED!
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + NS, seq: 3, book: book(48.0, 50.0) });
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + NS + 500_000_000, seq: 4, book: book(52.0, 54.0) });
        assert_eq!(
            core.on_event(MarketEvent::DirectedFairTick {
                ts_ns: T0 + NS + 510_000_000,
                spine: spine(0.60, 165.0, 0.0),
                allowed_side: Side::BuyUp,
                impulse_delta_c: 5.0,
            }),
            CoreAction::None
        );

        // Case D (genuine stale book): 500ms ago ask was 54c and is STILL 54c while impulse_delta_c = 4.0c (static fair = 65c):
        // -> fires BuyUp AND anchors exit target at 54 + 4.0 = 58.0c (NOT 65.0c!), so bid=57.6c at +600ms takes profit immediately!
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 2 * NS + 100_000_000, seq: 5, book: book(52.0, 54.0) });
        assert!(matches!(
            core.on_event(MarketEvent::DirectedFairTick {
                ts_ns: T0 + 2 * NS + 110_000_000,
                spine: spine(0.65, 160.0, 0.0),
                allowed_side: Side::BuyUp,
                impulse_delta_c: 4.0,
            }),
            CoreAction::PlaceTaker(t) if t.side == Side::BuyUp
        ));
        core.on_event(MarketEvent::Fill {
            ts_ns: T0 + 2 * NS + 120_000_000,
            venue: Venue::Pmus,
            side: Side::BuyUp,
            price_up_c: 54.0,
            qty: 15.0,
            fee_usd: 0.08,
        });
        assert!(matches!(
            core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 2 * NS + 700_000_000, seq: 6, book: book(57.6, 59.6) }),
            CoreAction::FlattenPmus(t) if t.side == Side::SellUp
        ));
    }

    #[test]
    fn endgame_hold_and_positive_settlement_inflow_ratchet_work_cleanly() {
        let mut cfg = CoreConfig {
            enable_taker: true,
            taker_exit_after_ns: 2 * NS,
            enable_edge_conv_exit: true,
            enable_endgame_hold: true,
            max_cash_drift_usd: 1.0,
            allow_positive_cash_inflow: true,
            ..CoreConfig::default()
        };
        cfg.taker.adverse_buffer_c = 3.0;
        cfg.taker.min_unpriced_impulse_c = 3.0;
        let mut core = ExecutionCore::new(cfg, T0);

        // Initial cash $68.00; prior window settles +$12.00 -> cash jumps to $80.00 (ratchets floor up, no false kill!).
        assert_eq!(
            core.on_event(MarketEvent::ReconcileSnapshot { ts_ns: T0 + 1, venue: Venue::Pmus, venue_pos: 0.0, venue_cash_usd: 68.0 }),
            CoreAction::None
        );
        assert_eq!(
            core.on_event(MarketEvent::ReconcileSnapshot { ts_ns: T0 + NS, venue: Venue::Pmus, venue_pos: 0.0, venue_cash_usd: 80.0 }),
            CoreAction::None
        );

        // Final-40s decisive snipe (tte=30s, fair_up=0.78 >= 0.72, unpriced_imp=6c) holds past +2s and +4.5s for $1 settlement!
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 2 * NS, seq: 1, book: book(68.0, 70.0) });
        assert!(matches!(
            core.on_event(MarketEvent::DirectedFairTick {
                ts_ns: T0 + 2 * NS + 500_000_000,
                spine: spine(0.78, 30.0, 0.0),
                allowed_side: Side::BuyUp,
                impulse_delta_c: 6.0,
            }),
            CoreAction::PlaceTaker(_)
        ));
        core.on_event(MarketEvent::Fill {
            ts_ns: T0 + 2 * NS + 520_000_000,
            venue: Venue::Pmus,
            side: Side::BuyUp,
            price_up_c: 70.0,
            qty: 12.0,
            fee_usd: 0.11,
        });
        core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 7 * NS, seq: 2, book: book(78.0, 80.0) });
        core.on_event(MarketEvent::SpotFairUpdate { ts_ns: T0 + 7 * NS, fair_up: 0.79 });
        assert_eq!(core.on_event(MarketEvent::TimerTick { ts_ns: T0 + 7 * NS }), CoreAction::None);

        // And because the high-water floor ratcheted up to $79.00, an unexpected -$3.00 drop below expected cash STILL kills!
        assert!(matches!(
            core.on_event(MarketEvent::ReconcileSnapshot { ts_ns: T0 + 8 * NS, venue: Venue::Pmus, venue_pos: 12.0, venue_cash_usd: 67.0 }),
            CoreAction::EmergencyKill { latch: RiskLatch::KilledCashDrift }
        ));
    }

    #[test]
    fn shared_shock_lock_dedups_siblings_and_releases_on_unfilled_ioc() {
        let dir = std::env::temp_dir().join(format!("doppel-shock-lock-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let lock_file = dir.join("shock-btc.lock");

        let mut cfg = CoreConfig { enable_taker: true, shock_lock_cooldown_ns: 10 * NS, ..CoreConfig::default() };
        cfg.taker.adverse_buffer_c = 2.0;
        cfg.taker.min_unpriced_impulse_c = 2.5;

        let mut core_5m = ExecutionCore::new(cfg, T0).with_shock_lock(Some(lock_file.clone()));
        let mut core_15m = ExecutionCore::new(cfg, T0).with_shock_lock(Some(lock_file.clone()));

        core_5m.on_event(MarketEvent::PmusBook { ts_ns: T0 + 1, seq: 1, book: book(48.0, 50.0) });
        core_15m.on_event(MarketEvent::PmusBook { ts_ns: T0 + 1, seq: 1, book: book(48.0, 50.0) });

        // 1) 5m wins at t0 -> 15m suppressed at t0 + 3ms -> 15m allowed at t0 + 11s.
        assert!(matches!(
            core_5m.on_event(MarketEvent::DirectedFairTick {
                ts_ns: T0 + 100_000_000,
                spine: spine(0.60, 150.0, 0.0),
                allowed_side: Side::BuyUp,
                impulse_delta_c: 5.0,
            }),
            CoreAction::PlaceTaker(_)
        ));
        assert_eq!(
            core_15m.on_event(MarketEvent::DirectedFairTick {
                ts_ns: T0 + 103_000_000,
                spine: spine(0.60, 450.0, 0.0),
                allowed_side: Side::BuyUp,
                impulse_delta_c: 5.0,
            }),
            CoreAction::None
        );

        // 2) If 5m's IOC returns unfilled (0 shares), release drops the lock so 15m succeeds at +50ms and commits via Fill!
        core_5m.on_taker_ioc_unfilled();
        assert!(matches!(
            core_15m.on_event(MarketEvent::DirectedFairTick {
                ts_ns: T0 + 150_000_000,
                spine: spine(0.60, 450.0, 0.0),
                allowed_side: Side::BuyUp,
                impulse_delta_c: 5.0,
            }),
            CoreAction::PlaceTaker(_)
        ));
        assert_eq!(
            core_15m.on_event(MarketEvent::Fill {
                ts_ns: T0 + 151_000_000,
                venue: Venue::Pmus,
                side: Side::BuyUp,
                price_up_c: 50.0,
                qty: 10.0,
                fee_usd: 0.05,
            }),
            CoreAction::None
        );

        // 3) While 15m holds the committed lock, another attempt at +3ms is blocked, then +11s succeeds cleanly!
        assert_eq!(
            core_5m.on_event(MarketEvent::DirectedFairTick {
                ts_ns: T0 + 153_000_000,
                spine: spine(0.60, 150.0, 0.0),
                allowed_side: Side::BuyUp,
                impulse_delta_c: 5.0,
            }),
            CoreAction::None
        );
        for sec in [4, 8, 11] {
            assert_eq!(
                core_5m.on_event(MarketEvent::ReconcileSnapshot {
                    ts_ns: T0 + sec * NS,
                    venue: Venue::Pmus,
                    venue_pos: 0.0,
                    venue_cash_usd: 100.0,
                }),
                CoreAction::None
            );
        }
        core_5m.on_event(MarketEvent::PmusBook { ts_ns: T0 + 11 * NS + 150_000_000, seq: 2, book: book(48.0, 50.0) });
        assert!(matches!(
            core_5m.on_event(MarketEvent::DirectedFairTick {
                ts_ns: T0 + 11 * NS + 160_000_000,
                spine: spine(0.60, 139.0, 0.0),
                allowed_side: Side::BuyUp,
                impulse_delta_c: 5.0,
            }),
            CoreAction::PlaceTaker(_)
        ));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn book_arrival_immediately_sweeps_stale_theta_quote_without_polling_wait() {
        let mut cfg = CoreConfig { enable_theta_sweep: true, ..CoreConfig::default() };
        cfg.theta_sweep.min_entry_c = 65.0;
        cfg.theta_sweep.max_entry_c = 85.0;
        cfg.theta_sweep.min_net_edge_post31_c = 4.0;
        cfg.taker.max_qty = 16.0;
        cfg.taker.max_inventory = 16.0;
        let mut core = ExecutionCore::new(cfg, T0);

        // 1) Initial book is tightly marked at 82/85 -> fair_up = 0.86 does NOT clear 4c edge at 85c ask.
        assert_eq!(core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 10, seq: 1, book: book(82.0, 85.0) }), CoreAction::None);
        assert_eq!(
            core.on_event(MarketEvent::ThetaLeaderTick { ts_ns: T0 + 20, fair_up: 0.86, tte_s: 40.0, allowed_side: Side::BuyUp }),
            CoreAction::None
        );

        // 2) 15ms later, a slow maker posts a stale 76c ask (`74/76`): `PmusBook` IMMEDIATELY fires `PlaceTaker`
        // without waiting for the next periodic spot `ThetaLeaderTick`!
        match core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 15_000_020, seq: 2, book: book(74.0, 76.0) }) {
            CoreAction::PlaceTaker(intent) => {
                assert_eq!(intent.side, Side::BuyUp);
                assert!((intent.qty - 16.0).abs() < 1e-9);
                assert!((intent.limit_c - 77.0).abs() < 1e-9);
            }
            other => panic!("expected immediate book-driven PlaceTaker, got {other:?}"),
        }
    }

    #[test]
    fn kalshi_primary_venue_trades_on_kalshi_ws_books_and_reconciles_no_collateral() {
        let mut cfg =
            CoreConfig { primary_venue: Venue::Kalshi, enable_taker: true, allow_positive_cash_inflow: true, ..CoreConfig::default() };
        cfg.taker.use_kalshi_fees = true;
        cfg.taker.adverse_buffer_c = 4.5;
        cfg.taker.max_qty = 25.0;
        cfg.taker.max_inventory = 25.0;
        cfg.taker.min_entry_c = 52.0;
        cfg.taker.max_entry_c = 88.0;
        cfg.taker.max_spread_c = 5.0;
        cfg.taker.min_unpriced_impulse_c = 2.0;
        let mut core = ExecutionCore::new(cfg, T0);

        // Initial Kalshi balance: $500.00 flat.
        assert_eq!(
            core.on_event(MarketEvent::ReconcileSnapshot { ts_ns: T0 + 1, venue: Venue::Kalshi, venue_pos: 0.0, venue_cash_usd: 500.0 }),
            CoreAction::None
        );
        // PM US book frames are ignored when primary_venue == Kalshi.
        assert_eq!(core.on_event(MarketEvent::PmusBook { ts_ns: T0 + 2, seq: 1, book: book(10.0, 90.0) }), CoreAction::None);

        // Kalshi book 32/35 -> NO ask is 100 - 32 = 68c; perp breakout down (fair_up = 0.24 -> NO fair = 76c)
        // clears Kalshi fee (~1.56c) with ~6.4c net edge and fires SellUp @ 32.0c!
        core.on_event(MarketEvent::KalshiPrimaryBook { ts_ns: T0 + 10, seq: 1, book: book(32.0, 35.0) });
        match core.on_event(MarketEvent::DirectedFairTick {
            ts_ns: T0 + 15,
            spine: spine(0.24, 180.0, 0.0),
            allowed_side: Side::SellUp,
            impulse_delta_c: 7.5,
        }) {
            CoreAction::PlaceTaker(intent) => {
                assert_eq!(intent.side, Side::SellUp);
                assert!((intent.limit_c - 32.0).abs() < 1e-9);
                assert!((intent.qty - 25.0).abs() < 1e-9);
            }
            other => panic!("expected Kalshi PlaceTaker(SellUp), got {other:?}"),
        }

        // Fill 25 NO @ 68c (SellUp @ 32c), Kalshi fee = $0.39 -> cash drops by 25 * $0.68 + $0.39 = $17.39 -> $482.61, pos = -25.
        core.on_event(MarketEvent::Fill {
            ts_ns: T0 + 20,
            venue: Venue::Kalshi,
            side: Side::SellUp,
            price_up_c: 32.0,
            qty: 25.0,
            fee_usd: 0.39,
        });
        assert_eq!(core.internal_pos, -25.0);
        assert_eq!(
            core.on_event(MarketEvent::ReconcileSnapshot {
                ts_ns: T0 + NS,
                venue: Venue::Kalshi,
                venue_pos: -25.0,
                venue_cash_usd: 482.61,
            }),
            CoreAction::None
        );
        assert_eq!(core.risk_latch(), RiskLatch::Armed);
    }
}
