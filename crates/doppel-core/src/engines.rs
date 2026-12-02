//! Orthogonal DOPPEL v4 Revenue Engines (zero-allocation, sub-microsecond evaluation).
//!
//! - **Engine B (`eval_taker_snipe`)**: Sub-80 ms Lead-Lag & Final-60s BRTI IOC Taker Sniper.
//!   Exploits the 70% PM US taker rebate through Dec 31 and automatically tightens to the
//!   `0.0695` base fee at `REBATE_CUTOFF_NS`.
//! - **Engine A (`eval_maker_quote`)**: Selective `>= 2.0c` Passive Maker (E24 sweet spot)
//!   with PM US Liquidity-Reward tick optimization (`discount^ticks * size`), inventory skew,
//!   Donor Radar spread tightening, and instant `ToxicityShield` veto.
//! - **Engine C (`eval_s6_arb`)**: Inverted Cross-Venue Locked-Pair Arb (`S6`: rest 0%-fee
//!   passive leg on lagging PM US, complete `$1.00` riskless pair instantly on Kalshi WS).

use crate::fair_spine::{kalshi_taker_fee_usd, pmus_taker_fee_cents};
use crate::toxicity::FlowRegime;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Side {
    BuyUp,
    SellUp,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct BookTop {
    pub best_bid_c: f64,
    pub best_ask_c: f64,
    pub bid_size: f64,
    pub ask_size: f64,
}

#[derive(Clone, Copy, Debug)]
pub struct TakerConfig {
    /// Minimum net edge (cents) AFTER exact venue taker fee to fire an IOC snipe.
    pub adverse_buffer_c: f64,
    pub max_qty: f64,
    pub max_inventory: f64,
    /// Minimum contract entry price (cents) allowed for a new taker entry (e.g. 25.0c).
    pub min_entry_c: f64,
    /// Maximum contract entry price (cents) allowed for a new taker entry (e.g. 75.0c).
    pub max_entry_c: f64,
    /// Optional IOC cross-tolerance (cents) added to limit price when touch edge clears adverse_buffer_c.
    pub slippage_c: f64,
    /// Maximum bid-ask spread (cents) permitted for a taker IOC entry (e.g. 3.0c or 4.0c).
    pub max_spread_c: f64,
    /// When > 0, requires true unpriced spot-impulse gamma (`unpriced_imp_c >= min_unpriced_impulse_c`)
    /// and caps gross edge at `unpriced_imp_c + 0.5c` so static Black-Scholes level disagreement never fires.
    pub min_unpriced_impulse_c: f64,
    /// When true, uses exact Kalshi quadratic taker fee (`ceil(0.07 * q * p * (1 - p))`) instead of PM US fee.
    pub use_kalshi_fees: bool,
}

impl Default for TakerConfig {
    fn default() -> Self {
        Self {
            adverse_buffer_c: 0.75,
            max_qty: 50.0,
            max_inventory: 200.0,
            min_entry_c: 1.0,
            max_entry_c: 99.0,
            slippage_c: 0.0,
            max_spread_c: 99.0,
            min_unpriced_impulse_c: 0.0,
            use_kalshi_fees: false,
        }
    }
}

#[inline]
fn venue_taker_fee_cents(use_kalshi: bool, entry_c: f64, qty: f64, now_ns: i64) -> f64 {
    if qty <= 0.0 {
        return 0.0;
    }
    if use_kalshi {
        100.0 * kalshi_taker_fee_usd(entry_c / 100.0, qty) / qty
    } else {
        pmus_taker_fee_cents(entry_c / 100.0, qty, now_ns)
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct TakerOrderIntent {
    pub side: Side,
    pub limit_c: f64,
    pub qty: f64,
    pub net_edge_c: f64,
}

/// Engine B: evaluate whether to fire an urgent IOC taker order on PM US.
#[inline]
pub fn eval_taker_snipe(cfg: &TakerConfig, p_star_up: f64, book: &BookTop, inv_up: f64, now_ns: i64) -> Option<TakerOrderIntent> {
    eval_taker_snipe_impulse(cfg, p_star_up, book, inv_up, now_ns, None, None)
}

/// Engine B with optional impulse-direction constraint (`allowed_side`).
#[inline]
pub fn eval_taker_snipe_directed(
    cfg: &TakerConfig,
    p_star_up: f64,
    book: &BookTop,
    inv_up: f64,
    now_ns: i64,
    allowed_side: Option<Side>,
) -> Option<TakerOrderIntent> {
    eval_taker_snipe_impulse(cfg, p_star_up, book, inv_up, now_ns, allowed_side, None)
}

struct SideProbe {
    side: Side,
    entry_c: f64,
    yes_touch_c: f64,
    touch_size: f64,
    room: f64,
    raw_gross_c: f64,
}

#[inline]
fn eval_taker_side(cfg: &TakerConfig, p: SideProbe, unpriced_impulse_c: Option<f64>, now_ns: i64) -> Option<TakerOrderIntent> {
    if !(cfg.min_entry_c..=cfg.max_entry_c).contains(&p.entry_c) || p.touch_size <= 0.0 {
        return None;
    }
    let ref_qty = cfg.max_qty.min(p.room.max(0.0));
    if ref_qty < 1.0 {
        return None;
    }
    let gross_edge_c =
        if cfg.min_unpriced_impulse_c > 0.0 { p.raw_gross_c.min(unpriced_impulse_c.unwrap_or(0.0) + 0.5) } else { p.raw_gross_c };
    let fee_qty = ref_qty.min(p.touch_size).max(1.0);
    let probe_fee_c = venue_taker_fee_cents(cfg.use_kalshi_fees, p.entry_c, fee_qty, now_ns);
    let probe_net_c = gross_edge_c - probe_fee_c;
    if probe_net_c < cfg.adverse_buffer_c {
        return None;
    }
    // Edge-capped IOC cross tolerance: never pay more than (net_edge_c - 2.0c) or cfg.slippage_c.
    let probe_slip = (probe_net_c - 2.0).floor().clamp(0.0, cfg.slippage_c.max(0.0));
    // When `dyn_slip >= 1.0c`, the IOC crosses past L1 and can sweep stacked L2 levels behind thin top-of-book dust.
    let mut qty = if probe_slip >= 1.0 { ref_qty } else { ref_qty.min(p.touch_size) };
    if qty < 1.0 {
        return None;
    }
    let mut fee_c = venue_taker_fee_cents(cfg.use_kalshi_fees, p.entry_c, qty, now_ns);
    let mut net_edge_c = gross_edge_c - fee_c;
    let mut dyn_slip = (net_edge_c - 2.0).floor().clamp(0.0, cfg.slippage_c.max(0.0));
    if dyn_slip < 1.0 && qty > p.touch_size {
        qty = ref_qty.min(p.touch_size);
        if qty < 1.0 {
            return None;
        }
        fee_c = venue_taker_fee_cents(cfg.use_kalshi_fees, p.entry_c, qty, now_ns);
        net_edge_c = gross_edge_c - fee_c;
        dyn_slip = (net_edge_c - 2.0).floor().clamp(0.0, cfg.slippage_c.max(0.0));
    }
    if net_edge_c < cfg.adverse_buffer_c {
        return None;
    }
    let limit_c = if p.side == Side::BuyUp { (p.yes_touch_c + dyn_slip).min(99.0) } else { (p.yes_touch_c - dyn_slip).max(1.0) };
    Some(TakerOrderIntent { side: p.side, limit_c, qty, net_edge_c })
}

/// Engine B with impulse-direction, max-spread, and unpriced-impulse gamma constraints.
#[inline]
pub fn eval_taker_snipe_impulse(
    cfg: &TakerConfig,
    p_star_up: f64,
    book: &BookTop,
    inv_up: f64,
    now_ns: i64,
    allowed_side: Option<Side>,
    unpriced_impulse_c: Option<f64>,
) -> Option<TakerOrderIntent> {
    if !p_star_up.is_finite()
        || !book.best_bid_c.is_finite()
        || !book.best_ask_c.is_finite()
        || book.best_bid_c <= 0.0
        || book.best_ask_c >= 100.0
        || book.best_ask_c <= book.best_bid_c
    {
        return None;
    }
    if book.best_ask_c - book.best_bid_c > cfg.max_spread_c + 1e-6 {
        return None;
    }
    if cfg.min_unpriced_impulse_c > 0.0 && unpriced_impulse_c.is_none_or(|u| !u.is_finite() || u < cfg.min_unpriced_impulse_c) {
        return None;
    }
    let fair_c = 100.0 * p_star_up;

    // Check BuyUp (cross ask).
    if allowed_side.is_none_or(|s| s == Side::BuyUp) {
        if let Some(intent) = eval_taker_side(
            cfg,
            SideProbe {
                side: Side::BuyUp,
                entry_c: book.best_ask_c,
                yes_touch_c: book.best_ask_c,
                touch_size: book.ask_size,
                room: cfg.max_inventory - inv_up,
                raw_gross_c: fair_c - book.best_ask_c,
            },
            unpriced_impulse_c,
            now_ns,
        ) {
            return Some(intent);
        }
    }

    // Check SellUp (cross bid -> buy No at 100 - best_bid_c).
    if allowed_side.is_none_or(|s| s == Side::SellUp) {
        return eval_taker_side(
            cfg,
            SideProbe {
                side: Side::SellUp,
                entry_c: 100.0 - book.best_bid_c,
                yes_touch_c: book.best_bid_c,
                touch_size: book.bid_size,
                room: cfg.max_inventory + inv_up,
                raw_gross_c: book.best_bid_c - fair_c,
            },
            unpriced_impulse_c,
            now_ns,
        );
    }

    None
}

#[derive(Clone, Copy, Debug)]
pub struct ThetaSweepConfig {
    /// Minimum leader contract price in cents (e.g. 65.0c).
    pub min_entry_c: f64,
    /// Maximum leader contract price in cents (e.g. 95.0c).
    pub max_entry_c: f64,
    /// Minimum net edge (cents) AFTER full un-rebated fee (`0.0695` PM US or `0.07` Kalshi).
    pub min_net_edge_post31_c: f64,
    /// Maximum bid-ask spread (cents) allowed on book (e.g. 5.0c).
    pub max_spread_c: f64,
    /// Maximum IOC cross tolerance (cents) above touch (e.g. 1.0c).
    pub max_slip_c: f64,
    /// When true, evaluates exact Kalshi quadratic taker fee (`0.07 * q * p * (1 - p)`).
    pub use_kalshi_fees: bool,
}

impl Default for ThetaSweepConfig {
    fn default() -> Self {
        Self {
            min_entry_c: 65.0,
            max_entry_c: 95.0,
            min_net_edge_post31_c: 4.0,
            max_spread_c: 5.0,
            max_slip_c: 1.0,
            use_kalshi_fees: false,
        }
    }
}

/// Playbook #2 Endgame Theta Leader Sweeper: sweeps stale ITM asks (`[65c, 95c]`) near expiration
/// when spot sits solidly beyond strike and fair value clears `min_net_edge_post31_c` after full
/// un-rebated PM US fees (`0.0695 * p * (1 - p)`), holding 100% to binary settlement.
#[inline]
pub fn eval_theta_leader_sweep(
    tcfg: &ThetaSweepConfig,
    taker_cfg: &TakerConfig,
    p_star_up: f64,
    book: &BookTop,
    inv_up: f64,
    allowed_side: Side,
) -> Option<TakerOrderIntent> {
    if !p_star_up.is_finite()
        || !book.best_bid_c.is_finite()
        || !book.best_ask_c.is_finite()
        || book.best_bid_c <= 0.0
        || book.best_ask_c >= 100.0
        || book.best_ask_c <= book.best_bid_c
        || book.best_ask_c - book.best_bid_c > tcfg.max_spread_c + 1e-6
    {
        return None;
    }
    let fair_c = 100.0 * p_star_up;
    let (entry_c, yes_touch_c, touch_size, room, raw_gross_c) = match allowed_side {
        Side::BuyUp => (book.best_ask_c, book.best_ask_c, book.ask_size, taker_cfg.max_inventory - inv_up, fair_c - book.best_ask_c),
        Side::SellUp => {
            (100.0 - book.best_bid_c, book.best_bid_c, book.bid_size, taker_cfg.max_inventory + inv_up, book.best_bid_c - fair_c)
        }
    };
    if !(tcfg.min_entry_c..=tcfg.max_entry_c).contains(&entry_c) || touch_size <= 0.0 {
        return None;
    }
    let ref_qty = taker_cfg.max_qty.min(room.max(0.0));
    if ref_qty < 1.0 {
        return None;
    }
    // Always evaluate against the full un-rebated PM US fee (`REBATE_CUTOFF_NS + 1`) so edge survives post-Dec-31.
    let slip = tcfg.max_slip_c.max(0.0);
    let qty = if slip >= 1.0 { ref_qty } else { ref_qty.min(touch_size) };
    if qty < 1.0 {
        return None;
    }
    let full_fee_c = venue_taker_fee_cents(tcfg.use_kalshi_fees, entry_c, qty, crate::fair_spine::REBATE_CUTOFF_NS + 1);
    let net_edge_c = raw_gross_c - full_fee_c;
    if net_edge_c < tcfg.min_net_edge_post31_c {
        return None;
    }
    let limit_c = match allowed_side {
        Side::BuyUp => (yes_touch_c + slip).min(tcfg.max_entry_c).min(99.0),
        Side::SellUp => (yes_touch_c - slip).max(100.0 - tcfg.max_entry_c).max(1.0),
    };
    Some(TakerOrderIntent { side: allowed_side, limit_c, qty, net_edge_c })
}

#[derive(Clone, Copy, Debug)]
pub struct MakerConfig {
    /// Minimum fair-value edge in cents required to post passive quotes (E24 >= 2.0c sweet spot).
    pub min_edge_c: f64,
    /// Spread tightening (cents) when `FlowRegime::DonorSurplus` is active.
    pub donor_tighten_c: f64,
    /// Inventory skew in cents per contract of net Up inventory.
    pub inv_skew_c_per_qty: f64,
    /// PM US Liquidity-Reward geometric discount per tick away from mid (`score = discount^ticks * size`).
    pub lr_discount: f64,
    /// Maximum ticks from touch to still earn meaningful Liquidity Rewards.
    pub lr_max_ticks: u32,
    pub quote_size: f64,
    pub max_inventory: f64,
}

impl Default for MakerConfig {
    fn default() -> Self {
        Self {
            min_edge_c: 2.0,
            donor_tighten_c: 0.5,
            inv_skew_c_per_qty: 0.01,
            lr_discount: 0.85,
            lr_max_ticks: 3,
            quote_size: 25.0,
            max_inventory: 100.0,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct MakerQuoteIntent {
    pub bid_c: Option<f64>,
    pub ask_c: Option<f64>,
    pub bid_size: f64,
    pub ask_size: f64,
    pub lr_score_bid: f64,
    pub lr_score_ask: f64,
}

/// PM US Liquidity-Reward score (`discount^ticks * size`, E25).
#[inline]
pub fn liquidity_reward_score(discount: f64, ticks_from_mid: f64, size: f64) -> f64 {
    if ticks_from_mid < 0.0 || size <= 0.0 {
        return 0.0;
    }
    libm::pow(discount.clamp(0.0, 1.0), ticks_from_mid) * size
}

/// Engine A: Selective `>= 2c` Passive Maker + Liquidity Rewards + Donor Radar + Toxicity Veto.
/// Returns `None` when `FlowRegime::ToxicVeto` is active (caller must cancel all resting quotes).
#[inline]
pub fn eval_maker_quote(cfg: &MakerConfig, p_star_up: f64, book: &BookTop, inv_up: f64, regime: FlowRegime) -> Option<MakerQuoteIntent> {
    if regime == FlowRegime::ToxicVeto
        || !p_star_up.is_finite()
        || !inv_up.is_finite()
        || !book.best_bid_c.is_finite()
        || !book.best_ask_c.is_finite()
        || book.best_bid_c <= 0.0
        || book.best_ask_c >= 100.0
        || book.best_bid_c >= book.best_ask_c
    {
        return None;
    }
    let fair_c = 100.0 * p_star_up;
    let mid_c = 0.5 * (book.best_bid_c + book.best_ask_c);
    let min_edge = if regime == FlowRegime::DonorSurplus { (cfg.min_edge_c - cfg.donor_tighten_c).max(1.0) } else { cfg.min_edge_c };
    let skew_c = cfg.inv_skew_c_per_qty * inv_up;

    // Passive bid must sit strictly below best_ask_c (post-only, 0% maker fee) and maintain >= min_edge.
    let raw_bid_c = libm::floor((fair_c - min_edge - skew_c).min(book.best_ask_c - 1.0));
    let bid_room = (cfg.max_inventory - inv_up).max(0.0);
    let bid_size = cfg.quote_size.min(bid_room);
    let (bid_c, lr_bid) = if bid_size >= 1.0 && (1.0..=98.0).contains(&raw_bid_c) {
        let ticks = (mid_c - raw_bid_c).max(0.0);
        let lr = if ticks <= cfg.lr_max_ticks as f64 { liquidity_reward_score(cfg.lr_discount, ticks, bid_size) } else { 0.0 };
        (Some(raw_bid_c), lr)
    } else {
        (None, 0.0)
    };

    // Passive ask must sit strictly above best_bid_c (post-only, 0% maker fee) and maintain >= min_edge.
    let raw_ask_c = libm::ceil((fair_c + min_edge - skew_c).max(book.best_bid_c + 1.0));
    let ask_room = (cfg.max_inventory + inv_up).max(0.0);
    let ask_size = cfg.quote_size.min(ask_room);
    let (ask_c, lr_ask) = if ask_size >= 1.0 && (2.0..=99.0).contains(&raw_ask_c) {
        let ticks = (raw_ask_c - mid_c).max(0.0);
        let lr = if ticks <= cfg.lr_max_ticks as f64 { liquidity_reward_score(cfg.lr_discount, ticks, ask_size) } else { 0.0 };
        (Some(raw_ask_c), lr)
    } else {
        (None, 0.0)
    };

    if bid_c.is_none() && ask_c.is_none() {
        return None;
    }
    Some(MakerQuoteIntent {
        bid_c,
        ask_c,
        bid_size: if bid_c.is_some() { bid_size } else { 0.0 },
        ask_size: if ask_c.is_some() { ask_size } else { 0.0 },
        lr_score_bid: lr_bid,
        lr_score_ask: lr_ask,
    })
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct S6ArbIntent {
    /// Passive 0%-fee maker leg on lagging PM US.
    pub pmus_maker_side: Side,
    pub pmus_limit_c: f64,
    /// Immediate Kalshi WS hedge limit (opposite leg to lock `$1.00` payout).
    pub kalshi_hedge_ask_c: f64,
    pub qty: f64,
    /// Guaranteed riskless locked profit in cents/contract after Kalshi taker fee.
    pub locked_profit_c: f64,
}

/// Engine C (`S6`): Inverted Cross-Venue Locked-Pair Arb.
/// Rests passive 0%-fee maker quote on lagging PM US; the millisecond filled, buys the opposite
/// leg on Kalshi WS to lock a `$1.00` settlement payout (`E23`).
#[inline]
pub fn eval_s6_arb(
    pmus_book: &BookTop,
    kalshi_up_ask_c: f64,
    kalshi_down_ask_c: f64,
    qty: f64,
    min_locked_profit_c: f64,
) -> Option<S6ArbIntent> {
    if qty < 1.0
        || !qty.is_finite()
        || !kalshi_up_ask_c.is_finite()
        || !kalshi_down_ask_c.is_finite()
        || !pmus_book.best_bid_c.is_finite()
        || !pmus_book.best_ask_c.is_finite()
        || pmus_book.best_bid_c >= pmus_book.best_ask_c
    {
        return None;
    }

    // Leg 1: Post passive BuyUp on PM US at best_bid_c (0% fee), hedge by buying Down on Kalshi at kalshi_down_ask_c.
    let pmus_bid = pmus_book.best_bid_c;
    if (1.0..=98.0).contains(&pmus_bid) && (1.0..=99.0).contains(&kalshi_down_ask_c) {
        let k_fee_c = 100.0 * kalshi_taker_fee_usd(kalshi_down_ask_c / 100.0, qty) / qty;
        let locked_c = 100.0 - pmus_bid - kalshi_down_ask_c - k_fee_c;
        if locked_c >= min_locked_profit_c {
            return Some(S6ArbIntent {
                pmus_maker_side: Side::BuyUp,
                pmus_limit_c: pmus_bid,
                kalshi_hedge_ask_c: kalshi_down_ask_c,
                qty,
                locked_profit_c: locked_c,
            });
        }
    }

    // Leg 2: Post passive SellUp (= BuyDown at 100 - best_ask_c) on PM US, hedge by buying Up on Kalshi at kalshi_up_ask_c.
    let pmus_ask = pmus_book.best_ask_c;
    if (2.0..=99.0).contains(&pmus_ask) && (1.0..=99.0).contains(&kalshi_up_ask_c) {
        let pmus_down_cost_c = 100.0 - pmus_ask;
        let k_fee_c = 100.0 * kalshi_taker_fee_usd(kalshi_up_ask_c / 100.0, qty) / qty;
        let locked_c = 100.0 - pmus_down_cost_c - kalshi_up_ask_c - k_fee_c;
        if locked_c >= min_locked_profit_c {
            return Some(S6ArbIntent {
                pmus_maker_side: Side::SellUp,
                pmus_limit_c: pmus_ask,
                kalshi_hedge_ask_c: kalshi_up_ask_c,
                qty,
                locked_profit_c: locked_c,
            });
        }
    }

    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::fair_spine::REBATE_CUTOFF_NS;

    #[test]
    fn taker_sweeps_full_qty_when_slippage_crosses_past_l1_dust() {
        let book = BookTop { best_bid_c: 48.0, best_ask_c: 50.0, bid_size: 2.0, ask_size: 2.0 };
        let t0 = REBATE_CUTOFF_NS - 10_000_000_000;

        // With slippage_c = 2.0 and +4.5c net edge -> dyn_slip = 2c -> requests full max_qty (16.0), not capped at L1 dust (2.0).
        let cfg_sweep = TakerConfig {
            adverse_buffer_c: 3.0,
            max_qty: 16.0,
            max_inventory: 16.0,
            min_entry_c: 25.0,
            max_entry_c: 75.0,
            slippage_c: 2.0,
            max_spread_c: 4.0,
            min_unpriced_impulse_c: 2.5,
            ..TakerConfig::default()
        };
        let buy_intent = eval_taker_snipe_impulse(&cfg_sweep, 0.56, &book, 0.0, t0, Some(Side::BuyUp), Some(4.5))
            .expect("BuyUp should trigger with 4.5c unpriced impulse");
        assert!((buy_intent.qty - 16.0).abs() < 1e-9, "expected full 16.0 sweep, got {}", buy_intent.qty);
        assert!((buy_intent.limit_c - 52.0).abs() < 1e-9);

        let sell_intent = eval_taker_snipe_impulse(&cfg_sweep, 0.42, &book, 0.0, t0, Some(Side::SellUp), Some(4.5))
            .expect("SellUp should trigger with 4.5c unpriced impulse");
        assert!((sell_intent.qty - 16.0).abs() < 1e-9, "expected full 16.0 sweep on SellUp, got {}", sell_intent.qty);
        assert!((sell_intent.limit_c - 46.0).abs() < 1e-9);

        // With slippage_c = 0.0 (dyn_slip == 0.0), L1 touch quantity strictly caps size to 2.0.
        let cfg_no_slip = TakerConfig { slippage_c: 0.0, ..cfg_sweep };
        let touch_only = eval_taker_snipe_impulse(&cfg_no_slip, 0.56, &book, 0.0, t0, Some(Side::BuyUp), Some(4.5))
            .expect("BuyUp should trigger at L1 size");
        assert!((touch_only.qty - 2.0).abs() < 1e-9, "expected L1 cap 2.0 without slippage, got {}", touch_only.qty);
        assert!((touch_only.limit_c - 50.0).abs() < 1e-9);
    }

    #[test]
    fn theta_leader_sweep_enforces_band_and_full_post31_fee_hurdle() {
        let tcfg = ThetaSweepConfig::default(); // [65c, 95c], >= 4.0c post-Dec-31 net edge, +1c slip
        let taker_cfg = TakerConfig { max_qty: 15.0, max_inventory: 15.0, ..TakerConfig::default() };
        let book_hi = BookTop { best_bid_c: 76.0, best_ask_c: 78.0, bid_size: 20.0, ask_size: 3.0 };

        // At 78c, full post-Dec-31 fee on 15 shares ~ 1.20c/sh; fair=84c -> gross=6.0c -> net=4.8c >= 4.0c!
        let hit = eval_theta_leader_sweep(&tcfg, &taker_cfg, 0.84, &book_hi, 0.0, Side::BuyUp).expect("should sweep stale 78c ask");
        assert_eq!(hit.side, Side::BuyUp);
        assert!((hit.qty - 15.0).abs() < 1e-9);
        assert!((hit.limit_c - 79.0).abs() < 1e-9);

        // Fair=81.5c -> gross=3.5c -> net < 4.0c -> rejected.
        assert!(eval_theta_leader_sweep(&tcfg, &taker_cfg, 0.815, &book_hi, 0.0, Side::BuyUp).is_none());

        // Below 65c leader floor (58c ask) -> rejected even with large edge.
        let book_mid = BookTop { best_bid_c: 56.0, best_ask_c: 58.0, bid_size: 20.0, ask_size: 20.0 };
        assert!(eval_theta_leader_sweep(&tcfg, &taker_cfg, 0.70, &book_mid, 0.0, Side::BuyUp).is_none());
    }

    #[test]
    fn kalshi_fee_schedule_gates_taker_and_theta_edges() {
        let mut tcfg = TakerConfig {
            adverse_buffer_c: 4.5,
            max_qty: 25.0,
            max_inventory: 25.0,
            min_entry_c: 52.0,
            max_entry_c: 88.0,
            slippage_c: 0.0,
            max_spread_c: 5.0,
            min_unpriced_impulse_c: 2.0,
            use_kalshi_fees: true,
        };
        let book = BookTop { best_bid_c: 68.0, best_ask_c: 70.0, bid_size: 50.0, ask_size: 50.0 };
        // At 70c, q=25 Kalshi fee = ceil(0.07 * 25 * 0.7 * 0.3 * 100)/100 = $0.37 => 1.48c/sh.
        // Fair = 76.2c => gross = 6.2c => net = 4.72c >= 4.5c -> FIRES!
        let ok = eval_taker_snipe_impulse(&tcfg, 0.762, &book, 0.0, 0, Some(Side::BuyUp), Some(6.5)).expect("clears Kalshi fee");
        assert!((ok.net_edge_c - 4.72).abs() < 1e-6);
        assert!((ok.limit_c - 70.0).abs() < 1e-9);
        // Fair = 75.5c => gross = 5.5c => net = 4.02c < 4.5c -> REJECTED!
        assert!(eval_taker_snipe_impulse(&tcfg, 0.755, &book, 0.0, 0, Some(Side::BuyUp), Some(6.5)).is_none());

        tcfg.use_kalshi_fees = true;
        let th_cfg = ThetaSweepConfig {
            use_kalshi_fees: true,
            min_entry_c: 50.0,
            max_entry_c: 88.0,
            min_net_edge_post31_c: 4.5,
            max_spread_c: 5.0,
            max_slip_c: 0.0,
        };
        assert!(eval_theta_leader_sweep(&th_cfg, &tcfg, 0.755, &book, 0.0, Side::BuyUp).is_none());
        let th_ok = eval_theta_leader_sweep(&th_cfg, &tcfg, 0.765, &book, 0.0, Side::BuyUp).expect("theta clears Kalshi fee");
        assert!((th_ok.limit_c - 70.0).abs() < 1e-9);
    }
}
