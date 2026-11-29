//! Predatory Leaderboard Profit Engines (zero-allocation, sub-microsecond Rust hot path).
//!
//! 1. **Sweep & 1-Sided Reload (`eval_sweep_and_reload`)**: Cancels opposite resting leg,
//!    sweeps stale PM US ask/bid via IOC taker (at exact calendar-aware Dec 31 fee), and
//!    posts an aggressive 1-sided post-only reload behind the sweep at 0% fee.
//! 2. **Final-60s Deterministic BRTI Endgame Lock (`eval_endgame_lock`)**: Uses
//!    `doppel_fair::fair::FairDetail.known` (out of 60 settlement samples). Once `known >= 20`,
//!    settlement variance collapses and collateral unlocks in `<40s`, scaling size up to `3x`.
//! 3. **Donor-Hunter Counter-Sweep (`eval_donor_fade`)**: Immediately fades flagged persistent
//!    donor sweeps (>= 2c away from `P*`) before rival bots react.
//! 4. **In-Window Complete-Set Cost Ratchet (`AverageCostRatchet`)**: Tracks VWAP entry cost
//!    per window and locks riskless `$1.00` complete-set profit mid-window whenever the
//!    opposite leg crosses `100 - vwap - fee - min_lock_c`.

use crate::engines::{BookTop, Side, TakerOrderIntent};
use crate::fair_spine::pmus_taker_fee_cents;
use crate::toxicity::FlowRegime;

#[derive(Clone, Copy, Debug)]
pub struct PredatoryConfig {
    pub sweep_min_edge_c: f64,
    pub reload_offset_c: f64,
    pub base_qty: f64,
    pub max_inventory: f64,
    pub endgame_min_known_samples: usize,
    pub endgame_size_mult: f64,
    pub endgame_min_edge_c: f64,
    pub donor_fade_min_edge_c: f64,
    pub ratchet_min_lock_c: f64,
}

