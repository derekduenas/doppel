//! Sub-millisecond Fair-Value Spine & exact US venue fee models.

/// 2026-12-31T23:59:59Z in nanoseconds: PM US 70% API taker rebate expires after this instant.
pub const REBATE_CUTOFF_NS: i64 = 1_798_761_599_000_000_000;
pub const PMUS_BASE_TAKER_COEF: f64 = 0.0695;
pub const PMUS_REBATE_SHARE: f64 = 0.70;
pub const KALSHI_TAKER_COEF: f64 = 0.07;

const EPS_P: f64 = 1e-6;

#[inline]
pub fn clip_p(p: f64) -> f64 {
    p.clamp(EPS_P, 1.0 - EPS_P)
}

#[inline]
pub fn logit(p: f64) -> f64 {
    let q = clip_p(p);
    libm::log(q / (1.0 - q))
}

#[inline]
pub fn sigmoid(z: f64) -> f64 {
    let zc = z.clamp(-500.0, 500.0);
    if zc >= 0.0 {
        let e = libm::exp(-zc);
        1.0 / (1.0 + e)
    } else {
        let e = libm::exp(zc);
        e / (1.0 + e)
    }
}

/// Round to nearest cent using IEEE round-half-to-even (PM US `pmus_cent_half_even`).
#[inline]
pub fn round_cent_half_even(usd: f64) -> f64 {
    libm::rint(usd * 100.0) / 100.0
}

/// Exact PM US taker fee in USD: cent-half-even rounded BEFORE applying the 70% rebate.
#[inline]
pub fn pmus_taker_fee_usd(price: f64, qty: f64, now_ns: i64) -> f64 {
    if !price.is_finite() || !qty.is_finite() || qty <= 0.0 {
        return 0.0;
    }
    let p = price.clamp(0.0, 1.0);
    let raw = PMUS_BASE_TAKER_COEF * qty * p * (1.0 - p);
    let billed = round_cent_half_even(raw);
    if now_ns <= REBATE_CUTOFF_NS {
        billed * (1.0 - PMUS_REBATE_SHARE)
    } else {
        billed
    }
}

/// Per-contract PM US taker fee in cents at `now_ns`.
#[inline]
pub fn pmus_taker_fee_cents(price: f64, qty: f64, now_ns: i64) -> f64 {
    if qty <= 0.0 {
        return 0.0;
    }
    100.0 * pmus_taker_fee_usd(price, qty, now_ns) / qty
}

/// Exact Kalshi taker fee in USD: `ceil(0.07 * qty * p * (1 - p) * 100) / 100`.
#[inline]
pub fn kalshi_taker_fee_usd(price: f64, qty: f64) -> f64 {
    if !price.is_finite() || !qty.is_finite() || qty <= 0.0 {
        return 0.0;
    }
    let p = price.clamp(0.0, 1.0);
    let raw = KALSHI_TAKER_COEF * qty * p * (1.0 - p);
    libm::ceil(raw * 100.0 - 1e-12) / 100.0
}

/// Weights and quarantine bounds for the unified Fair-Value Spine.
#[derive(Clone, Copy, Debug)]
pub struct FairSpineConfig {
    pub w_meta: f64,
    pub w_kalshi: f64,
    pub w_perp: f64,
    pub quarantine_tte_s: f64,
    pub quarantine_basis_c: f64,
}

impl Default for FairSpineConfig {
    fn default() -> Self {
        Self { w_meta: 1.0, w_kalshi: 0.35, w_perp: 0.15, quarantine_tte_s: 60.0, quarantine_basis_c: 0.5 }
    }
}

/// Per-tick market inputs to the Fair-Value Spine (zero heap allocation).
#[derive(Clone, Copy, Debug)]
pub struct SpineInput {
    /// Live `<15 ms` Rust CF-BRTI `fair-v1` probability of Up in `[0, 1]`.
    pub brti_fair_up: f64,
    /// Intl-inverted Meta-Oracle residual logit `g(x)`.
    pub delta_meta_logit: f64,
    /// Kalshi WS lead-lag residual logit (`logit(kalshi_mid) - logit(pmus_mid)`).
    pub delta_kalshi_logit: f64,
    /// US perps (Coinbase/Kalshi) basis residual logit.
    pub delta_perp_logit: f64,
    /// Seconds to expiry.
    pub tte_s: f64,
    /// Optional Chainlink TWAP vs CF-BRTI divergence in cents (`|cl - brti|`).
    pub oracle_basis_abs_c: f64,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct SpineOutput {
    pub p_star_up: f64,
    pub quarantined_meta: bool,
}

/// Evaluate `logit(P*) = logit(brti_fair_v1) + w_meta*d_meta + w_kalshi*d_kalshi + w_perp*d_perp`
/// with fail-closed final-60s Chainlink-vs-BRTI boundary quarantine on `d_meta`.
#[inline]
pub fn evaluate_spine(cfg: &FairSpineConfig, inp: &SpineInput) -> SpineOutput {
    let quarantined = !inp.tte_s.is_finite()
        || (inp.tte_s <= cfg.quarantine_tte_s && (!inp.oracle_basis_abs_c.is_finite() || inp.oracle_basis_abs_c > cfg.quarantine_basis_c));

    if !inp.brti_fair_up.is_finite() {
        return SpineOutput { p_star_up: f64::NAN, quarantined_meta: true };
    }

    let meta_term = if quarantined || !inp.delta_meta_logit.is_finite() { 0.0 } else { cfg.w_meta * inp.delta_meta_logit };
    let kalshi_term = if inp.delta_kalshi_logit.is_finite() { cfg.w_kalshi * inp.delta_kalshi_logit } else { 0.0 };
    let perp_term = if inp.delta_perp_logit.is_finite() { cfg.w_perp * inp.delta_perp_logit } else { 0.0 };

    let z = logit(inp.brti_fair_up) + meta_term + kalshi_term + perp_term;
    SpineOutput { p_star_up: sigmoid(z), quarantined_meta: quarantined }
}