impl Default for PredatoryConfig {
    fn default() -> Self {
        Self {
            sweep_min_edge_c: 1.5,
            reload_offset_c: 1.0,
            base_qty: 25.0,
            max_inventory: 200.0,
            endgame_min_known_samples: 20, // >= 20/60 BRTI samples locked (tte <= 40s)
            endgame_size_mult: 3.0,
            endgame_min_edge_c: 1.0,
            donor_fade_min_edge_c: 2.0,
            ratchet_min_lock_c: 1.5,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct SweepAndReloadIntent {
    /// Cancel opposite-side resting quote immediately.
    pub cancel_opposite_side: Side,
    /// Aggressive IOC taker sweep at touch.
    pub sweep: TakerOrderIntent,
    /// 1-sided post-only 0%-fee reload limit behind the sweep.
    pub reload_side: Side,
    pub reload_limit_c: f64,
    pub reload_qty: f64,
}

#[inline]
fn valid_book(book: &BookTop) -> bool {
    book.best_bid_c.is_finite()
        && book.best_ask_c.is_finite()
        && book.bid_size.is_finite()
        && book.ask_size.is_finite()
        && book.best_bid_c > 0.0
        && book.best_ask_c < 100.0
        && book.best_bid_c < book.best_ask_c
}

/// 1. Predatory One-Sided Sweep + Post-Only Reload.
#[inline]
pub fn eval_sweep_and_reload(
    cfg: &PredatoryConfig,
    p_star_up: f64,
    book: &BookTop,
    inv_up: f64,
    now_ns: i64,
) -> Option<SweepAndReloadIntent> {
    if !p_star_up.is_finite() || !inv_up.is_finite() || !valid_book(book) {
        return None;
    }
    let fair_c = 100.0 * p_star_up;

    // Bullish dislocation: pull Ask, sweep Ask, post 1-sided Bid reload behind sweep.
    let buy_room = (cfg.max_inventory - inv_up).max(0.0);
    let buy_qty = cfg.base_qty.min(book.ask_size).min(buy_room);
    if buy_qty >= 1.0 {
        let fee_c = pmus_taker_fee_cents(book.best_ask_c / 100.0, buy_qty, now_ns);
        let net_edge_c = fair_c - book.best_ask_c - fee_c;
        if net_edge_c >= cfg.sweep_min_edge_c {
            let reload_px = libm::floor((fair_c - cfg.reload_offset_c).min(book.best_ask_c - 1.0)).clamp(1.0, 98.0);
            return Some(SweepAndReloadIntent {
                cancel_opposite_side: Side::SellUp,
                sweep: TakerOrderIntent { side: Side::BuyUp, limit_c: book.best_ask_c, qty: buy_qty, net_edge_c },
                reload_side: Side::BuyUp,
                reload_limit_c: reload_px,
                reload_qty: cfg.base_qty.min((buy_room - buy_qty).max(0.0)),
            });
        }
    }

    // Bearish dislocation: pull Bid, sweep Bid, post 1-sided Ask reload behind sweep.
    let sell_room = (cfg.max_inventory + inv_up).max(0.0);
    let sell_qty = cfg.base_qty.min(book.bid_size).min(sell_room);
    if sell_qty >= 1.0 {
        let fee_c = pmus_taker_fee_cents(book.best_bid_c / 100.0, sell_qty, now_ns);
        let net_edge_c = book.best_bid_c - fair_c - fee_c;
        if net_edge_c >= cfg.sweep_min_edge_c {
            let reload_px = libm::ceil((fair_c + cfg.reload_offset_c).max(book.best_bid_c + 1.0)).clamp(2.0, 99.0);
            return Some(SweepAndReloadIntent {
                cancel_opposite_side: Side::BuyUp,
                sweep: TakerOrderIntent { side: Side::SellUp, limit_c: book.best_bid_c, qty: sell_qty, net_edge_c },
                reload_side: Side::SellUp,
                reload_limit_c: reload_px,
                reload_qty: cfg.base_qty.min((sell_room - sell_qty).max(0.0)),
            });
        }
    }

    None
}

/// 2. Final-60s Deterministic BRTI Accrued-Average Endgame Lock Sniper (3x size).
#[inline]
pub fn eval_endgame_lock(
    cfg: &PredatoryConfig,
    p_star_up: f64,
    known_brti_samples: usize,
    book: &BookTop,
    inv_up: f64,
    now_ns: i64,
) -> Option<TakerOrderIntent> {
    if known_brti_samples < cfg.endgame_min_known_samples || !p_star_up.is_finite() || !inv_up.is_finite() || !valid_book(book) {
        return None;
    }
    let fair_c = 100.0 * p_star_up;
    let target_qty = cfg.base_qty * cfg.endgame_size_mult;

    let buy_room = (cfg.max_inventory - inv_up).max(0.0);
    let buy_qty = target_qty.min(book.ask_size).min(buy_room);
    if buy_qty >= 1.0 {
        let fee_c = pmus_taker_fee_cents(book.best_ask_c / 100.0, buy_qty, now_ns);
        let net_edge_c = fair_c - book.best_ask_c - fee_c;
        if net_edge_c >= cfg.endgame_min_edge_c {
            return Some(TakerOrderIntent { side: Side::BuyUp, limit_c: book.best_ask_c, qty: buy_qty, net_edge_c });
        }
    }

    let sell_room = (cfg.max_inventory + inv_up).max(0.0);
    let sell_qty = target_qty.min(book.bid_size).min(sell_room);
    if sell_qty >= 1.0 {
        let fee_c = pmus_taker_fee_cents(book.best_bid_c / 100.0, sell_qty, now_ns);
        let net_edge_c = book.best_bid_c - fair_c - fee_c;
        if net_edge_c >= cfg.endgame_min_edge_c {
            return Some(TakerOrderIntent { side: Side::SellUp, limit_c: book.best_bid_c, qty: sell_qty, net_edge_c });
        }
    }
    None
}

/// 3. Donor-Hunter Counter-Sweep: aggressively fade flagged donor dislocations (>= 2c).
#[inline]
pub fn eval_donor_fade(
    cfg: &PredatoryConfig,
    regime: FlowRegime,
    p_star_up: f64,
    book: &BookTop,
    inv_up: f64,
    now_ns: i64,
) -> Option<SweepAndReloadIntent> {
    if regime != FlowRegime::DonorSurplus {
        return None;
    }
    let mut fade_cfg = *cfg;
    fade_cfg.sweep_min_edge_c = cfg.donor_fade_min_edge_c;
    eval_sweep_and_reload(&fade_cfg, p_star_up, book, inv_up, now_ns)
}

/// 4. In-Window Complete-Set Average-Cost Ratchet.
///
/// Tracks VWAP cost of accumulated Up/Down inventory and fires a riskless lock order
/// the moment the opposite side guarantees `>= min_lock_c` net profit after fees.
#[derive(Clone, Copy, Debug, Default)]
pub struct AverageCostRatchet {
    pub net_up_qty: f64,
    pub avg_entry_up_c: f64, // for long Up (>0): Up VWAP; for short Up (<0): Down VWAP (100 - sell_up_c)
}

impl AverageCostRatchet {
    /// Reset accumulated inventory and cost basis on window rollover.
    #[inline]
    pub fn reset(&mut self) {
        self.net_up_qty = 0.0;
        self.avg_entry_up_c = 0.0;
    }

    /// Record a fill (including per-contract entry fee in cents, `entry_fee_c >= 0`).
    #[inline]
    pub fn on_fill(&mut self, side: Side, price_up_c: f64, qty: f64) {
        self.on_fill_with_fee(side, price_up_c, qty, 0.0);
    }

    #[inline]
    pub fn on_fill_with_fee(&mut self, side: Side, price_up_c: f64, qty: f64, entry_fee_c: f64) {
        if !qty.is_finite() || qty <= 0.0 || !price_up_c.is_finite() || !entry_fee_c.is_finite() {
            return;
        }
        let fee_c = entry_fee_c.max(0.0);
        match side {
            Side::BuyUp => {
                let eff_up_c = price_up_c + fee_c;
                if self.net_up_qty >= 0.0 {
                    let new_q = self.net_up_qty + qty;
                    self.avg_entry_up_c = (self.avg_entry_up_c * self.net_up_qty + eff_up_c * qty) / new_q;
                    self.net_up_qty = new_q;
                } else {
                    self.net_up_qty += qty;
                    if self.net_up_qty.abs() < 1e-9 {
                        self.net_up_qty = 0.0;
                        self.avg_entry_up_c = 0.0;
                    } else if self.net_up_qty > 0.0 {
                        self.avg_entry_up_c = eff_up_c;
                    }
                }
            }
            Side::SellUp => {
                let eff_down_c = (100.0 - price_up_c) + fee_c;
                if self.net_up_qty <= 0.0 {
                    let abs_q = -self.net_up_qty;
                    let new_abs = abs_q + qty;
                    self.avg_entry_up_c = (self.avg_entry_up_c * abs_q + eff_down_c * qty) / new_abs;
                    self.net_up_qty = -new_abs;
                } else {
                    self.net_up_qty -= qty;
                    if self.net_up_qty.abs() < 1e-9 {
                        self.net_up_qty = 0.0;
                        self.avg_entry_up_c = 0.0;
                    } else if self.net_up_qty < 0.0 {
                        self.avg_entry_up_c = eff_down_c;
                    }
                }
            }
        }
    }

    /// Check if we can immediately lock riskless profit on existing inventory.
    #[inline]
    pub fn eval_lock(&self, book: &BookTop, min_lock_c: f64, now_ns: i64) -> Option<TakerOrderIntent> {
        if !valid_book(book) || !min_lock_c.is_finite() {
            return None;
        }
        if self.net_up_qty >= 1.0 {
            // Long Up at avg_entry_up_c: sell Up at best_bid_c (equivalently buy Down at 100 - best_bid_c).
            let qty = self.net_up_qty.min(book.bid_size);
            if qty >= 1.0 {
                let fee_c = pmus_taker_fee_cents(book.best_bid_c / 100.0, qty, now_ns);
                let locked_profit_c = book.best_bid_c - self.avg_entry_up_c - fee_c;
                if locked_profit_c >= min_lock_c {
                    return Some(TakerOrderIntent { side: Side::SellUp, limit_c: book.best_bid_c, qty, net_edge_c: locked_profit_c });
                }
            }
        } else if self.net_up_qty <= -1.0 {
            // Long Down at avg_entry_up_c: buy Up at best_ask_c to lock $1.00 complete set.
            let qty = (-self.net_up_qty).min(book.ask_size);
            if qty >= 1.0 {
                let fee_c = pmus_taker_fee_cents(book.best_ask_c / 100.0, qty, now_ns);
                let locked_profit_c = 100.0 - self.avg_entry_up_c - book.best_ask_c - fee_c;
                if locked_profit_c >= min_lock_c {
                    return Some(TakerOrderIntent { side: Side::BuyUp, limit_c: book.best_ask_c, qty, net_edge_c: locked_profit_c });
                }
            }
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::fair_spine::REBATE_CUTOFF_NS;

    #[test]
    fn sweep_reload_endgame_donor_fade_and_ratchet_all_fire_correctly() {
        let cfg = PredatoryConfig::default();
        let book = BookTop { best_bid_c: 48.0, best_ask_c: 50.0, bid_size: 100.0, ask_size: 100.0 };

        // 1. Sweep & 1-sided reload on 53c fair vs 50c ask.
        let sr = eval_sweep_and_reload(&cfg, 0.53, &book, 0.0, REBATE_CUTOFF_NS).expect("sweep");
        assert_eq!(sr.cancel_opposite_side, Side::SellUp);
        assert_eq!(sr.sweep.side, Side::BuyUp);
        assert_eq!(sr.reload_side, Side::BuyUp);
        assert!(sr.reload_limit_c < book.best_ask_c);

        // 2. Endgame BRTI lock scales 3x (75 qty) once >= 20/60 samples locked.
        assert!(eval_endgame_lock(&cfg, 0.525, 10, &book, 0.0, REBATE_CUTOFF_NS).is_none());
        let eg = eval_endgame_lock(&cfg, 0.525, 35, &book, 0.0, REBATE_CUTOFF_NS).expect("endgame");
        assert_eq!(eg.qty, 75.0);

        // 3. Donor fade fires only in DonorSurplus regime.
        assert!(eval_donor_fade(&cfg, FlowRegime::Normal, 0.54, &book, 0.0, REBATE_CUTOFF_NS).is_none());
        let df = eval_donor_fade(&cfg, FlowRegime::DonorSurplus, 0.54, &book, 0.0, REBATE_CUTOFF_NS).expect("fade");
        assert_eq!(df.sweep.side, Side::BuyUp);

        // 4. Average-cost ratchet locks riskless profit when bought Up at 44c and bid rises to 48c.
        let mut ratchet = AverageCostRatchet::default();
        ratchet.on_fill(Side::BuyUp, 44.0, 50.0);
        let lock = ratchet.eval_lock(&book, 1.5, REBATE_CUTOFF_NS).expect("ratchet lock");
        assert_eq!(lock.side, Side::SellUp);
        assert_eq!(lock.qty, 50.0);
        assert!(lock.net_edge_c > 3.0);
    }
}
