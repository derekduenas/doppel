//! Live & replay NDJSON market-data feed producer for `doppel-core-exec`.
//!
//! Tails a newline-delimited JSON stream containing PM US `marketData` frames, Coinbase `match`
//! ticks (for sub-second spot-impulse + instant fair-value `FairTick` generation), explicit
//! `fair_tick` records, public trades, and feed-reset markers, translating them into
//! [`MarketEvent`] values for [`crate::runner::ExecutionCore`].

use std::collections::VecDeque;
use std::f64::consts::SQRT_2;
use std::fs::File;
use std::io::{BufRead, BufReader, Seek, SeekFrom};
use std::path::PathBuf;
use std::time::Duration;

use serde_json::Value;
use tokio::sync::mpsc;

use crate::auth_feeds::{decode_pmus_book_frame, json_f64_after, json_str_after, KalshiBookUpdate, KalshiOrderBook};
use crate::engines::Side;
use crate::fair_spine::SpineInput;
use crate::live_runtime::wall_ns;
use crate::runner::MarketEvent;

const NS: i64 = 1_000_000_000;

/// Configuration for millisecond spot-impulse -> instant fair-value triggering.
#[derive(Clone, Debug)]
pub struct SpotImpulseConfig {
    pub product_id: String,
    pub lookback_ns: i64,
    pub thresh_usd: f64,
    pub cooldown_ns: i64,
    pub window_open_usd: f64,
    pub window_end_s: i64,
    pub sigma_per_sqrt_s: f64,
    pub max_tte_s: f64,
    /// When > 0 alongside `sigma_mult > 0`, enables live realized-sigma threshold `max(min_thresh_bps, sigma_mult * sigma)`.
    pub min_thresh_bps: f64,
    pub sigma_mult: f64,
    /// When true, emits throttled `MarketEvent::SpotFairUpdate` (20 Hz) for edge-convergence exits.
    pub emit_fair_updates: bool,
    /// When true, vetoes impulses that oppose the trailing 2.5s spot trend (`ret_2500ms * sign(dpx) < 0.5 * |ret|`).
    pub require_trend_align: bool,
    /// Optional delay (ns) before forwarding a `DirectedFairTick` on live WS so higher-gamma
    /// `5m` streams claim any shared cross-stream shock lock before `15m` streams.
    pub impulse_delay_ns: i64,
    /// When true, fuses Binance Vision `@bookTicker` (`USDT` basis-aligned to Coinbase `USD`) for
    /// earlier global breakout detection AND vetoes single-venue Coinbase wicks unconfirmed on Binance.
    pub enable_binance_lead: bool,
    /// When > 0, emits `MarketEvent::ThetaLeaderTick` every `250ms` inside `[6s, theta_max_tte_s]`
    /// whenever spot sits `>= theta_min_dist_bps` beyond `window_open_usd` without reversing.
    pub theta_max_tte_s: f64,
    pub theta_min_dist_bps: f64,
    /// Diffusive volatility calibration scale applied to `current_sigma()` inside `ThetaLeaderTick`
    /// (`0.65` corrects `1s` microstructure bid-ask bounce to true `65s–180s` diffusive volatility).
    pub theta_sigma_scale: f64,
    /// When true, prices `60s` CF-BRTI Asian-TWAP (`[window_end_s - 60 ..= window_end_s - 1]`) for Kalshi.
    pub kalshi_twap_mode: bool,
    /// When true alongside `kalshi_twap_mode`, `ThetaLeaderTick` only fires inside the final `60s` on ITM pullbacks (`K1d`).
    pub dip_hunter_only: bool,
    /// When true, ONLY agreeing global perpetuals (`>= 2` of Binance FAPI/DAPI, Gate, Bybit, OKX) fire `DirectedFairTick`.
    pub perp_only_trigger: bool,
    /// Conservative spot-to-BRTI tracking buffer (bps) applied when unconfirmed fallback spot closes estimate BRTI.
    pub brti_bias_bps: f64,
    /// When true on `BTC-USD`, runs Layer 2 local synthetic CF-BRTI v17 (`doppel-fair::brti::Replica`)
    /// across live constituent L2 orderbooks (Coinbase, Kraken, Bitstamp, Bullish) at `25ms` cadence.
    pub enable_synthetic_l2_brti: bool,
}

impl Default for SpotImpulseConfig {
    fn default() -> Self {
        Self {
            product_id: "BTC-USD".into(),
            lookback_ns: 500_000_000,
            thresh_usd: 25.0,
            cooldown_ns: 20_000_000,
            window_open_usd: 60_000.0,
            window_end_s: 0,
            sigma_per_sqrt_s: 0.00025,
            max_tte_s: 290.0,
            min_thresh_bps: 0.0,
            sigma_mult: 0.0,
            emit_fair_updates: false,
            require_trend_align: false,
            impulse_delay_ns: 0,
            enable_binance_lead: false,
            theta_max_tte_s: 0.0,
            theta_min_dist_bps: 3.0,
            theta_sigma_scale: 1.0,
            kalshi_twap_mode: false,
            dip_hunter_only: false,
            perp_only_trigger: false,
            brti_bias_bps: 0.0,
            enable_synthetic_l2_brti: false,
        }
    }
}

#[inline]
const fn is_perp_lead(venue: LeadVenue) -> bool {
    matches!(venue, LeadVenue::BybitPerp | LeadVenue::OkxSwap | LeadVenue::BinanceFapi | LeadVenue::BinanceDapi | LeadVenue::GatePerp)
}

/// Instantaneous normal-CDF Up probability from live spot vs window opening price.
#[inline]
pub fn instant_fair_up(spot_px: f64, open_px: f64, sigma_per_sqrt_s: f64, tte_s: f64) -> f64 {
    if !spot_px.is_finite() || !open_px.is_finite() || spot_px <= 0.0 || open_px <= 0.0 {
        return 0.5;
    }
    if tte_s <= 0.0 {
        return if spot_px >= open_px { 0.999 } else { 0.001 };
    }
    let sd = (sigma_per_sqrt_s * libm::sqrt(tte_s)).max(1e-6);
    let z = libm::log(spot_px / open_px) / sd;
    let p = 0.5 * libm::erfc(-z / SQRT_2);
    p.clamp(0.001, 0.999)
}

/// External low-latency lead/consensus venues fused alongside primary Coinbase `USD`.
/// With `5` global perpetual venues (`BinanceFapi`, `BinanceDapi`, `GatePerp`, `BybitPerp`, `OkxSwap`)
/// plus `2` NY4/US BRTI anchors (`Coinbase`, `GeminiUsd`), global perps hold a `5-to-2` supermajority
/// in the stack-allocated `[f64; 7]` median—flipping `40–68 ms` before Coinbase while remaining
/// immune to single-venue wicks.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LeadVenue {
    /// Gemini NY4 `top_of_book` (`USD`, `~7.6ms` p10 wire lag from `nyc1`, direct BRTI constituent).
    GeminiUsd = 0,
    /// Bybit `v5` `orderbook.1` linear perpetual (`USDT`, `~73ms` p50, `-56ms` vs Coinbase).
    BybitPerp = 1,
    /// OKX `v5` `bbo-tbt` tick-by-tick swap (`USDT`, `~83–97ms` p50 on port `443`).
    OkxSwap = 2,
    /// Binance USD-M Futures `fstream.binance.com` `@bookTicker` (`USDT`, `~629/s`, `-40ms` vs Coinbase).
    BinanceFapi = 3,
    /// Binance Coin-M Futures `dstream.binance.com` `@bookTicker` (`USD`, `82.6ms` p10, `-67.8ms` vs Coinbase).
    BinanceDapi = 4,
    /// Gate.io USDT Perpetual `fx-ws.gateio.ws` `futures.book_ticker` (`USDT`, `85.6ms` p10, `+60ms` XCorr lead).
    GatePerp = 5,
}

const NUM_LEAD_VENUES: usize = 6;

#[derive(Clone, Debug)]
struct LeadVenueState {
    last_mid: Option<(i64, f64)>,
    basis_ema: Option<f64>,
    last_basis_ns: i64,
    last_push_ns: i64,
    ticks: VecDeque<(i64, f64)>,
    ticks_2500: VecDeque<(i64, f64)>,
}

impl LeadVenueState {
    fn new() -> Self {
        Self {
            last_mid: None,
            basis_ema: None,
            last_basis_ns: i64::MIN / 2,
            last_push_ns: i64::MIN / 2,
            ticks: VecDeque::with_capacity(128),
            ticks_2500: VecDeque::with_capacity(256),
        }
    }
}

/// Rolling millisecond multi-venue spot consensus & lead-race tracker: fuses Coinbase `USD` (`ticker` BBO + `matches`)
/// with Gemini NY4 (`USD`), Bybit Perp (`USDT`), OKX `bbo-tbt` (`USDT`), and Binance Vision `@bookTicker` (`USDT`),
/// computing an outlier-proof trimmed median for `40 Hz` / instant-jump [`MarketEvent::ThetaLeaderTick`] and
/// cross-venue fakeout-vetoed [`MarketEvent::DirectedFairTick`].
#[derive(Clone, Debug)]
pub struct SpotImpulseTracker {
    cfg: SpotImpulseConfig,
    ticks: VecDeque<(i64, f64)>,
    ticks_2500: VecDeque<(i64, f64)>,
    leads: [LeadVenueState; NUM_LEAD_VENUES],
    last_cb_usd: Option<(i64, f64)>,
    last_trigger_ns: i64,
    last_fair_emit_ns: i64,
    last_theta_emit_ns: i64,
    last_theta_fair_side_c: f64,
    prev_closed_sec: Option<(i64, f64)>,
    cur_sec: Option<(i64, f64)>,
    live_var_sum: f64,
    live_var_n: u32,
    official_brti: [Option<(i64, f64)>; 64],
    fallback_sec_closes: [Option<(i64, f64)>; 64],
    /// Layer 3 live `200ms` (`5 Hz`) official CF Benchmarks tick from Kalshi `cfbenchmarks_value_5hz`.
    latest_brti_5hz: Option<(i64, f64)>,
    /// Layer 3 authoritative `15m` running 60s accumulator `(ts_ns, window_size, avg_usd)` from Kalshi `cfbenchmarks_value`.
    official_avg_60s: Option<(i64, usize, f64)>,
    /// Layer 2 local synthetic L2 CF-BRTI v17 `(ts_ns, value_usd)` from constituent L2 books (`25ms` cadence).
    latest_synth_l2_brti: Option<(i64, f64)>,
}

impl SpotImpulseTracker {
    pub fn new(cfg: SpotImpulseConfig) -> Self {
        Self {
            cfg,
            ticks: VecDeque::with_capacity(256),
            ticks_2500: VecDeque::with_capacity(512),
            leads: std::array::from_fn(|_| LeadVenueState::new()),
            last_cb_usd: None,
            last_trigger_ns: i64::MIN / 2,
            last_fair_emit_ns: i64::MIN / 2,
            last_theta_emit_ns: i64::MIN / 2,
            last_theta_fair_side_c: 0.0,
            prev_closed_sec: None,
            cur_sec: None,
            live_var_sum: 0.0,
            live_var_n: 0,
            official_brti: [None; 64],
            fallback_sec_closes: [None; 64],
            latest_brti_5hz: None,
            official_avg_60s: None,
            latest_synth_l2_brti: None,
        }
    }

    pub fn product_id(&self) -> &str {
        &self.cfg.product_id
    }

    pub fn on_official_brti(&mut self, sec_s: i64, val_usd: f64) {
        if sec_s > 0 && val_usd.is_finite() && val_usd > 0.0 {
            self.official_brti[sec_s.rem_euclid(64) as usize] = Some((sec_s, val_usd));
        }
    }

    pub fn on_official_avg_60s(&mut self, ts_ns: i64, window_size: usize, avg_usd: f64) {
        if (1..=60).contains(&window_size) && avg_usd.is_finite() && avg_usd > 0.0 {
            self.official_avg_60s = Some((ts_ns, window_size, avg_usd));
        }
    }

    pub fn on_official_brti_5hz(&mut self, ts_ns: i64, val_usd: f64) -> Option<MarketEvent> {
        if !val_usd.is_finite() || val_usd <= 0.0 {
            return None;
        }
        self.latest_brti_5hz = Some((ts_ns, val_usd));
        if self.cfg.kalshi_twap_mode {
            let tte_s = (self.cfg.window_end_s * NS - ts_ns) as f64 / NS as f64;
            return self.maybe_theta_or_passive_fair(ts_ns, val_usd, self.current_sigma(), tte_s);
        }
        None
    }

    pub fn on_synthetic_l2_brti(&mut self, ts_ns: i64, val_usd: f64) -> Option<MarketEvent> {
        if !val_usd.is_finite() || val_usd <= 0.0 {
            return None;
        }
        self.latest_synth_l2_brti = Some((ts_ns, val_usd));
        if self.cfg.kalshi_twap_mode {
            let tte_s = (self.cfg.window_end_s * NS - ts_ns) as f64 / NS as f64;
            return self.maybe_theta_or_passive_fair(ts_ns, val_usd, self.current_sigma(), tte_s);
        }
        None
    }

    /// Best live index estimate `(px_usd, is_zero_bias)`:
    /// Layer 2 synthetic L2 BRTI (`<= 1.2s`, sanity-checked against 5Hz/fallback) -> Layer 3 `5Hz` official BRTI (`<= 1.2s`) -> fallback.
    #[inline]
    pub fn preferred_brti_spot(&self, ts_ns: i64, fallback_px: f64) -> (f64, bool) {
        let fresh_5hz = self.latest_brti_5hz.filter(|(t, p)| ts_ns.saturating_sub(*t) <= 1_200_000_000 && *p > 0.0).map(|(_, p)| p);
        let anchor = fresh_5hz.unwrap_or(fallback_px);
        if let Some((t_l2, p_l2)) = self.latest_synth_l2_brti {
            if ts_ns.saturating_sub(t_l2) <= 1_200_000_000 && p_l2 > 0.0 && (anchor <= 0.0 || (p_l2 - anchor).abs() <= 0.005 * anchor) {
                return (p_l2, true);
            }
        }
        if let Some(p5) = fresh_5hz {
            return (p5, true);
        }
        (fallback_px, false)
    }

    #[inline]
    fn record_fallback_sec(&mut self, sec_s: i64, px: f64) {
        if sec_s > 0 && px.is_finite() && px > 0.0 {
            self.fallback_sec_closes[sec_s.rem_euclid(64) as usize] = Some((sec_s, px));
        }
    }

    #[inline]
    pub fn current_sigma(&self) -> f64 {
        let base = self.cfg.sigma_per_sqrt_s.max(1e-6);
        if self.cfg.sigma_mult <= 0.0 {
            return base;
        }
        let prior_var = base * base;
        let blended_var = (60.0 * prior_var + self.live_var_sum) / (60.0 + f64::from(self.live_var_n));
        let sig = libm::sqrt(blended_var.max(1e-12));
        let (min_sig, max_sig) = if self.cfg.kalshi_twap_mode {
            match self.cfg.product_id.as_str() {
                "BTC-USD" => (0.00018, 0.00060),
                "ETH-USD" => (0.000252, 0.00084),
                "SOL-USD" | "XRP-USD" => (0.00035, 0.00120),
                _ => ((0.55 * base).max(0.00018), (2.4 * base).max(0.00060)),
            }
        } else if self.cfg.product_id == "BTC-USD" {
            (0.00015, 0.00060)
        } else {
            ((0.55 * base).max(0.00015), (2.4 * base).max(0.00060))
        };
        sig.clamp(min_sig, max_sig)
    }

    fn update_sec_close(&mut self, ts_ns: i64, price: f64) {
        let sec = ts_ns.div_euclid(NS);
        match self.cur_sec {
            None => {
                self.cur_sec = Some((sec, price));
                self.record_fallback_sec(sec, price);
            }
            Some((s, _)) if sec == s => {
                self.cur_sec = Some((sec, price));
                self.record_fallback_sec(sec, price);
            }
            Some((s, prev_px)) if sec > s => {
                for gap_s in s..sec.min(s + 6) {
                    self.record_fallback_sec(gap_s, prev_px);
                }
                self.record_fallback_sec(sec, price);
                if let Some((old_s, old_px)) = self.prev_closed_sec {
                    let dt = s - old_s;
                    if (1..=5).contains(&dt) && old_px > 0.0 && prev_px > 0.0 {
                        let lr = libm::log(prev_px / old_px);
                        self.live_var_sum += (lr * lr) / (dt as f64);
                        self.live_var_n = self.live_var_n.saturating_add(1);
                    }
                }
                self.prev_closed_sec = Some((s, prev_px));
                self.cur_sec = Some((sec, price));
            }
            _ => {}
        }
    }

    /// Exact Kalshi 60-second CF-BRTI Asian-TWAP pricing (`[window_end_s - 60 ..= window_end_s - 1]`).
    /// Returns `(p_yes, n_elapsed_secs, avg_elapsed_usd)`.
    pub fn kalshi_fair_up(&self, ts_ns: i64, p_cur: f64, sigma_cal: f64) -> (f64, usize, f64) {
        let strike = self.cfg.window_open_usd;
        if !p_cur.is_finite() || !strike.is_finite() || p_cur <= 0.0 || strike <= 0.0 {
            return (0.5, 0, p_cur);
        }
        let tte_s = (self.cfg.window_end_s * NS - ts_ns) as f64 / NS as f64;
        let bias_frac = self.cfg.brti_bias_bps.max(0.0) / 10_000.0;
        let sig = sigma_cal.max(1e-6);

        let (live_px, zero_bias_live) = self.preferred_brti_spot(ts_ns, p_cur);
        if tte_s <= 60.0 {
            let now_s = ts_ns.div_euclid(NS);
            let w_start = self.cfg.window_end_s - 60;
            let done_end = (self.cfg.window_end_s - 1).min(now_s - 1);
            let mut sum_off = 0.0f64;
            let mut sum_fb = 0.0f64;
            let mut n_off = 0usize;
            let mut n_fb = 0usize;
            let mut last_seen: Option<f64> = None;
            if done_end >= w_start {
                for s in w_start..=done_end {
                    let idx = s.rem_euclid(64) as usize;
                    if let Some((t, p)) = self.official_brti[idx] {
                        if t == s {
                            sum_off += p;
                            n_off += 1;
                            last_seen = Some(p);
                            continue;
                        }
                    }
                    if let Some((t, p)) = self.fallback_sec_closes[idx] {
                        if t == s {
                            sum_fb += p;
                            n_fb += 1;
                            last_seen = Some(p);
                            continue;
                        }
                    }
                    if let Some(p) = last_seen {
                        sum_fb += p;
                        n_fb += 1;
                    }
                }
            }
            // Prefer Kalshi's authoritative `last_60s_windowed_average_15min` accumulator when fresh and >= local official ticks.
            if let Some((t_avg, w_size, w_avg)) = self.official_avg_60s {
                if ts_ns.saturating_sub(t_avg) <= 3 * NS && w_size >= n_off && w_size <= 60 {
                    sum_off = w_avg * (w_size as f64);
                    n_off = w_size;
                    sum_fb = 0.0;
                    n_fb = 0;
                }
            }
            let n_done = n_off + n_fb;
            if n_done > 0 {
                let tau = (60 - n_done).max(1) as f64;
                let mu_raw = (sum_off + sum_fb + tau * live_px) / 60.0;
                let mult = if mu_raw >= strike { 1.0 - bias_frac } else { 1.0 + bias_frac };
                let live_eff = if zero_bias_live { live_px } else { live_px * mult };
                let mu_eff = (sum_off + sum_fb * mult + tau * live_eff) / 60.0;
                let avg_done = (sum_off + sum_fb * mult) / (n_done as f64);
                let basis_std = if zero_bias_live {
                    0.00012 * (n_fb as f64 / 60.0) + 0.00002 * (tau / 60.0)
                } else {
                    0.00012 * (((n_fb as f64) + tau) / 60.0)
                };
                let var_rem = sig * sig * (tau * (tau + 1.0) * (2.0 * tau + 1.0) / 21_600.0) + basis_std * basis_std;
                let denom = (live_px * libm::sqrt(var_rem.max(1e-16))).max(1e-8);
                let z = (mu_eff - strike) / denom;
                let p_yes = (0.5 * libm::erfc(-z / SQRT_2)).clamp(0.001, 0.999);
                return (p_yes, n_done, avg_done);
            }
        }

        let mult = if live_px >= strike { 1.0 - bias_frac } else { 1.0 + bias_frac };
        let p_eff = if zero_bias_live { live_px } else { live_px * mult };
        let eff_t = (tte_s - 39.5).max(1.0);
        let b_std = if zero_bias_live { 0.00003 } else { 0.00012 };
        let var = sig * sig * eff_t + b_std * b_std;
        let sd = libm::sqrt(var.max(1e-16)).max(1e-6);
        let z = libm::log(p_eff / strike) / sd;
        let p_yes = (0.5 * libm::erfc(-z / SQRT_2)).clamp(0.001, 0.999);
        (p_yes, 0, p_eff)
    }

    fn refresh_venue_basis(&mut self, idx: usize, ts_ns: i64) {
        let Some((t_cb, p_cb)) = self.last_cb_usd else {
            return;
        };
        let Some((t_v, p_v)) = self.leads[idx].last_mid else {
            return;
        };
        if ts_ns.saturating_sub(t_cb) > 3 * NS || ts_ns.saturating_sub(t_v) > 3 * NS || (t_cb - t_v).abs() > 2 * NS {
            return;
        }
        let raw_basis = p_v - p_cb;
        if raw_basis.abs() > 0.02 * p_cb {
            return;
        }
        let st = &mut self.leads[idx];
        match st.basis_ema {
            None => {
                st.basis_ema = Some(raw_basis);
                st.last_basis_ns = ts_ns;
            }
            Some(prev) => {
                let dt_s = ((ts_ns.saturating_sub(st.last_basis_ns)) as f64 / NS as f64).clamp(0.0, 3.0);
                let alpha = (dt_s / 15.0).clamp(0.0, 0.20);
                st.basis_ema = Some(prev + alpha * (raw_basis - prev));
                st.last_basis_ns = ts_ns;
            }
        }
    }

    fn refresh_all_bases(&mut self, ts_ns: i64) {
        for idx in 0..NUM_LEAD_VENUES {
            self.refresh_venue_basis(idx, ts_ns);
        }
    }

    /// Outlier-proof composite `USD` spot across Coinbase + all fresh (`<= 1.0s`) basis-aligned lead venues.
    /// Uses stack-only median (`[f64; 5]`, zero heap allocation) when `>= 3` venues are live so any single-venue
    /// wick is completely ignored while genuine multi-venue moves propagate immediately.
    #[inline]
    pub fn composite_usd(&self, ts_ns: i64) -> Option<f64> {
        let mut buf = [0.0f64; NUM_LEAD_VENUES + 1];
        let mut n = 0usize;
        let fresh_cb = self.last_cb_usd.filter(|(t, p)| ts_ns.saturating_sub(*t) <= 1_500_000_000 && *p > 0.0).map(|(_, p)| p);
        if let Some(p_cb) = fresh_cb {
            buf[n] = p_cb;
            n += 1;
        }
        for st in &self.leads {
            if let (Some((t_v, p_v)), Some(basis)) = (st.last_mid, st.basis_ema) {
                if ts_ns.saturating_sub(t_v) <= NS {
                    let synth = p_v - basis;
                    if synth > 0.0 && fresh_cb.is_none_or(|cb| (synth - cb).abs() <= 0.005 * cb) {
                        buf[n] = synth;
                        n += 1;
                    }
                }
            }
        }
        if n == 0 {
            return None;
        }
        if n < 3 {
            return fresh_cb.or(Some(buf[0]));
        }
        let slice = &mut buf[..n];
        slice.sort_by(|a, b| a.total_cmp(b));
        if n % 2 == 1 {
            Some(slice[n / 2])
        } else {
            Some(0.5 * (slice[n / 2 - 1] + slice[n / 2]))
        }
    }

    fn emit_theta_tick(&mut self, ts_ns: i64, fair_up: f64, tte_s: f64, allowed_side: Side) -> Option<MarketEvent> {
        let fair_side_c = 100.0 * if allowed_side == Side::BuyUp { fair_up } else { 1.0 - fair_up };
        let dt_emit = ts_ns.saturating_sub(self.last_theta_emit_ns);
        // Emit at 40 Hz (25ms) OR immediately (0 us wait) on any >= +0.4c fair-value jump!
        if dt_emit >= 25_000_000 || (fair_side_c - self.last_theta_fair_side_c) >= 0.4 {
            self.last_theta_emit_ns = ts_ns;
            self.last_theta_fair_side_c = fair_side_c;
            return Some(MarketEvent::ThetaLeaderTick { ts_ns, fair_up, tte_s, allowed_side });
        }
        None
    }

    fn maybe_theta_or_passive_fair(&mut self, ts_ns: i64, fallback_px: f64, sigma: f64, tte_s: f64) -> Option<MarketEvent> {
        let price = if self.cfg.enable_binance_lead { self.composite_usd(ts_ns).unwrap_or(fallback_px) } else { fallback_px };
        if self.cfg.theta_max_tte_s > 0.0 && (6.0..=self.cfg.theta_max_tte_s).contains(&tte_s) {
            let open_px = self.cfg.window_open_usd;
            if open_px > 0.0 {
                let scale = if self.cfg.theta_sigma_scale > 0.0 { self.cfg.theta_sigma_scale.clamp(0.1, 2.0) } else { 1.0 };
                let theta_sigma = (sigma * scale).max(1e-6);
                if self.cfg.kalshi_twap_mode && self.cfg.dip_hunter_only {
                    if tte_s >= 8.0 {
                        let (live_px, _) = self.preferred_brti_spot(ts_ns, price);
                        let (fair_up, n_done, avg_done) = self.kalshi_fair_up(ts_ns, live_px, theta_sigma);
                        if n_done >= 8 {
                            let avg_dist_bps = 10_000.0 * (avg_done - open_px) / open_px;
                            let min_bps = self.cfg.theta_min_dist_bps.max(0.0);
                            if avg_dist_bps >= min_bps && live_px <= avg_done {
                                return self.emit_theta_tick(ts_ns, fair_up, tte_s, Side::BuyUp);
                            }
                            if -avg_dist_bps >= min_bps && live_px >= avg_done {
                                return self.emit_theta_tick(ts_ns, fair_up, tte_s, Side::SellUp);
                            }
                        }
                    }
                    return None;
                }
                if self.cfg.kalshi_twap_mode {
                    let (live_px, _) = self.preferred_brti_spot(ts_ns, price);
                    let (fair_up, _, _) = self.kalshi_fair_up(ts_ns, live_px, theta_sigma);
                    let dist_bps = 10_000.0 * (live_px - open_px).abs() / open_px;
                    if dist_bps >= self.cfg.theta_min_dist_bps.max(0.0) {
                        let allowed_side = if fair_up >= 0.5 { Side::BuyUp } else { Side::SellUp };
                        if let Some(ev) = self.emit_theta_tick(ts_ns, fair_up, tte_s, allowed_side) {
                            return Some(ev);
                        }
                    }
                    return None;
                }
                let dist_bps = 10_000.0 * (price - open_px).abs() / open_px;
                if dist_bps >= self.cfg.theta_min_dist_bps.max(0.0) {
                    let allowed_side = if price > open_px { Side::BuyUp } else { Side::SellUp };
                    let dir = if allowed_side == Side::BuyUp { 1.0 } else { -1.0 };
                    let non_reversing = match self.ticks_2500.front() {
                        Some(&(_, b25)) if b25 > 0.0 => ((price - b25) / b25) * dir >= -0.0001,
                        _ => true,
                    };
                    if non_reversing {
                        let fair_up = if self.cfg.kalshi_twap_mode {
                            self.kalshi_fair_up(ts_ns, price, theta_sigma).0
                        } else {
                            instant_fair_up(price, open_px, theta_sigma, tte_s)
                        };
                        if let Some(ev) = self.emit_theta_tick(ts_ns, fair_up, tte_s, allowed_side) {
                            return Some(ev);
                        }
                    }
                }
            }
        }
        if !self.cfg.emit_fair_updates || ts_ns.saturating_sub(self.last_fair_emit_ns) < 50_000_000 {
            return None;
        }
        self.last_fair_emit_ns = ts_ns;
        let fair_up = if self.cfg.kalshi_twap_mode {
            self.kalshi_fair_up(ts_ns, price, sigma).0
        } else {
            instant_fair_up(price, self.cfg.window_open_usd, sigma, tte_s.max(1.0))
        };
        Some(MarketEvent::SpotFairUpdate { ts_ns, fair_up })
    }

    fn build_directed_tick(&mut self, ts_ns: i64, price_usd: f64, base_px_usd: f64, sigma: f64, tte_s: f64) -> MarketEvent {
        self.last_trigger_ns = ts_ns;
        self.last_fair_emit_ns = ts_ns;
        let lookback = self.cfg.lookback_ns.max(0);
        let (brti_fair_up, base_fair_up) = if self.cfg.kalshi_twap_mode {
            let sig_cal =
                (sigma * if self.cfg.theta_sigma_scale > 0.0 { self.cfg.theta_sigma_scale.clamp(0.1, 2.0) } else { 0.80 }).max(1e-6);
            (self.kalshi_fair_up(ts_ns, price_usd, sig_cal).0, self.kalshi_fair_up(ts_ns.saturating_sub(lookback), base_px_usd, sig_cal).0)
        } else {
            let base_tte_s = tte_s + (lookback as f64 / NS as f64);
            (
                instant_fair_up(price_usd, self.cfg.window_open_usd, sigma, tte_s),
                instant_fair_up(base_px_usd, self.cfg.window_open_usd, sigma, base_tte_s),
            )
        };
        let allowed_side = if price_usd >= base_px_usd { Side::BuyUp } else { Side::SellUp };
        let impulse_delta_c = 100.0
            * if allowed_side == Side::BuyUp { (brti_fair_up - base_fair_up).max(0.0) } else { (base_fair_up - brti_fair_up).max(0.0) };
        MarketEvent::DirectedFairTick {
            ts_ns,
            spine: SpineInput {
                brti_fair_up,
                delta_meta_logit: 0.0,
                delta_kalshi_logit: 0.0,
                delta_perp_logit: 0.0,
                tte_s,
                oracle_basis_abs_c: 0.0,
            },
            allowed_side,
            impulse_delta_c,
        }
    }

    /// Process a real-time BBO update from any external lead venue (`GeminiUsd`, `BybitPerp`, `OkxSwap`, `Binance*`, `GatePerp`).
    pub fn on_lead_venue_bbo(&mut self, venue: LeadVenue, ts_ns: i64, bid: f64, ask: f64) -> Option<MarketEvent> {
        if !self.cfg.enable_binance_lead || !bid.is_finite() || !ask.is_finite() || bid <= 0.0 || ask <= bid || (ask - bid) / bid > 0.0015 {
            return None;
        }
        let idx = venue as usize;
        let mid = 0.5 * (bid + ask);
        // Capture current basis BEFORE updating EMA so a fresh venue breakout is 100% preserved.
        let prior_basis = self.leads[idx].basis_ema;
        self.leads[idx].last_mid = Some((ts_ns, mid));
        if prior_basis.is_none() {
            self.refresh_venue_basis(idx, ts_ns);
        }
        if ts_ns.saturating_sub(self.leads[idx].last_push_ns) >= 10_000_000 {
            let lb_ns = self.cfg.lookback_ns;
            let st = &mut self.leads[idx];
            st.last_push_ns = ts_ns;
            st.ticks.push_back((ts_ns, mid));
            let c1 = ts_ns.saturating_sub(lb_ns);
            while let Some(&(t, _)) = st.ticks.front() {
                if t < c1 {
                    st.ticks.pop_front();
                } else {
                    break;
                }
            }
            st.ticks_2500.push_back((ts_ns, mid));
            let c25 = ts_ns.saturating_sub(2_500_000_000);
            while let Some(&(t, _)) = st.ticks_2500.front() {
                if t < c25 {
                    st.ticks_2500.pop_front();
                } else {
                    break;
                }
            }
        }
        let basis = prior_basis.or(self.leads[idx].basis_ema)?;
        let synth_usd = mid - basis;
        if synth_usd <= 0.0 {
            return None;
        }
        let sigma = self.current_sigma();
        let tte_s = (self.cfg.window_end_s * NS - ts_ns) as f64 / NS as f64;
        if self.leads[idx].ticks.len() < 2 || (self.cfg.perp_only_trigger && !is_perp_lead(venue)) {
            return self.maybe_theta_or_passive_fair(ts_ns, synth_usd, sigma, tte_s);
        }
        let base_mid = self.leads[idx].ticks.front()?.1;
        let base_synth_usd = (base_mid - basis).max(1e-6);
        let dpx = synth_usd - base_synth_usd;
        let eff_thresh_usd = if self.cfg.min_thresh_bps > 0.0 && self.cfg.sigma_mult > 0.0 {
            base_synth_usd * (self.cfg.min_thresh_bps / 10_000.0).max(self.cfg.sigma_mult * sigma)
        } else {
            self.cfg.thresh_usd
        };
        if dpx.abs() < eff_thresh_usd
            || !(8.0..=self.cfg.max_tte_s).contains(&tte_s)
            || ts_ns.saturating_sub(self.last_trigger_ns) < self.cfg.cooldown_ns
        {
            return self.maybe_theta_or_passive_fair(ts_ns, synth_usd, sigma, tte_s);
        }
        let ret = dpx / base_mid;
        let side_sign = if dpx > 0.0 { 1.0 } else { -1.0 };
        if self.cfg.require_trend_align && self.leads[idx].ticks_2500.len() >= 2 {
            let b25 = self.leads[idx].ticks_2500.front()?.1;
            let ret25 = (mid - b25) / b25;
            if ret25 * side_sign < 0.5 * ret.abs() {
                return self.maybe_theta_or_passive_fair(ts_ns, synth_usd, sigma, tte_s);
            }
        }
        if self.cfg.perp_only_trigger {
            let mut agree_perps = 0usize;
            for v_idx in 1..NUM_LEAD_VENUES {
                let st = &self.leads[v_idx];
                if let (Some((t_v, cur_v)), Some(&(_, base_v))) = (st.last_mid, st.ticks.front()) {
                    if ts_ns.saturating_sub(t_v) <= NS && base_v > 0.0 && ((cur_v - base_v) / base_v) * side_sign >= 0.35 * ret.abs() {
                        agree_perps += 1;
                    }
                }
            }
            if agree_perps < 2 {
                return self.maybe_theta_or_passive_fair(ts_ns, synth_usd, sigma, tte_s);
            }
        }
        // Veto if fresh Coinbase USD is actively moving in the opposite direction (> -1.0 bps opposing).
        if let (Some((t_cb, cur_cb)), Some(&(_, base_cb))) = (self.last_cb_usd, self.ticks.front()) {
            if ts_ns.saturating_sub(t_cb) <= NS && base_cb > 0.0 {
                let ret_cb = (cur_cb - base_cb) / base_cb;
                if ret_cb * side_sign < -0.0001 {
                    return self.maybe_theta_or_passive_fair(ts_ns, synth_usd, sigma, tte_s);
                }
            }
        }
        Some(self.build_directed_tick(ts_ns, synth_usd, base_synth_usd, sigma, tte_s))
    }

    /// Backwards-compatible convenience entry point for Binance `@bookTicker` BBO updates.
    #[inline]
    pub fn on_binance_bbo(&mut self, ts_ns: i64, bid_usdt: f64, ask_usdt: f64) -> Option<MarketEvent> {
        self.on_lead_venue_bbo(LeadVenue::BinanceFapi, ts_ns, bid_usdt, ask_usdt)
    }

    pub fn on_spot_match(&mut self, ts_ns: i64, price: f64) -> Option<MarketEvent> {
        if !price.is_finite() || price <= 0.0 {
            return None;
        }
        self.last_cb_usd = Some((ts_ns, price));
        self.update_sec_close(ts_ns, price);
        self.ticks.push_back((ts_ns, price));
        let cutoff = ts_ns.saturating_sub(self.cfg.lookback_ns);
        while let Some(&(t, _)) = self.ticks.front() {
            if t < cutoff {
                self.ticks.pop_front();
            } else {
                break;
            }
        }
        if self.cfg.require_trend_align || self.cfg.theta_max_tte_s > 0.0 {
            self.ticks_2500.push_back((ts_ns, price));
            let c25 = ts_ns.saturating_sub(2_500_000_000);
            while let Some(&(t, _)) = self.ticks_2500.front() {
                if t < c25 {
                    self.ticks_2500.pop_front();
                } else {
                    break;
                }
            }
        }
        let sigma = self.current_sigma();
        let tte_s = (self.cfg.window_end_s * NS - ts_ns) as f64 / NS as f64;
        if self.cfg.perp_only_trigger || self.ticks.len() < 2 {
            self.refresh_all_bases(ts_ns);
            return self.maybe_theta_or_passive_fair(ts_ns, price, sigma, tte_s);
        }
        let base_px = self.ticks.front()?.1;
        let dpx = price - base_px;
        let eff_thresh_usd = if self.cfg.min_thresh_bps > 0.0 && self.cfg.sigma_mult > 0.0 {
            base_px * (self.cfg.min_thresh_bps / 10_000.0).max(self.cfg.sigma_mult * sigma)
        } else {
            self.cfg.thresh_usd
        };
        if dpx.abs() < eff_thresh_usd {
            self.refresh_all_bases(ts_ns);
            return self.maybe_theta_or_passive_fair(ts_ns, price, sigma, tte_s);
        }
        if !(8.0..=self.cfg.max_tte_s).contains(&tte_s) || ts_ns.saturating_sub(self.last_trigger_ns) < self.cfg.cooldown_ns {
            return self.maybe_theta_or_passive_fair(ts_ns, price, sigma, tte_s);
        }
        let ret = dpx / base_px;
        let side_sign = if dpx > 0.0 { 1.0 } else { -1.0 };
        if self.cfg.require_trend_align && self.ticks_2500.len() >= 2 {
            let b25 = self.ticks_2500.front()?.1;
            let ret25 = (price - b25) / b25;
            if ret25 * side_sign < 0.5 * ret.abs() {
                return self.maybe_theta_or_passive_fair(ts_ns, price, sigma, tte_s);
            }
        }
        // Multi-venue fakeout veto: if ANY external global venue is fresh (<= 1.5s), require at least one
        // fresh global venue to confirm >= 35% of the Coinbase move!
        if self.cfg.enable_binance_lead {
            let mut any_fresh = false;
            let mut any_confirmed = false;
            for st in &self.leads {
                if let (Some((t_v, cur_v)), Some(&(_, base_v))) = (st.last_mid, st.ticks.front()) {
                    if ts_ns.saturating_sub(t_v) <= 1_500_000_000 && base_v > 0.0 {
                        any_fresh = true;
                        let ret_v = (cur_v - base_v) / base_v;
                        if ret_v * side_sign >= 0.35 * ret.abs() {
                            any_confirmed = true;
                            break;
                        }
                    }
                }
            }
            if any_fresh && !any_confirmed {
                return self.maybe_theta_or_passive_fair(ts_ns, price, sigma, tte_s);
            }
        }
        self.refresh_all_bases(ts_ns);
        Some(self.build_directed_tick(ts_ns, price, base_px, sigma, tte_s))
    }
}

fn json_f64(v: Option<&Value>) -> Option<f64> {
    let v = v?;
    v.as_f64().or_else(|| v.as_str().and_then(|s| s.parse::<f64>().ok())).filter(|x| x.is_finite())
}

fn json_i64(v: Option<&Value>) -> Option<i64> {
    let v = v?;
    v.as_i64().or_else(|| v.as_u64().and_then(|u| i64::try_from(u).ok()))
}

fn frame_slug(v: &Value) -> Option<&str> {
    v.get("marketSlug")
        .or_else(|| v.get("slug"))
        .or_else(|| v.get("marketData").and_then(|md| md.get("marketSlug").or_else(|| md.get("slug"))))
        .and_then(|s| s.as_str())
}

/// Decode one NDJSON line into a [`MarketEvent`] for `target_slug`, advancing `seq` on PM US books.
pub fn decode_feed_line(line: &str, target_slug: &str, seq: &mut u64) -> Option<MarketEvent> {
    decode_feed_line_with_book_and_spot(line, target_slug, seq, None, None)
}

/// Decode one NDJSON line with optional spot-impulse tracking.
pub fn decode_feed_line_with_spot(
    line: &str,
    target_slug: &str,
    seq: &mut u64,
    spot: Option<&mut SpotImpulseTracker>,
) -> Option<MarketEvent> {
    decode_feed_line_with_book_and_spot(line, target_slug, seq, None, spot)
}

fn lead_venue_from_name(name: &str) -> Option<LeadVenue> {
    match name {
        "gemini_usd" => Some(LeadVenue::GeminiUsd),
        "bybit_perp" => Some(LeadVenue::BybitPerp),
        "okx_swap" => Some(LeadVenue::OkxSwap),
        "binance_fapi" => Some(LeadVenue::BinanceFapi),
        "binance_dapi" => Some(LeadVenue::BinanceDapi),
        "gate_perp" => Some(LeadVenue::GatePerp),
        _ => None,
    }
}

/// Decode one NDJSON line with optional Kalshi L2 WS orderbook + multi-venue spot/perp/BRTI tracker.
pub fn decode_feed_line_with_book_and_spot(
    line: &str,
    target_slug: &str,
    seq: &mut u64,
    kalshi_book: Option<&mut KalshiOrderBook>,
    spot: Option<&mut SpotImpulseTracker>,
) -> Option<MarketEvent> {
    let v: Value = serde_json::from_str(line.trim()).ok()?;
    let ts_ns = json_i64(v.get("ts_ns").or_else(|| v.get("tw")).or_else(|| v.get("received_ns"))).unwrap_or_else(wall_ns);
    let kind = v.get("kind").or_else(|| v.get("ctl")).and_then(|k| k.as_str()).unwrap_or("");
    let typ = v.get("type").and_then(|t| t.as_str()).unwrap_or("");

    if let Some(tracker) = spot {
        if kind == "official_brti" {
            let sec_s = json_i64(v.get("sec_s"))?;
            let px = json_f64(v.get("price"))?;
            tracker.on_official_brti(sec_s, px);
            return None;
        }
        if kind == "perp_bbo" {
            let venue_name = v.get("venue").and_then(|s| s.as_str())?;
            let venue = lead_venue_from_name(venue_name)?;
            let bid = json_f64(v.get("bid"))?;
            let ask = json_f64(v.get("ask"))?;
            return tracker.on_lead_venue_bbo(venue, ts_ns, bid, ask);
        }
        // Support Coinbase match frames directly or wrapped inside a tape envelope's `raw` JSON string.
        let candidate = if typ == "match" {
            Some(v.clone())
        } else if let Some(raw_str) = v.get("raw").and_then(|r| r.as_str()) {
            serde_json::from_str::<Value>(raw_str).ok().filter(|r| r.get("type").and_then(|t| t.as_str()) == Some("match"))
        } else {
            None
        };
        if let Some(m) = candidate {
            if m.get("product_id").and_then(|p| p.as_str()) == Some(tracker.product_id()) {
                let px = json_f64(m.get("price"))?;
                return tracker.on_spot_match(ts_ns, px);
            }
            return None;
        }
    }

    if matches!(typ, "orderbook_snapshot" | "orderbook_delta") {
        if let Some(kb) = kalshi_book {
            return match kb.apply_frame(target_slug, ts_ns, &v) {
                KalshiBookUpdate::Book(ev) => Some(ev),
                KalshiBookUpdate::GapReset => Some(MarketEvent::KalshiFeedReset { ts_ns }),
                KalshiBookUpdate::Ignored => None,
            };
        }
    }

    if let Some(slug) = frame_slug(&v) {
        if slug != target_slug {
            return None;
        }
    }

    if matches!(kind, "feed_reset" | "reconnect") {
        *seq = 0;
        return Some(MarketEvent::PmusFeedReset { ts_ns });
    }
    if kind == "kalshi_feed_reset" {
        if let Some(kb) = kalshi_book {
            kb.reset();
        }
        return Some(MarketEvent::KalshiFeedReset { ts_ns });
    }

    if kind == "fair_tick" || v.get("brti_fair_up").is_some() {
        let brti_fair_up = json_f64(v.get("brti_fair_up"))?;
        let tte_s = json_f64(v.get("tte_s"))?;
        if !(0.0..=1.0).contains(&brti_fair_up) || tte_s < 0.0 {
            return None;
        }
        return Some(MarketEvent::FairTick {
            ts_ns,
            spine: SpineInput {
                brti_fair_up,
                delta_meta_logit: json_f64(v.get("delta_meta_logit")).unwrap_or(0.0),
                delta_kalshi_logit: json_f64(v.get("delta_kalshi_logit")).unwrap_or(0.0),
                delta_perp_logit: json_f64(v.get("delta_perp_logit")).unwrap_or(0.0),
                tte_s,
                oracle_basis_abs_c: json_f64(v.get("oracle_basis_abs_c")).unwrap_or(0.0),
            },
        });
    }

    if kind == "public_trade" {
        let qty = json_f64(v.get("qty"))?;
        let is_buy_up = v.get("is_buy_up").and_then(|b| b.as_bool())?;
        let is_donor = v.get("is_donor").and_then(|b| b.as_bool()).unwrap_or(false);
        if qty <= 0.0 {
            return None;
        }
        return Some(MarketEvent::PublicTrade { ts_ns, qty, is_buy_up, is_donor });
    }

    // Default: attempt PM US marketData book frame decode.
    if v.get("marketData").is_some() || v.get("bids").is_some() {
        let next_seq = json_i64(v.get("seq")).and_then(|s| u64::try_from(s).ok()).unwrap_or_else(|| {
            *seq = seq.saturating_add(1);
            *seq
        });
        if next_seq > *seq {
            *seq = next_seq;
        }
        return decode_pmus_book_frame(ts_ns, next_seq, &v);
    }

    None
}

/// Spawn a background task reading/tailing `path` into `tx`.
/// When `follow == false`, reads the file to EOF and exits (closing `tx` cleanly for replay/drills).
/// When `follow == true`, polls for newly appended lines every `poll_interval`.
pub fn spawn_jsonl_feed_tailer(
    path: PathBuf,
    target_slug: String,
    follow: bool,
    poll_interval: Duration,
    spot_cfg: Option<SpotImpulseConfig>,
    tx: mpsc::Sender<MarketEvent>,
) -> tokio::task::JoinHandle<()> {
    tokio::spawn(async move {
        let mut seq = 0u64;
        let mut offset = 0u64;
        let mut buf = String::new();
        let mut kalshi_book = KalshiOrderBook::default();
        let mut spot = spot_cfg.map(SpotImpulseTracker::new);

        loop {
            match File::open(&path) {
                Ok(mut f) => {
                    if let Ok(meta) = f.metadata() {
                        if meta.len() < offset {
                            // File truncated/rotated: reset offset and notify core of feed reset.
                            offset = 0;
                            seq = 0;
                            kalshi_book.reset();
                            let _ = tx.send(MarketEvent::PmusFeedReset { ts_ns: wall_ns() }).await;
                        }
                    }
                    if f.seek(SeekFrom::Start(offset)).is_ok() {
                        let mut reader = BufReader::new(f);
                        loop {
                            buf.clear();
                            match reader.read_line(&mut buf) {
                                Ok(0) => break,
                                Ok(n) => {
                                    if !buf.ends_with('\n') && follow {
                                        // Partial line still being written; retry on next poll.
                                        break;
                                    }
                                    offset += n as u64;
                                    if let Some(ev) = decode_feed_line_with_book_and_spot(
                                        &buf,
                                        &target_slug,
                                        &mut seq,
                                        Some(&mut kalshi_book),
                                        spot.as_mut(),
                                    ) {
                                        if tx.send(ev).await.is_err() {
                                            return;
                                        }
                                    }
                                }
                                Err(_) => break,
                            }
                        }
                    }
                }
                Err(_) if !follow => return,
                Err(_) => {}
            }

            if !follow {
                return;
            }
            tokio::time::sleep(poll_interval).await;
        }
    })
}

#[inline]
fn parse_nested_first_level_px(haystack: &str, key: &str) -> Option<f64> {
    let idx = haystack.find(key)?;
    let rest = haystack[idx + key.len()..].trim_start();
    let rest = rest.strip_prefix(':')?.trim_start();
    let rest = rest.strip_prefix('[')?.trim_start();
    let rest = rest.strip_prefix('[')?.trim_start();
    let token = if let Some(inner) = rest.strip_prefix('"') {
        let end = inner.find('"')?;
        &inner[..end]
    } else {
        let end = rest.find(|c: char| !(c.is_ascii_digit() || matches!(c, '.' | '-' | '+'))).unwrap_or(rest.len());
        &rest[..end]
    };
    token.parse::<f64>().ok().filter(|v| v.is_finite() && *v > 0.0)
}

/// Zero-allocation Coinbase Exchange WS fast parser (`ticker` BBO mid + `match` trade price).
#[inline]
pub fn parse_coinbase_fast(txt: &str, expected_product: &str) -> Option<f64> {
    let kind = json_str_after(txt, "\"type\"")?;
    if !matches!(kind, "ticker" | "match") {
        return None;
    }
    if json_str_after(txt, "\"product_id\"")? != expected_product {
        return None;
    }
    if kind == "ticker" {
        let b = json_f64_after(txt, "\"best_bid\"")?;
        let a = json_f64_after(txt, "\"best_ask\"")?;
        if b > 0.0 && a > b && (a - b) / b <= 0.0015 {
            return Some(0.5 * (b + a));
        }
        return None;
    }
    json_f64_after(txt, "\"price\"").filter(|p| *p > 0.0)
}

/// Zero-allocation Binance Vision `@bookTicker` fast parser.
#[inline]
pub fn parse_binance_bbo_fast(txt: &str) -> Option<(f64, f64)> {
    let b = json_f64_after(txt, "\"b\"")?;
    let a = json_f64_after(txt, "\"a\"")?;
    (b > 0.0 && a > b).then_some((b, a))
}

/// Zero-allocation Bybit `v5` `orderbook.1` fast parser.
#[inline]
pub fn parse_bybit_bbo_fast(txt: &str) -> Option<(f64, f64)> {
    let data_idx = txt.find("\"data\"")?;
    let data = &txt[data_idx + 6..];
    let b = parse_nested_first_level_px(data, "\"b\"")?;
    let a = parse_nested_first_level_px(data, "\"a\"")?;
    (b > 0.0 && a > b).then_some((b, a))
}

/// Zero-allocation OKX `v5` `bbo-tbt` fast parser.
#[inline]
pub fn parse_okx_bbo_fast(txt: &str) -> Option<(f64, f64)> {
    let data_idx = txt.find("\"data\"")?;
    let data = &txt[data_idx + 6..];
    let b = parse_nested_first_level_px(data, "\"bids\"")?;
    let a = parse_nested_first_level_px(data, "\"asks\"")?;
    (b > 0.0 && a > b).then_some((b, a))
}

/// Zero-allocation Gate.io USDT Perpetual `futures.book_ticker` fast parser.
#[inline]
pub fn parse_gate_bbo_fast(txt: &str) -> Option<(f64, f64)> {
    let res_idx = txt.find("\"result\"")?;
    let res = &txt[res_idx + 8..];
    let b = json_f64_after(res, "\"b\"")?;
    let a = json_f64_after(res, "\"a\"")?;
    (b > 0.0 && a > b).then_some((b, a))
}

/// Zero-allocation stateful Gemini NY4 `top_of_book` fast parser (`events[]` initial + single-sided deltas).
pub fn update_gemini_tob_fast(txt: &str, cur_bid: &mut Option<f64>, cur_ask: &mut Option<f64>) -> Option<(f64, f64)> {
    let ev_idx = txt.find("\"events\"")?;
    let rest = &txt[ev_idx + 8..];
    let bytes = rest.as_bytes();
    let mut updated = false;
    let mut obj_start: Option<usize> = None;
    let mut depth = 0i32;
    let mut in_str = false;
    let mut esc = false;
    for (i, &ch) in bytes.iter().enumerate() {
        if in_str {
            if esc {
                esc = false;
            } else if ch == b'\\' {
                esc = true;
            } else if ch == b'"' {
                in_str = false;
            }
            continue;
        }
        match ch {
            b'"' => in_str = true,
            b'{' => {
                if depth == 0 {
                    obj_start = Some(i);
                }
                depth += 1;
            }
            b'}' => {
                depth -= 1;
                if depth == 0 {
                    if let Some(st) = obj_start.take() {
                        let obj = &rest[st..=i];
                        if json_str_after(obj, "\"type\"") == Some("change") {
                            if let (Some(px), Some(rem), Some(side)) =
                                (json_f64_after(obj, "\"price\""), json_f64_after(obj, "\"remaining\""), json_str_after(obj, "\"side\""))
                            {
                                if px > 0.0 && rem > 0.0 {
                                    match side {
                                        "bid" => {
                                            *cur_bid = Some(px);
                                            updated = true;
                                        }
                                        "ask" => {
                                            *cur_ask = Some(px);
                                            updated = true;
                                        }
                                        _ => {}
                                    }
                                }
                            }
                        }
                    }
                }
            }
            b']' if depth == 0 => break,
            _ => {}
        }
    }
    if !updated {
        return None;
    }
    let (b, a) = ((*cur_bid)?, (*cur_ask)?);
    (b > 0.0 && a > b && (a - b) / b <= 0.0015).then_some((b, a))
}

/// Direct in-process WebSocket producers (`--features live`, `--live-ws`): zero disk I/O,
/// zero heap allocation on hot frame decode, `TCP_NODELAY` enabled on all sockets (`<2 us` decode-to-channel).
#[cfg(feature = "live")]
pub mod live_ws {
    use super::*;
    use crate::auth_feeds::decode_pmus_book_str;
    use futures_util::{SinkExt, StreamExt};
    use serde_json::json;
    use tokio_tungstenite::tungstenite::client::IntoClientRequest;
    use tokio_tungstenite::tungstenite::http::header::{HeaderName, HeaderValue};
    use tokio_tungstenite::tungstenite::Message;

    pub const COINBASE_WS_URL: &str = "wss://ws-feed.exchange.coinbase.com";
    pub const GEMINI_WS_BASE: &str = "wss://api.gemini.com/v1/marketdata";
    pub const BYBIT_PERP_WS_URL: &str = "wss://stream.bybit.com/v5/public/linear";
    pub const OKX_US_WS_URL: &str = "wss://wsus.okx.com/ws/v5/public";
    pub const BINANCE_FAPI_WS_BASE: &str = "wss://fstream.binance.com/ws";
    pub const BINANCE_DAPI_WS_BASE: &str = "wss://dstream.binance.com/ws";
    pub const GATE_PERP_WS_URL: &str = "wss://fx-ws.gateio.ws/v4/ws/usdt";
    pub const PMUS_WS_URL: &str = "wss://api.polymarket.us/v1/ws/markets";
    pub const DEFAULT_MARKET_SIGNER_SOCK: &str = "/run/pmus-riskd-market-signer/markets.sock";

    pub fn binance_symbol_for_product(product_id: &str) -> Option<&'static str> {
        match product_id {
            "BTC-USD" => Some("btcusdt"),
            "ETH-USD" => Some("ethusdt"),
            "SOL-USD" => Some("solusdt"),
            "XRP-USD" => Some("xrpusdt"),
            _ => None,
        }
    }

    pub fn binance_dapi_symbol_for_product(product_id: &str) -> Option<&'static str> {
        match product_id {
            "BTC-USD" => Some("btcusd_perp"),
            "ETH-USD" => Some("ethusd_perp"),
            "SOL-USD" => Some("solusd_perp"),
            "XRP-USD" => Some("xrpusd_perp"),
            _ => None,
        }
    }

    pub fn gate_perp_symbol_for_product(product_id: &str) -> Option<&'static str> {
        match product_id {
            "BTC-USD" => Some("BTC_USDT"),
            "ETH-USD" => Some("ETH_USDT"),
            "SOL-USD" => Some("SOL_USDT"),
            "XRP-USD" => Some("XRP_USDT"),
            _ => None,
        }
    }

    pub fn gemini_symbol_for_product(product_id: &str) -> Option<&'static str> {
        match product_id {
            "BTC-USD" => Some("BTCUSD"),
            "ETH-USD" => Some("ETHUSD"),
            "SOL-USD" => Some("SOLUSD"),
            "XRP-USD" => Some("XRPUSD"),
            _ => None,
        }
    }

    pub fn bybit_symbol_for_product(product_id: &str) -> Option<&'static str> {
        match product_id {
            "BTC-USD" => Some("BTCUSDT"),
            "ETH-USD" => Some("ETHUSDT"),
            "SOL-USD" => Some("SOLUSDT"),
            "XRP-USD" => Some("XRPUSDT"),
            _ => None,
        }
    }

    pub fn okx_swap_for_product(product_id: &str) -> Option<&'static str> {
        match product_id {
            "BTC-USD" => Some("BTC-USDT-SWAP"),
            "ETH-USD" => Some("ETH-USDT-SWAP"),
            "SOL-USD" => Some("SOL-USDT-SWAP"),
            "XRP-USD" => Some("XRP-USDT-SWAP"),
            _ => None,
        }
    }

    pub fn cf_rti_id_for_product(product_id: &str) -> &'static str {
        match product_id {
            "BTC-USD" => "BRTI",
            "ETH-USD" => "ETHUSD_RTI",
            "SOL-USD" => "SOLUSD_RTI",
            "XRP-USD" => "XRPUSD_RTI",
            _ => "BRTI",
        }
    }

    pub const KALSHI_WS_URL: &str = "wss://api.elections.kalshi.com/trade-api/ws/v2";
    pub const KALSHI_CF_BENCHMARKS_BASE: &str = "https://api.elections.kalshi.com/trade-api/v2/cfbenchmarks/values";
    pub const KALSHI_BRTI_URL: &str = "https://api.elections.kalshi.com/trade-api/v2/cfbenchmarks/values?id=BRTI";

    #[derive(Clone, Debug)]
    pub enum KalshiAuthSource {
        SignerSock(PathBuf),
        CredFile(PathBuf),
    }

    async fn fetch_kalshi_auth_headers(auth: &KalshiAuthSource, method: &str, path: &str) -> Result<Vec<(String, String)>, String> {
        match auth {
            KalshiAuthSource::SignerSock(sock) => {
                crate::auth_feeds::signing::fetch_kalshi_rest_headers(sock, method, path, Duration::from_secs(2)).await
            }
            KalshiAuthSource::CredFile(path_buf) => {
                let cred = crate::auth_feeds::signing::load_kalshi_credential_file(path_buf)?;
                Ok(crate::auth_feeds::signing::sign_kalshi_http_headers(&cred, method, path, wall_ns() / 1_000_000))
            }
        }
    }

    pub enum RawSpotTick {
        Coinbase { ts_ns: i64, px_usd: f64 },
        LeadBbo { venue: LeadVenue, ts_ns: i64, bid: f64, ask: f64 },
        OfficialBrti { sec_s: i64, px_usd: f64 },
        OfficialBrti5Hz { ts_ns: i64, px_usd: f64 },
        OfficialAvg60s { ts_ns: i64, window_size: usize, avg_usd: f64 },
        SyntheticL2Brti { ts_ns: i64, px_usd: f64 },
    }

    #[derive(Clone, Debug, PartialEq)]
    pub enum KalshiCfWsUpdate {
        Tick5Hz { ts_ns: i64, px_usd: f64 },
        Tick1Hz { sec_s: i64, px_usd: f64, avg_15m: Option<(usize, f64)> },
    }

    /// Parses live Kalshi authenticated WS `cfbenchmarks_value_5hz` (`200ms`) and `cfbenchmarks_value` (`1Hz`)
    /// frames, extracting both exact `1s` ticks and Kalshi's authoritative `last_60s_windowed_average_15min`.
    pub fn parse_kalshi_cfbenchmarks_ws_frame(txt: &str, target_id: &str, now_ns: i64) -> Option<KalshiCfWsUpdate> {
        let doc: Value = serde_json::from_str(txt).ok()?;
        let typ = doc.get("type").and_then(|v| v.as_str())?;
        let msg = doc.get("msg")?;
        if msg.get("index_id").and_then(|v| v.as_str()) != Some(target_id) {
            return None;
        }
        if typ == "cfbenchmarks_value_5hz" {
            let px_usd = json_f64(msg.get("value_usd"))?;
            if px_usd <= 0.0 {
                return None;
            }
            let ts_ns = json_i64(msg.get("source_ts_ms")).map(|ms| ms.saturating_mul(1_000_000)).unwrap_or(now_ns);
            return Some(KalshiCfWsUpdate::Tick5Hz { ts_ns, px_usd });
        }
        if typ == "cfbenchmarks_value" {
            let mut sec_s = now_ns.div_euclid(NS);
            let mut px_usd = json_f64(msg.get("value_usd")).unwrap_or(0.0);
            if let Some(data_str) = msg.get("data").and_then(|v| v.as_str()) {
                if let Ok(inner) = serde_json::from_str::<Value>(data_str) {
                    if let Some(t_ms) = json_i64(inner.get("time")) {
                        sec_s = t_ms.div_euclid(1000);
                    }
                    if let Some(v) = json_f64(inner.get("value")) {
                        px_usd = v;
                    }
                }
            }
            if px_usd <= 0.0 {
                return None;
            }
            let avg_15m = msg.get("last_60s_windowed_average_15min").and_then(|a| {
                let w = json_i64(a.get("window_size")).and_then(|x| usize::try_from(x).ok())?;
                let val = json_f64(a.get("value"))?;
                if (1..=60).contains(&w) && val > 0.0 {
                    Some((w, val))
                } else {
                    None
                }
            });
            return Some(KalshiCfWsUpdate::Tick1Hz { sec_s, px_usd, avg_15m });
        }
        None
    }

    async fn forward_spot_event(mut ev: MarketEvent, impulse_delay_ns: i64, tx: &mpsc::Sender<MarketEvent>) -> bool {
        if impulse_delay_ns > 0 {
            if let MarketEvent::DirectedFairTick { ref mut ts_ns, ref mut spine, .. } = ev {
                tokio::time::sleep(Duration::from_nanos(impulse_delay_ns as u64)).await;
                let now = wall_ns();
                let dt_s = (now.saturating_sub(*ts_ns)) as f64 / 1_000_000_000.0;
                *ts_ns = now;
                spine.tte_s = (spine.tte_s - dt_s).max(0.0);
            }
        }
        tx.send(ev).await.is_ok()
    }

    /// Spawns a 7-venue `TCP_NODELAY` WebSocket mesh into one lock-free `SpotImpulseTracker`.
    pub fn spawn_coinbase_ws_producer(spot_cfg: SpotImpulseConfig, tx: mpsc::Sender<MarketEvent>) -> tokio::task::JoinHandle<()> {
        spawn_coinbase_ws_producer_with_brti(spot_cfg, None, tx)
    }

    /// 7-venue global perp/spot mesh plus optional authenticated Kalshi `BRTI_URL` `1s` polling
    /// when `kalshi_twap_mode` is enabled.
    pub fn spawn_coinbase_ws_producer_with_brti(
        spot_cfg: SpotImpulseConfig,
        kalshi_auth: Option<KalshiAuthSource>,
        tx: mpsc::Sender<MarketEvent>,
    ) -> tokio::task::JoinHandle<()> {
        tokio::spawn(async move {
            let (raw_tx, mut raw_rx) = mpsc::channel::<RawSpotTick>(2048);
            let mut handles = Vec::with_capacity(8);

            if spot_cfg.kalshi_twap_mode {
                if let Some(auth) = kalshi_auth {
                    let rti_id = cf_rti_id_for_product(&spot_cfg.product_id).to_string();
                    handles.push(spawn_kalshi_cf_ws_producer(auth, rti_id, raw_tx.clone()));
                }
                if spot_cfg.enable_synthetic_l2_brti && spot_cfg.product_id == "BTC-USD" {
                    handles.push(spawn_synthetic_l2_brti_producer(raw_tx.clone()));
                }
            }

            // 1. Primary Coinbase Exchange (`ticker` BBO + `matches` on one socket, zero-alloc decode)
            {
                let cb_product = spot_cfg.product_id.clone();
                let cb_tx = raw_tx.clone();
                handles.push(tokio::spawn(async move {
                    let mut backoff = Duration::from_millis(250);
                    loop {
                        match tokio_tungstenite::connect_async_with_config(COINBASE_WS_URL, None, true).await {
                            Ok((mut ws, _)) => {
                                backoff = Duration::from_millis(250);
                                let sub = json!({
                                    "type": "subscribe",
                                    "product_ids": [cb_product],
                                    "channels": ["ticker", "matches"]
                                })
                                .to_string();
                                if ws.send(Message::Text(sub.into())).await.is_err() {
                                    tokio::time::sleep(backoff).await;
                                    continue;
                                }
                                while let Some(msg) = ws.next().await {
                                    let Ok(Message::Text(txt)) = msg else { continue };
                                    if let Some(px_usd) = parse_coinbase_fast(&txt, &cb_product) {
                                        if cb_tx.send(RawSpotTick::Coinbase { ts_ns: wall_ns(), px_usd }).await.is_err() {
                                            return;
                                        }
                                    }
                                }
                            }
                            Err(e) => eprintln!("coinbase ws connect error: {e}"),
                        }
                        if cb_tx.is_closed() {
                            return;
                        }
                        tokio::time::sleep(backoff).await;
                        backoff = (backoff * 2).min(Duration::from_secs(5));
                    }
                }));
            }

            if spot_cfg.enable_binance_lead {
                // 2. Gemini NY4 `top_of_book=true` (`USD`, sub-8ms p10 NY4 BRTI constituent)
                if let Some(gem_sym) = gemini_symbol_for_product(&spot_cfg.product_id) {
                    let gem_tx = raw_tx.clone();
                    let url = format!("{GEMINI_WS_BASE}/{gem_sym}?top_of_book=true");
                    handles.push(tokio::spawn(async move {
                        let mut backoff = Duration::from_millis(250);
                        loop {
                            match tokio_tungstenite::connect_async_with_config(&url, None, true).await {
                                Ok((mut ws, _)) => {
                                    backoff = Duration::from_millis(250);
                                    let mut cur_bid = None;
                                    let mut cur_ask = None;
                                    while let Some(msg) = ws.next().await {
                                        let Ok(Message::Text(txt)) = msg else { continue };
                                        if let Some((bid, ask)) = update_gemini_tob_fast(&txt, &mut cur_bid, &mut cur_ask) {
                                            if gem_tx
                                                .send(RawSpotTick::LeadBbo { venue: LeadVenue::GeminiUsd, ts_ns: wall_ns(), bid, ask })
                                                .await
                                                .is_err()
                                            {
                                                return;
                                            }
                                        }
                                    }
                                }
                                Err(e) => eprintln!("gemini ny4 ws connect error: {e}"),
                            }
                            if gem_tx.is_closed() {
                                return;
                            }
                            tokio::time::sleep(backoff).await;
                            backoff = (backoff * 2).min(Duration::from_secs(5));
                        }
                    }));
                }

                // 3. Bybit `v5` `orderbook.1` linear perpetual (`USDT`, 79.5ms p50 / 80.7ms p90)
                if let Some(byb_sym) = bybit_symbol_for_product(&spot_cfg.product_id) {
                    let byb_tx = raw_tx.clone();
                    let topic = format!("orderbook.1.{byb_sym}");
                    handles.push(tokio::spawn(async move {
                        let mut backoff = Duration::from_millis(250);
                        loop {
                            match tokio_tungstenite::connect_async_with_config(BYBIT_PERP_WS_URL, None, true).await {
                                Ok((mut ws, _)) => {
                                    backoff = Duration::from_millis(250);
                                    let sub = json!({ "op": "subscribe", "args": [topic] }).to_string();
                                    if ws.send(Message::Text(sub.into())).await.is_err() {
                                        tokio::time::sleep(backoff).await;
                                        continue;
                                    }
                                    let mut ping_iv = tokio::time::interval(Duration::from_secs(20));
                                    ping_iv.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
                                    ping_iv.tick().await;
                                    loop {
                                        tokio::select! {
                                            _ = ping_iv.tick() => {
                                                if ws.send(Message::Text("{\"op\":\"ping\"}".into())).await.is_err() {
                                                    break;
                                                }
                                            }
                                            maybe_msg = ws.next() => {
                                                let Some(Ok(Message::Text(txt))) = maybe_msg else { break };
                                                if let Some((bid, ask)) = parse_bybit_bbo_fast(&txt) {
                                                    if byb_tx
                                                        .send(RawSpotTick::LeadBbo { venue: LeadVenue::BybitPerp, ts_ns: wall_ns(), bid, ask })
                                                        .await
                                                        .is_err()
                                                    {
                                                        return;
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                                Err(e) => eprintln!("bybit perp ws connect error: {e}"),
                            }
                            if byb_tx.is_closed() {
                                return;
                            }
                            tokio::time::sleep(backoff).await;
                            backoff = (backoff * 2).min(Duration::from_secs(5));
                        }
                    }));
                }

                // 4. OKX US port-443 `bbo-tbt` (`10ms` tick-by-tick swap BBO)
                if let Some(okx_inst) = okx_swap_for_product(&spot_cfg.product_id) {
                    let okx_tx = raw_tx.clone();
                    handles.push(tokio::spawn(async move {
                        let mut backoff = Duration::from_millis(250);
                        loop {
                            match tokio_tungstenite::connect_async_with_config(OKX_US_WS_URL, None, true).await {
                                Ok((mut ws, _)) => {
                                    backoff = Duration::from_millis(250);
                                    let sub = json!({
                                        "op": "subscribe",
                                        "args": [{ "channel": "bbo-tbt", "instId": okx_inst }]
                                    })
                                    .to_string();
                                    if ws.send(Message::Text(sub.into())).await.is_err() {
                                        tokio::time::sleep(backoff).await;
                                        continue;
                                    }
                                    let mut ping_iv = tokio::time::interval(Duration::from_secs(20));
                                    ping_iv.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
                                    ping_iv.tick().await;
                                    loop {
                                        tokio::select! {
                                            _ = ping_iv.tick() => {
                                                if ws.send(Message::Text("ping".into())).await.is_err() {
                                                    break;
                                                }
                                            }
                                            maybe_msg = ws.next() => {
                                                let Some(Ok(Message::Text(txt))) = maybe_msg else { break };
                                                if let Some((bid, ask)) = parse_okx_bbo_fast(&txt) {
                                                    if okx_tx
                                                        .send(RawSpotTick::LeadBbo { venue: LeadVenue::OkxSwap, ts_ns: wall_ns(), bid, ask })
                                                        .await
                                                        .is_err()
                                                    {
                                                        return;
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                                Err(e) => eprintln!("okx us ws connect error: {e}"),
                            }
                            if okx_tx.is_closed() {
                                return;
                            }
                            tokio::time::sleep(backoff).await;
                            backoff = (backoff * 2).min(Duration::from_secs(5));
                        }
                    }));
                }

                // 5. Binance USD-M Futures `fstream.binance.com` `@bookTicker` (`629/s`, `-40ms` vs Coinbase)
                if let Some(bn_sym) = binance_symbol_for_product(&spot_cfg.product_id) {
                    let bn_tx = raw_tx.clone();
                    let url = format!("{BINANCE_FAPI_WS_BASE}/{bn_sym}@bookTicker");
                    handles.push(tokio::spawn(async move {
                        let mut backoff = Duration::from_millis(250);
                        loop {
                            match tokio_tungstenite::connect_async_with_config(&url, None, true).await {
                                Ok((mut ws, _)) => {
                                    backoff = Duration::from_millis(250);
                                    while let Some(msg) = ws.next().await {
                                        let Ok(Message::Text(txt)) = msg else { continue };
                                        if let Some((bid, ask)) = parse_binance_bbo_fast(&txt) {
                                            if bn_tx
                                                .send(RawSpotTick::LeadBbo { venue: LeadVenue::BinanceFapi, ts_ns: wall_ns(), bid, ask })
                                                .await
                                                .is_err()
                                            {
                                                return;
                                            }
                                        }
                                    }
                                }
                                Err(e) => eprintln!("binance fapi ws connect error: {e}"),
                            }
                            if bn_tx.is_closed() {
                                return;
                            }
                            tokio::time::sleep(backoff).await;
                            backoff = (backoff * 2).min(Duration::from_secs(5));
                        }
                    }));
                }

                // 6. Binance Coin-M Futures `dstream.binance.com` `@bookTicker` (`82.6ms` p10, `-67.8ms` vs Coinbase)
                if let Some(dapi_sym) = binance_dapi_symbol_for_product(&spot_cfg.product_id) {
                    let dapi_tx = raw_tx.clone();
                    let url = format!("{BINANCE_DAPI_WS_BASE}/{dapi_sym}@bookTicker");
                    handles.push(tokio::spawn(async move {
                        let mut backoff = Duration::from_millis(250);
                        loop {
                            match tokio_tungstenite::connect_async_with_config(&url, None, true).await {
                                Ok((mut ws, _)) => {
                                    backoff = Duration::from_millis(250);
                                    while let Some(msg) = ws.next().await {
                                        let Ok(Message::Text(txt)) = msg else { continue };
                                        if let Some((bid, ask)) = parse_binance_bbo_fast(&txt) {
                                            if dapi_tx
                                                .send(RawSpotTick::LeadBbo { venue: LeadVenue::BinanceDapi, ts_ns: wall_ns(), bid, ask })
                                                .await
                                                .is_err()
                                            {
                                                return;
                                            }
                                        }
                                    }
                                }
                                Err(e) => eprintln!("binance dapi ws connect error: {e}"),
                            }
                            if dapi_tx.is_closed() {
                                return;
                            }
                            tokio::time::sleep(backoff).await;
                            backoff = (backoff * 2).min(Duration::from_secs(5));
                        }
                    }));
                }

                // 7. Gate.io USDT Perpetual `fx-ws.gateio.ws` `futures.book_ticker` (`85.6ms` p10, `+60ms` XCorr lead)
                if let Some(gate_sym) = gate_perp_symbol_for_product(&spot_cfg.product_id) {
                    let gate_tx = raw_tx.clone();
                    handles.push(tokio::spawn(async move {
                        let mut backoff = Duration::from_millis(250);
                        loop {
                            match tokio_tungstenite::connect_async_with_config(GATE_PERP_WS_URL, None, true).await {
                                Ok((mut ws, _)) => {
                                    backoff = Duration::from_millis(250);
                                    let now_s = wall_ns() / NS;
                                    let sub = json!({
                                        "time": now_s,
                                        "channel": "futures.book_ticker",
                                        "event": "subscribe",
                                        "payload": [gate_sym]
                                    })
                                    .to_string();
                                    if ws.send(Message::Text(sub.into())).await.is_err() {
                                        tokio::time::sleep(backoff).await;
                                        continue;
                                    }
                                    let mut ping_iv = tokio::time::interval(Duration::from_secs(20));
                                    ping_iv.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
                                    ping_iv.tick().await;
                                    loop {
                                        tokio::select! {
                                            _ = ping_iv.tick() => {
                                                let p = format!("{{\"time\":{},\"channel\":\"futures.ping\"}}", wall_ns() / NS);
                                                if ws.send(Message::Text(p.into())).await.is_err() {
                                                    break;
                                                }
                                            }
                                            maybe_msg = ws.next() => {
                                                let Some(Ok(Message::Text(txt))) = maybe_msg else { break };
                                                if let Some((bid, ask)) = parse_gate_bbo_fast(&txt) {
                                                    if gate_tx
                                                        .send(RawSpotTick::LeadBbo { venue: LeadVenue::GatePerp, ts_ns: wall_ns(), bid, ask })
                                                        .await
                                                        .is_err()
                                                    {
                                                        return;
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                                Err(e) => eprintln!("gate perp ws connect error: {e}"),
                            }
                            if gate_tx.is_closed() {
                                return;
                            }
                            tokio::time::sleep(backoff).await;
                            backoff = (backoff * 2).min(Duration::from_secs(5));
                        }
                    }));
                }
            }
            drop(raw_tx);

            let delay_ns = spot_cfg.impulse_delay_ns;
            let mut tracker = SpotImpulseTracker::new(spot_cfg);
            while let Some(tick) = raw_rx.recv().await {
                let maybe_ev = match tick {
                    RawSpotTick::Coinbase { ts_ns, px_usd } => tracker.on_spot_match(ts_ns, px_usd),
                    RawSpotTick::LeadBbo { venue, ts_ns, bid, ask } => tracker.on_lead_venue_bbo(venue, ts_ns, bid, ask),
                    RawSpotTick::OfficialBrti { sec_s, px_usd } => {
                        tracker.on_official_brti(sec_s, px_usd);
                        None
                    }
                    RawSpotTick::OfficialBrti5Hz { ts_ns, px_usd } => tracker.on_official_brti_5hz(ts_ns, px_usd),
                    RawSpotTick::OfficialAvg60s { ts_ns, window_size, avg_usd } => {
                        tracker.on_official_avg_60s(ts_ns, window_size, avg_usd);
                        None
                    }
                    RawSpotTick::SyntheticL2Brti { ts_ns, px_usd } => tracker.on_synthetic_l2_brti(ts_ns, px_usd),
                };
                if let Some(ev) = maybe_ev {
                    if !forward_spot_event(ev, delay_ns, &tx).await {
                        break;
                    }
                }
            }
            for h in handles {
                h.abort();
            }
        })
    }

    /// Connects directly to PM US Markets WS using the host market-data signer socket, emitting
    /// `PmusFeedReset` on every (re)connect and zero-allocation `PmusBook` on every `marketData` frame.
    pub fn spawn_pmus_ws_producer(slug: String, market_signer_sock: String, tx: mpsc::Sender<MarketEvent>) -> tokio::task::JoinHandle<()> {
        tokio::spawn(async move {
            let mut backoff = Duration::from_millis(250);
            loop {
                let headers = match doppel_tape::pmus::fetch_signed_headers(&market_signer_sock, Duration::from_secs(2)).await {
                    Ok(h) => h,
                    Err(e) => {
                        eprintln!("pmus market signer error: {e}");
                        tokio::time::sleep(backoff).await;
                        backoff = (backoff * 2).min(Duration::from_secs(5));
                        continue;
                    }
                };
                let Ok(mut req) = PMUS_WS_URL.into_client_request() else {
                    return;
                };
                for (k, v) in headers {
                    if let (Ok(hn), Ok(hv)) = (HeaderName::from_bytes(k.as_bytes()), HeaderValue::from_str(&v)) {
                        req.headers_mut().insert(hn, hv);
                    }
                }
                match tokio_tungstenite::connect_async_with_config(req, None, true).await {
                    Ok((mut ws, _)) => {
                        backoff = Duration::from_millis(250);
                        let mut seq = 0u64;
                        if tx.send(MarketEvent::PmusFeedReset { ts_ns: wall_ns() }).await.is_err() {
                            return;
                        }
                        let sub = json!({
                            "subscribe": {
                                "requestId": format!("core-md-{slug}"),
                                "subscriptionType": "SUBSCRIPTION_TYPE_MARKET_DATA",
                                "marketSlugs": [slug]
                            }
                        })
                        .to_string();
                        if ws.send(Message::Text(sub.into())).await.is_err() {
                            tokio::time::sleep(backoff).await;
                            continue;
                        }
                        while let Some(msg) = ws.next().await {
                            let Ok(Message::Text(txt)) = msg else { continue };
                            let next_seq = seq.saturating_add(1);
                            if let Some(ev) = decode_pmus_book_str(wall_ns(), next_seq, &slug, &txt) {
                                seq = next_seq;
                                if tx.send(ev).await.is_err() {
                                    return;
                                }
                            }
                        }
                    }
                    Err(e) => {
                        eprintln!("pmus ws connect error: {e}");
                    }
                }
                if tx.is_closed() {
                    return;
                }
                tokio::time::sleep(backoff).await;
                backoff = (backoff * 2).min(Duration::from_secs(5));
            }
        })
    }

    /// Streams Kalshi's official CF Benchmarks BRTI via authenticated WS (`5Hz` + `1Hz`).
    pub fn spawn_kalshi_brti_poller(auth: KalshiAuthSource, raw_tx: mpsc::Sender<RawSpotTick>) -> tokio::task::JoinHandle<()> {
        spawn_kalshi_cf_ws_producer(auth, "BRTI".to_string(), raw_tx)
    }

    async fn backfill_kalshi_cf_rest_once(
        client: &reqwest::Client,
        auth: &KalshiAuthSource,
        rti_id: &str,
        raw_tx: &mpsc::Sender<RawSpotTick>,
    ) {
        let Ok(hdrs) = fetch_kalshi_auth_headers(auth, "GET", "/trade-api/v2/cfbenchmarks/values").await else {
            return;
        };
        let url = format!("{KALSHI_CF_BENCHMARKS_BASE}?id={rti_id}");
        let mut req = client.get(&url);
        for (k, v) in hdrs {
            req = req.header(k, v);
        }
        let Ok(resp) = req.send().await else { return };
        if resp.status().as_u16() != 200 {
            return;
        }
        let Ok(text) = resp.text().await else { return };
        let Ok(doc) = serde_json::from_str::<Value>(&text) else { return };
        let Some(arr) = doc.get("data").and_then(|d| d.get("payload")).or_else(|| doc.get("payload")).and_then(|p| p.as_array()) else {
            return;
        };
        for item in arr {
            let Some(t_ms) = json_i64(item.get("time")) else { continue };
            let Some(px_usd) = json_f64(item.get("value")) else { continue };
            if px_usd > 0.0 && raw_tx.send(RawSpotTick::OfficialBrti { sec_s: t_ms.div_euclid(1000), px_usd }).await.is_err() {
                return;
            }
        }
    }

    /// Layer 3 Settlement Truth: streams Kalshi's authenticated WS `cfbenchmarks_value_5hz` (`200ms`)
    /// and `cfbenchmarks_value` (`1Hz` + authoritative `last_60s_windowed_average_15min`) with a single
    /// one-shot REST backfill on connect/reconnect (zero continuous REST polling, zero `429` risk).
    pub fn spawn_kalshi_cf_ws_producer(
        auth: KalshiAuthSource,
        rti_id: String,
        raw_tx: mpsc::Sender<RawSpotTick>,
    ) -> tokio::task::JoinHandle<()> {
        tokio::spawn(async move {
            let rest_client = reqwest::Client::builder()
                .timeout(Duration::from_secs(4))
                .tcp_nodelay(true)
                .user_agent("doppel-core-exec/0.4")
                .build()
                .ok();
            let mut backoff = Duration::from_millis(250);
            loop {
                if raw_tx.is_closed() {
                    return;
                }
                if let Some(ref c) = rest_client {
                    backfill_kalshi_cf_rest_once(c, &auth, &rti_id, &raw_tx).await;
                }
                let headers = match fetch_kalshi_auth_headers(&auth, "GET", "/trade-api/ws/v2").await {
                    Ok(h) => h,
                    Err(e) => {
                        eprintln!("kalshi cf_ws auth error ({rti_id}): {e}");
                        tokio::time::sleep(backoff).await;
                        backoff = (backoff * 2).min(Duration::from_secs(5));
                        continue;
                    }
                };
                let Ok(mut req) = KALSHI_WS_URL.into_client_request() else {
                    return;
                };
                for (k, v) in headers {
                    if let (Ok(hn), Ok(hv)) = (HeaderName::from_bytes(k.as_bytes()), HeaderValue::from_str(&v)) {
                        req.headers_mut().insert(hn, hv);
                    }
                }
                match tokio_tungstenite::connect_async_with_config(req, None, true).await {
                    Ok((mut ws, _)) => {
                        backoff = Duration::from_millis(250);
                        let sub = json!({
                            "id": 1,
                            "cmd": "subscribe",
                            "params": {
                                "channels": ["cfbenchmarks_value_5hz", "cfbenchmarks_value"],
                                "index_ids": [rti_id]
                            }
                        })
                        .to_string();
                        if ws.send(Message::Text(sub.into())).await.is_err() {
                            tokio::time::sleep(backoff).await;
                            continue;
                        }
                        eprintln!("kalshi_cf_ws subscribed id={rti_id} channels=5hz+1hz");
                        while let Some(msg) = ws.next().await {
                            let Ok(Message::Text(txt)) = msg else { continue };
                            let now_ns = wall_ns();
                            match parse_kalshi_cfbenchmarks_ws_frame(&txt, &rti_id, now_ns) {
                                Some(KalshiCfWsUpdate::Tick5Hz { ts_ns, px_usd }) => {
                                    if raw_tx.send(RawSpotTick::OfficialBrti5Hz { ts_ns, px_usd }).await.is_err() {
                                        return;
                                    }
                                }
                                Some(KalshiCfWsUpdate::Tick1Hz { sec_s, px_usd, avg_15m }) => {
                                    if raw_tx.send(RawSpotTick::OfficialBrti { sec_s, px_usd }).await.is_err() {
                                        return;
                                    }
                                    if let Some((window_size, avg_usd)) = avg_15m {
                                        if raw_tx.send(RawSpotTick::OfficialAvg60s { ts_ns: now_ns, window_size, avg_usd }).await.is_err() {
                                            return;
                                        }
                                    }
                                }
                                None => {}
                            }
                        }
                    }
                    Err(e) => eprintln!("kalshi cf_ws connect error ({rti_id}): {e}"),
                }
                if raw_tx.is_closed() {
                    return;
                }
                tokio::time::sleep(backoff).await;
                backoff = (backoff * 2).min(Duration::from_secs(5));
            }
        })
    }

    /// Layer 2 Pre-Index Shadow: computes deterministic CF Benchmarks BRTI v17 (`doppel-fair::brti::Replica`)
    /// at up to `40 Hz` (`25ms` cadence) from live constituent BTC-USD L2 WebSocket orderbooks
    /// (Coinbase Advanced Trade, Kraken v2, Bitstamp, Bullish) for `100–800ms` pre-publication BRTI visibility.
    pub fn spawn_synthetic_l2_brti_producer(raw_tx: mpsc::Sender<RawSpotTick>) -> tokio::task::JoinHandle<()> {
        use doppel_fair::brti::Replica;
        use doppel_fair::venue::{Venue as FairVenue, VenueBook};

        tokio::spawn(async move {
            let (l2_tx, mut l2_rx) = mpsc::channel::<(FairVenue, String, i64)>(512);
            let mut l2_handles = Vec::with_capacity(4);

            let feeds: [(FairVenue, &'static str, Vec<String>); 4] = [
                (
                    FairVenue::Coinbase,
                    "wss://advanced-trade-ws.coinbase.com",
                    vec![
                        json!({"type": "subscribe", "product_ids": ["BTC-USD"], "channel": "level2"}).to_string(),
                        json!({"type": "subscribe", "product_ids": ["BTC-USD"], "channel": "heartbeats"}).to_string(),
                    ],
                ),
                (
                    FairVenue::Kraken,
                    "wss://ws.kraken.com/v2",
                    vec![json!({"method": "subscribe", "params": {"channel": "book", "symbol": ["BTC/USD"], "depth": 1000}}).to_string()],
                ),
                (
                    FairVenue::Bitstamp,
                    "wss://ws.bitstamp.net",
                    vec![json!({"event": "bts:subscribe", "data": {"channel": "order_book_btcusd"}}).to_string()],
                ),
                (
                    FairVenue::Bullish,
                    "wss://api.exchange.bullish.com/trading-api/v1/market-data/orderbook",
                    vec![json!({"jsonrpc": "2.0", "type": "command", "method": "subscribe", "params": {"topic": "l2Orderbook", "symbol": "BTCUSD"}, "id": "1"}).to_string()],
                ),
            ];

            for (venue, url, subs) in feeds {
                let tx_v = l2_tx.clone();
                l2_handles.push(tokio::spawn(async move {
                    let mut backoff = Duration::from_millis(500);
                    loop {
                        if tx_v.is_closed() {
                            return;
                        }
                        if let Ok((mut ws, _)) = tokio_tungstenite::connect_async_with_config(url, None, true).await {
                            backoff = Duration::from_millis(500);
                            let mut sub_ok = true;
                            for s in &subs {
                                if ws.send(Message::Text(s.clone().into())).await.is_err() {
                                    sub_ok = false;
                                    break;
                                }
                            }
                            if !sub_ok {
                                tokio::time::sleep(backoff).await;
                                continue;
                            }
                            while let Some(msg) = ws.next().await {
                                let Ok(Message::Text(txt)) = msg else { continue };
                                // Non-blocking try_send prevents slow L2 bursts from piling latency.
                                let _ = tx_v.try_send((venue, txt.to_string(), wall_ns()));
                            }
                        }
                        if tx_v.is_closed() {
                            return;
                        }
                        tokio::time::sleep(backoff).await;
                        backoff = (backoff * 2).min(Duration::from_secs(8));
                    }
                }));
            }
            drop(l2_tx);

            let mut books = [
                VenueBook::new(FairVenue::Coinbase),
                VenueBook::new(FairVenue::Kraken),
                VenueBook::new(FairVenue::Bitstamp),
                VenueBook::new(FairVenue::Bullish),
            ];
            let mut replica = Replica::default();
            let mut last_calc_ns = 0i64;
            let mut logged_live = false;

            while let Some((venue, raw, ts_ns)) = l2_rx.recv().await {
                let slot = match venue {
                    FairVenue::Coinbase => 0,
                    FairVenue::Kraken => 1,
                    FairVenue::Bitstamp => 2,
                    FairVenue::Bullish => 3,
                    _ => continue,
                };
                if books[slot].apply(&raw, ts_ns).is_err() {
                    books[slot].reset();
                    continue;
                }
                if !books[slot].book.valid || ts_ns.saturating_sub(last_calc_ns) < 25_000_000 {
                    continue;
                }
                let valid_count = books.iter().filter(|b| b.book.valid && ts_ns.saturating_sub(b.book.last_update_ns) <= 8 * NS).count();
                if valid_count < 2 {
                    continue;
                }
                last_calc_ns = ts_ns;
                let snap = books[slot].book.snapshot_depth(250);
                if let Ok(out) = replica.apply(venue.name(), &snap, ts_ns) {
                    if out.value.is_finite() && out.value > 0.0 {
                        if !logged_live {
                            logged_live = true;
                            eprintln!("synthetic_l2_brti live venues={:?} value={:.2}", out.venues, out.value);
                        }
                        if raw_tx.send(RawSpotTick::SyntheticL2Brti { ts_ns, px_usd: out.value }).await.is_err() {
                            break;
                        }
                    }
                }
            }
            for h in l2_handles {
                h.abort();
            }
        })
    }

    /// Connects directly to authenticated Kalshi Trade API WS v2 (`orderbook_delta`) with `TCP_NODELAY`,
    /// emitting `KalshiFeedReset` on connect or `seq` gap and `KalshiPrimaryBook` on every BBO update.
    pub fn spawn_kalshi_ws_producer(ticker: String, auth: KalshiAuthSource, tx: mpsc::Sender<MarketEvent>) -> tokio::task::JoinHandle<()> {
        tokio::spawn(async move {
            let mut backoff = Duration::from_millis(250);
            loop {
                let headers = match fetch_kalshi_auth_headers(&auth, "GET", "/trade-api/ws/v2").await {
                    Ok(h) => h,
                    Err(e) => {
                        eprintln!("kalshi ws auth error: {e}");
                        tokio::time::sleep(backoff).await;
                        backoff = (backoff * 2).min(Duration::from_secs(5));
                        continue;
                    }
                };
                let Ok(mut req) = KALSHI_WS_URL.into_client_request() else {
                    return;
                };
                for (k, v) in headers {
                    if let (Ok(hn), Ok(hv)) = (HeaderName::from_bytes(k.as_bytes()), HeaderValue::from_str(&v)) {
                        req.headers_mut().insert(hn, hv);
                    }
                }
                match tokio_tungstenite::connect_async_with_config(req, None, true).await {
                    Ok((mut ws, _)) => {
                        backoff = Duration::from_millis(250);
                        let mut book = KalshiOrderBook::default();
                        if tx.send(MarketEvent::KalshiFeedReset { ts_ns: wall_ns() }).await.is_err() {
                            return;
                        }
                        let sub = json!({
                            "id": 1,
                            "cmd": "subscribe",
                            "params": {
                                "channels": ["orderbook_delta"],
                                "market_tickers": [ticker]
                            }
                        })
                        .to_string();
                        if ws.send(Message::Text(sub.into())).await.is_err() {
                            tokio::time::sleep(backoff).await;
                            continue;
                        }
                        while let Some(msg) = ws.next().await {
                            match msg {
                                Ok(Message::Text(txt)) => {
                                    let Ok(v) = serde_json::from_str::<Value>(&txt) else { continue };
                                    let typ = v.get("type").and_then(|t| t.as_str()).unwrap_or("");
                                    match typ {
                                        "subscribed" => eprintln!("kalshi_ws subscribed ticker={ticker}"),
                                        "error" => eprintln!(
                                            "kalshi_ws server_error ticker={ticker} raw={}",
                                            txt.chars().take(240).collect::<String>()
                                        ),
                                        "orderbook_snapshot" | "orderbook_delta" => match book.apply_frame(&ticker, wall_ns(), &v) {
                                            KalshiBookUpdate::Book(ev) => {
                                                if tx.send(ev).await.is_err() {
                                                    return;
                                                }
                                            }
                                            KalshiBookUpdate::GapReset => {
                                                eprintln!("kalshi_ws seq_gap ticker={ticker}, reconnecting");
                                                let _ = tx.send(MarketEvent::KalshiFeedReset { ts_ns: wall_ns() }).await;
                                                break;
                                            }
                                            KalshiBookUpdate::Ignored => {}
                                        },
                                        _ => {}
                                    }
                                }
                                Ok(Message::Ping(payload)) => {
                                    let _ = ws.send(Message::Pong(payload)).await;
                                }
                                Ok(Message::Close(_)) | Err(_) => break,
                                _ => {}
                            }
                        }
                    }
                    Err(e) => {
                        eprintln!("kalshi ws connect error: {e}");
                    }
                }
                if tx.is_closed() {
                    return;
                }
                tokio::time::sleep(backoff).await;
                backoff = (backoff * 2).min(Duration::from_secs(5));
            }
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decodes_pmus_book_fair_tick_and_filters_other_slugs() {
        let slug = "cpc-btc-updown-5m-2026-11-30-0100z";
        let mut seq = 0;

        let wrong_slug = r#"{"marketSlug":"other-slug","marketData":{"bids":[{"px":{"value":"0.48"},"qty":"10"}],"offers":[{"px":{"value":"0.52"},"qty":"10"}]}}"#;
        assert!(decode_feed_line(wrong_slug, slug, &mut seq).is_none());
        assert_eq!(seq, 0);

        let book_line = r#"{"ts_ns":1000,"marketSlug":"cpc-btc-updown-5m-2026-11-30-0100z","marketData":{"bids":[{"px":{"value":"0.48"},"qty":"50"}],"offers":[{"px":{"value":"0.52"},"qty":"60"}]}}"#;
        match decode_feed_line(book_line, slug, &mut seq).expect("book decoded") {
            MarketEvent::PmusBook { seq: s, book, .. } => {
                assert_eq!(s, 1);
                assert!((book.best_bid_c - 48.0).abs() < 1e-9);
                assert!((book.best_ask_c - 52.0).abs() < 1e-9);
            }
            other => panic!("unexpected {other:?}"),
        }

        let fair_line = r#"{"ts_ns":2000,"kind":"fair_tick","brti_fair_up":0.55,"tte_s":140.0}"#;
        match decode_feed_line(fair_line, slug, &mut seq).expect("fair decoded") {
            MarketEvent::FairTick { spine, .. } => {
                assert!((spine.brti_fair_up - 0.55).abs() < 1e-9);
                assert!((spine.tte_s - 140.0).abs() < 1e-9);
            }
            other => panic!("unexpected {other:?}"),
        }

        let reset_line = r#"{"ts_ns":3000,"kind":"feed_reset"}"#;
        assert!(matches!(decode_feed_line(reset_line, slug, &mut seq), Some(MarketEvent::PmusFeedReset { ts_ns: 3000 })));
        assert_eq!(seq, 0);
    }

    #[test]
    fn spot_impulse_tracker_triggers_instant_fair_tick_and_respects_cooldown() {
        let slug = "cpc-btc-updown-5m-test";
        let end_s = 1_796_000_300i64;
        let t0 = (end_s - 150) * NS; // tte = 150s
        let mut tracker = SpotImpulseTracker::new(SpotImpulseConfig {
            product_id: "BTC-USD".into(),
            lookback_ns: 500_000_000,
            thresh_usd: 25.0,
            cooldown_ns: 15 * NS,
            window_open_usd: 90_000.0,
            window_end_s: end_s,
            sigma_per_sqrt_s: 0.00025,
            max_tte_s: 290.0,
            ..SpotImpulseConfig::default()
        });
        let mut seq = 0;

        let l1 = format!(r#"{{"ts_ns":{t0},"type":"match","product_id":"BTC-USD","price":"90000.00"}}"#);
        assert!(decode_feed_line_with_spot(&l1, slug, &mut seq, Some(&mut tracker)).is_none());

        // Small +$10 move inside 500ms -> no trigger.
        let l2 = format!(r#"{{"ts_ns":{},"type":"match","product_id":"BTC-USD","price":"90010.00"}}"#, t0 + 100_000_000);
        assert!(decode_feed_line_with_spot(&l2, slug, &mut seq, Some(&mut tracker)).is_none());

        // Breakout +$35 inside 500ms -> emits DirectedFairTick(BuyUp) with brti_fair_up > 0.5.
        let l3 = format!(r#"{{"ts_ns":{},"type":"match","product_id":"BTC-USD","price":"90035.00"}}"#, t0 + 250_000_000);
        match decode_feed_line_with_spot(&l3, slug, &mut seq, Some(&mut tracker)).expect("impulse should fire") {
            MarketEvent::DirectedFairTick { spine, allowed_side, .. } => {
                assert_eq!(allowed_side, Side::BuyUp);
                assert!(spine.brti_fair_up > 0.53 && spine.brti_fair_up < 0.70, "got {}", spine.brti_fair_up);
                assert!((spine.tte_s - 149.75).abs() < 1e-2);
            }
            other => panic!("unexpected {other:?}"),
        }

        // Immediate follow-up inside 15s cooldown -> suppressed.
        let l4 = format!(r#"{{"ts_ns":{},"type":"match","product_id":"BTC-USD","price":"90070.00"}}"#, t0 + 300_000_000);
        assert!(decode_feed_line_with_spot(&l4, slug, &mut seq, Some(&mut tracker)).is_none());
    }

    #[test]
    fn dynamic_sigma_scales_threshold_and_emits_spot_fair_updates() {
        let end_s = 1_796_000_300i64;
        let t0 = (end_s - 240) * NS;
        let mut tracker = SpotImpulseTracker::new(SpotImpulseConfig {
            product_id: "BTC-USD".into(),
            lookback_ns: 500_000_000,
            thresh_usd: 25.2, // static 2.8 bps @ $90k
            cooldown_ns: NS,
            window_open_usd: 90_000.0,
            window_end_s: end_s,
            sigma_per_sqrt_s: 0.00015, // quiet 1.5 bps/sqrt(s)
            max_tte_s: 290.0,
            min_thresh_bps: 2.4, // $21.60 floor @ $90k when 1.15 * 1.5 = 1.725 bps
            sigma_mult: 1.15,
            emit_fair_updates: true,
            require_trend_align: true,
            impulse_delay_ns: 0,
            ..SpotImpulseConfig::default()
        });

        // First tick emits passive SpotFairUpdate (~0.50).
        assert!(matches!(tracker.on_spot_match(t0, 90_000.0), Some(MarketEvent::SpotFairUpdate { .. })));
        // Tick 10ms later is throttled (< 50ms).
        assert!(tracker.on_spot_match(t0 + 10_000_000, 90_001.0).is_none());
        // +$22.50 (+2.5 bps) move inside 200ms clears dynamic 2.4 bps ($21.60) even though < static $25.20!
        match tracker.on_spot_match(t0 + 200_000_000, 90_022.5) {
            Some(MarketEvent::DirectedFairTick { allowed_side: Side::BuyUp, impulse_delta_c, .. }) => {
                assert!(impulse_delta_c > 3.0, "expected >3c impulse near open, got {impulse_delta_c}");
            }
            other => panic!("expected BuyUp DirectedFairTick, got {other:?}"),
        }

        // Verify 2.5s trend-alignment vetoes a 500ms dead-cat bounce inside a sharp 2s sell-off:
        let _ = tracker.on_spot_match(t0 + 1_300_000_000, 89_920.0); // -$80 over 1.3s
        assert!(matches!(
            tracker.on_spot_match(t0 + 1_600_000_000, 89_945.0), // +$25 bounce in 300ms, still -$55 over 1.6s!
            Some(MarketEvent::SpotFairUpdate { .. })
        ));

        // Feed 120 seconds of violent +/- 5.5 bps/s whip-saws so realized sigma climbs near the 6.0 bps cap.
        for s in 1..=125i64 {
            let px = if s % 2 == 0 { 90_000.0 * 1.00055 } else { 90_000.0 / 1.00055 };
            let _ = tracker.on_spot_match(t0 + s * NS, px);
        }
        assert!(tracker.current_sigma() > 0.00045 && tracker.current_sigma() <= 0.00060);

        // Now a +$26 (+2.9 bps) jump inside 200ms is below 1.15 * sigma (> 5.1 bps ~ $46), so it emits
        // only a passive SpotFairUpdate instead of firing a false-breakout DirectedFairTick!
        let ts_late = t0 + 130 * NS;
        let _ = tracker.on_spot_match(ts_late, 90_000.0);
        match tracker.on_spot_match(ts_late + 200_000_000, 90_026.0) {
            Some(MarketEvent::SpotFairUpdate { .. }) => {}
            other => panic!("expected passive SpotFairUpdate under high realized vol, got {other:?}"),
        }
    }

    #[test]
    fn binance_lead_fires_early_and_vetoes_single_venue_coinbase_wick() {
        let end_s = 1_796_000_300i64;
        let t0 = (end_s - 180) * NS;
        let mut tracker = SpotImpulseTracker::new(SpotImpulseConfig {
            product_id: "BTC-USD".into(),
            lookback_ns: 500_000_000,
            thresh_usd: 22.0,
            cooldown_ns: NS,
            window_open_usd: 60_000.0,
            window_end_s: end_s,
            sigma_per_sqrt_s: 0.00022,
            max_tte_s: 290.0,
            require_trend_align: true,
            enable_binance_lead: true,
            theta_max_tte_s: 65.0,
            theta_min_dist_bps: 3.0,
            ..SpotImpulseConfig::default()
        });

        // Seed Coinbase at $60,010 and Binance at 60,040 USDT (+30 USDT/USD basis).
        assert!(tracker.on_spot_match(t0, 60_010.0).is_none());
        assert!(tracker.on_binance_bbo(t0 + 10_000_000, 60_039.99, 60_040.01).is_none());

        // 1) Single-venue Coinbase air-pocket wick (+$28 on Coinbase while Binance stays flat at 60,040) -> VETOED!
        assert!(tracker.on_binance_bbo(t0 + 100_000_000, 60_039.99, 60_040.01).is_none());
        assert!(tracker.on_spot_match(t0 + 120_000_000, 60_038.0).is_none(), "Coinbase-only wick unconfirmed on Binance must be vetoed");

        // Reset calm baseline 2s later, then fire a global Binance breakout (+30 USDT -> +$30 synth USD BEFORE Coinbase prints!).
        let t1 = t0 + 2 * NS;
        let _ = tracker.on_spot_match(t1, 60_010.0);
        let _ = tracker.on_binance_bbo(t1 + 10_000_000, 60_039.99, 60_040.01);
        match tracker.on_binance_bbo(t1 + 150_000_000, 60_069.99, 60_070.01) {
            Some(MarketEvent::DirectedFairTick { allowed_side: Side::BuyUp, spine, impulse_delta_c, .. }) => {
                // synth_usd = 60,070 - 30 = 60,040 (+$40 above open 60,000, NOT +$70 unadjusted!).
                let expected = instant_fair_up(60_040.0, 60_000.0, 0.00022, 177.85);
                assert!((spine.brti_fair_up - expected).abs() < 1e-3, "got {} vs {expected}", spine.brti_fair_up);
                assert!(impulse_delta_c > 3.0);
            }
            other => panic!("expected early Binance BuyUp DirectedFairTick, got {other:?}"),
        }

        // 2) Final-minute quiet ITM Theta Leader probe (`tte = 45s`, `spot = 60,025` = +4.17 bps > 3.0 bps, no 500ms jump!).
        let t_fin = (end_s - 45) * NS;
        let _ = tracker.on_spot_match(t_fin - NS, 60_024.0);
        match tracker.on_spot_match(t_fin, 60_025.0) {
            Some(MarketEvent::ThetaLeaderTick { allowed_side: Side::BuyUp, fair_up, tte_s, .. }) => {
                assert!(fair_up > 0.60);
                assert!((tte_s - 45.0).abs() < 1e-3);
            }
            other => panic!("expected ThetaLeaderTick in final 65s, got {other:?}"),
        }
    }

    #[test]
    fn zero_alloc_scanners_parse_live_coinbase_gemini_bybit_okx_and_binance_frames() {
        let cb_tkr = r#"{"type":"ticker","sequence":140629953004,"product_id":"BTC-USD","price":"60737.53","best_bid":"60737.52","best_ask":"60737.54"}"#;
        assert!((parse_coinbase_fast(cb_tkr, "BTC-USD").unwrap() - 60_737.53).abs() < 1e-9);
        assert!(parse_coinbase_fast(cb_tkr, "ETH-USD").is_none());

        let cb_m = r#"{"type":"match","product_id":"ETH-USD","price":"1692.45"}"#;
        assert!((parse_coinbase_fast(cb_m, "ETH-USD").unwrap() - 1692.45).abs() < 1e-9);

        let byb = r#"{"topic":"orderbook.1.BTCUSDT","ts":1796150704386,"type":"snapshot","data":{"s":"BTCUSDT","b":[["60782.5","1.622"]],"a":[["60782.6","9.249"]],"u":32434465},"cts":1796150704384}"#;
        let (bb_b, bb_a) = parse_bybit_bbo_fast(byb).expect("bybit parsed");
        assert!((bb_b - 60_782.5).abs() < 1e-9 && (bb_a - 60_782.6).abs() < 1e-9);

        let okx = r#"{"arg":{"channel":"bbo-tbt","instId":"BTC-USDT-SWAP"},"data":[{"asks":[["60778.1","730.75","0","31"]],"bids":[["60778","653.3","0","38"]],"ts":"1796150704509"}]}"#;
        let (ok_b, ok_a) = parse_okx_bbo_fast(okx).expect("okx parsed");
        assert!((ok_b - 60_778.0).abs() < 1e-9 && (ok_a - 60_778.1).abs() < 1e-9);

        let bn = r#"{"e":"bookTicker","u":99,"s":"BTCUSDT","b":"60780.10","B":"3.1","a":"60780.20","A":"1.4"}"#;
        let (bn_b, bn_a) = parse_binance_bbo_fast(bn).expect("binance fapi/dapi parsed");
        assert!((bn_b - 60_780.10).abs() < 1e-9 && (bn_a - 60_780.20).abs() < 1e-9);

        let gate = r#"{"time":1796150704,"channel":"futures.book_ticker","event":"update","result":{"t":1796150704512,"u":55,"s":"BTC_USDT","b":"60781.5","B":12,"a":"60781.6","A":5}}"#;
        let (gt_b, gt_a) = parse_gate_bbo_fast(gate).expect("gate perp parsed");
        assert!((gt_b - 60_781.5).abs() < 1e-9 && (gt_a - 60_781.6).abs() < 1e-9);

        let mut g_bid = None;
        let mut g_ask = None;
        let gem0 = r#"{"eventId":1,"events":[{"delta":"0.01","price":"60747.96","reason":"initial","remaining":"0.01","side":"ask","type":"change"},{"delta":"0.02","price":"60741.32","reason":"initial","remaining":"0.02","side":"bid","type":"change"}]}"#;
        let (gb0, ga0) = update_gemini_tob_fast(gem0, &mut g_bid, &mut g_ask).expect("gemini initial");
        assert!((gb0 - 60_741.32).abs() < 1e-9 && (ga0 - 60_747.96).abs() < 1e-9);
        let gem1 = r#"{"eventId":2,"events":[{"price":"60743.50","reason":"top-of-book","remaining":"0.04","side":"bid","type":"change"}],"type":"update"}"#;
        let (gb1, ga1) = update_gemini_tob_fast(gem1, &mut g_bid, &mut g_ask).expect("gemini delta");
        assert!((gb1 - 60_743.50).abs() < 1e-9 && (ga1 - 60_747.96).abs() < 1e-9);
    }

    #[test]
    fn five_venue_median_ignores_single_venue_wick_and_fires_instant_theta_jump() {
        let end_s = 1_796_000_300i64;
        let t0 = (end_s - 40) * NS; // tte = 40s (inside final 65s theta zone)
        let mut tracker = SpotImpulseTracker::new(SpotImpulseConfig {
            product_id: "BTC-USD".into(),
            window_open_usd: 60_000.0,
            window_end_s: end_s,
            sigma_per_sqrt_s: 0.00020,
            enable_binance_lead: true,
            theta_max_tte_s: 65.0,
            theta_min_dist_bps: 3.0,
            ..SpotImpulseConfig::default()
        });

        // Seed Coinbase ($60,005), Gemini ($60,006, +$1 basis), Bybit (60,035, +$30 basis), OKX (60,033, +$28 basis).
        let _ = tracker.on_spot_match(t0, 60_005.0);
        let _ = tracker.on_lead_venue_bbo(LeadVenue::GeminiUsd, t0 + 1_000_000, 60_005.9, 60_006.1);
        let _ = tracker.on_lead_venue_bbo(LeadVenue::BybitPerp, t0 + 2_000_000, 60_034.9, 60_035.1);
        let _ = tracker.on_lead_venue_bbo(LeadVenue::OkxSwap, t0 + 3_000_000, 60_032.9, 60_033.1);

        // 1) Rogue +$35 single-venue wick on Bybit ONLY while Coinbase, Gemini, and OKX stay at $60,005 ->
        // median of [60005, 60005, 60005, 60040] = 60005 (+0.83 bps < 3.0 bps), so ThetaLeaderTick does NOT false-fire!
        assert!(tracker.on_lead_venue_bbo(LeadVenue::BybitPerp, t0 + 5_000_000, 60_069.9, 60_070.1).is_none());

        // 2) 3ms later, Gemini NY4 AND OKX confirm the +$25 move ($60,030 synth USD = +5.0 bps > 3.0 bps):
        // even inside < 25ms, the >= +0.4c fair-value jump fires ThetaLeaderTick IMMEDIATELY (0 us wait)!
        let _ = tracker.on_lead_venue_bbo(LeadVenue::GeminiUsd, t0 + 7_000_000, 60_030.9, 60_031.1);
        match tracker.on_lead_venue_bbo(LeadVenue::OkxSwap, t0 + 8_000_000, 60_057.9, 60_058.1) {
            Some(MarketEvent::ThetaLeaderTick { allowed_side: Side::BuyUp, fair_up, .. }) => {
                assert!(fair_up > 0.64 && fair_up < 0.67, "expected consensus median fair_up ~0.654, got {fair_up}");
            }
            other => panic!("expected instant consensus ThetaLeaderTick, got {other:?}"),
        }
    }

    #[test]
    fn seven_venue_global_perp_supermajority_flips_median_before_coinbase_and_gemini() {
        let end_s = 1_796_000_300i64;
        let t0 = (end_s - 40) * NS;
        let mut tracker = SpotImpulseTracker::new(SpotImpulseConfig {
            product_id: "BTC-USD".into(),
            window_open_usd: 60_000.0,
            window_end_s: end_s,
            sigma_per_sqrt_s: 0.00020,
            enable_binance_lead: true,
            theta_max_tte_s: 65.0,
            theta_min_dist_bps: 3.0,
            ..SpotImpulseConfig::default()
        });

        // Seed all 7 venues at $60,000 synth USD (zero basis for simplicity).
        let _ = tracker.on_spot_match(t0, 60_000.0);
        for v in [
            LeadVenue::GeminiUsd,
            LeadVenue::BybitPerp,
            LeadVenue::OkxSwap,
            LeadVenue::BinanceFapi,
            LeadVenue::BinanceDapi,
            LeadVenue::GatePerp,
        ] {
            let _ = tracker.on_lead_venue_bbo(v, t0 + 1_000_000, 59_999.9, 60_000.1);
        }
        assert!((tracker.composite_usd(t0 + 2_000_000).unwrap() - 60_000.0).abs() < 1e-6);

        // 4 global perps jump +$30 BEFORE Coinbase & Gemini print -> 4-of-7 median flips IMMEDIATELY!
        let _ = tracker.on_lead_venue_bbo(LeadVenue::BinanceDapi, t0 + 3_000_000, 60_029.9, 60_030.1);
        let _ = tracker.on_lead_venue_bbo(LeadVenue::BinanceFapi, t0 + 4_000_000, 60_029.9, 60_030.1);
        let _ = tracker.on_lead_venue_bbo(LeadVenue::GatePerp, t0 + 5_000_000, 60_029.9, 60_030.1);
        // After 3 perps, median of [60000, 60000, 60000, 60000, 60030, 60030, 60030] is still 60000:
        assert!((tracker.composite_usd(t0 + 5_000_000).unwrap() - 60_000.0).abs() < 1e-6);
        // On 4th global perp (BybitPerp), median flips to $60,030 BEFORE Coinbase or Gemini move!
        let ev = tracker.on_lead_venue_bbo(LeadVenue::BybitPerp, t0 + 6_000_000, 60_029.9, 60_030.1);
        assert!((tracker.composite_usd(t0 + 6_000_000).unwrap() - 60_030.0).abs() < 1e-6);
        assert!(matches!(ev, Some(MarketEvent::ThetaLeaderTick { allowed_side: Side::BuyUp, .. })));
    }

    #[test]
    fn kalshi_twap_official_brti_perp_quorum_and_dip_hunter_work() {
        let end_s = 1_796_000_900i64;
        let t_early = (end_s - 200) * NS;
        let mut tracker = SpotImpulseTracker::new(SpotImpulseConfig {
            product_id: "BTC-USD".into(),
            lookback_ns: 500_000_000,
            cooldown_ns: NS,
            window_open_usd: 60_000.0,
            window_end_s: end_s,
            sigma_per_sqrt_s: 0.00020,
            max_tte_s: 840.0,
            min_thresh_bps: 3.5,
            sigma_mult: 1.4,
            require_trend_align: true,
            enable_binance_lead: true,
            theta_max_tte_s: 52.0,
            theta_min_dist_bps: 1.5,
            theta_sigma_scale: 0.75,
            kalshi_twap_mode: true,
            dip_hunter_only: true,
            perp_only_trigger: true,
            brti_bias_bps: 0.6,
            ..SpotImpulseConfig::default()
        });

        // Seed Coinbase, Gemini, and 3 global perpetuals at $60,000.
        let _ = tracker.on_spot_match(t_early, 60_000.0);
        for v in [LeadVenue::GeminiUsd, LeadVenue::BinanceFapi, LeadVenue::GatePerp, LeadVenue::BybitPerp] {
            let _ = tracker.on_lead_venue_bbo(v, t_early + 1_000_000, 59_999.9, 60_000.1);
        }

        // 1) Coinbase-only jump MUST NOT fire when `perp_only_trigger = true`!
        assert!(tracker.on_spot_match(t_early + 100_000_000, 60_030.0).is_none());
        let _ = tracker.on_spot_match(t_early + 2_000_000_000, 60_000.0);
        for v in [LeadVenue::BinanceFapi, LeadVenue::GatePerp, LeadVenue::BybitPerp] {
            let _ = tracker.on_lead_venue_bbo(v, t_early + 2_000_000_000, 59_999.9, 60_000.1);
        }

        // 2) Single perp jump (GatePerp alone) stays suppressed until a 2nd perp confirms (`>= 2` perp quorum)!
        assert!(tracker.on_lead_venue_bbo(LeadVenue::GatePerp, t_early + 2_100_000_000, 60_029.9, 60_030.1).is_none());
        match tracker.on_lead_venue_bbo(LeadVenue::BinanceFapi, t_early + 2_110_000_000, 60_029.9, 60_030.1) {
            Some(MarketEvent::DirectedFairTick { allowed_side: Side::BuyUp, spine, impulse_delta_c, .. }) => {
                assert!(spine.brti_fair_up > 0.56);
                assert!(impulse_delta_c > 3.0);
            }
            other => panic!("expected BuyUp DirectedFairTick on 2nd perp confirmation, got {other:?}"),
        }

        // 3) Inside final 60s (`tte = 40s`): inject 20 exact official CF-BRTI seconds averaging $60,020 (+3.33 bps > 1.5 bps).
        for k in 0..20 {
            tracker.on_official_brti((end_s - 60) + k, 60_020.0);
        }
        // Spot sits ABOVE avg_done ($60,024 > $60,020) -> NOT a dip yet (`dip_hunter_only` holds fire)!
        let t_late = (end_s - 40) * NS;
        assert!(tracker.on_spot_match(t_late - NS, 60_024.0).is_none());
        assert!(tracker.on_lead_venue_bbo(LeadVenue::GatePerp, t_late - 900_000_000, 60_023.9, 60_024.1).is_none());

        // Spot pulls back briefly to $60,014 (<= avg_done $60,020, while official TWAP lock-in still > strike) -> Dip-Hunter FIRES on composite median <= avg_done!
        assert!(tracker.on_lead_venue_bbo(LeadVenue::BinanceFapi, t_late, 60_013.9, 60_014.1).is_none());
        let ev_dip = tracker.on_lead_venue_bbo(LeadVenue::BybitPerp, t_late + 1_000_000, 60_013.9, 60_014.1);
        match ev_dip {
            Some(MarketEvent::ThetaLeaderTick { allowed_side: Side::BuyUp, fair_up, tte_s, .. }) => {
                assert!(fair_up > 0.72, "locked-in official BRTI TWAP keeps fair_up high on pullback: {fair_up}");
                assert!((tte_s - 40.0).abs() < 0.05);
            }
            other => panic!("expected K1d Dip-Hunter ThetaLeaderTick, got {other:?}"),
        }
    }

    #[test]
    fn ndjson_tailer_decodes_kalshi_snapshot_and_perp_bbo() {
        let mut seq = 0;
        let mut kb = KalshiOrderBook::default();
        let snap = r#"{"type":"orderbook_snapshot","sid":1,"seq":1,"msg":{"market_ticker":"KXBTC15M-TEST","yes_dollars_fp":[["0.6100","25.00"]],"no_dollars_fp":[["0.3600","30.00"]]}}"#;
        match decode_feed_line_with_book_and_spot(snap, "KXBTC15M-TEST", &mut seq, Some(&mut kb), None).expect("kalshi snap") {
            MarketEvent::KalshiPrimaryBook { seq: s, book, .. } => {
                assert_eq!(s, 1);
                assert!((book.best_bid_c - 61.0).abs() < 1e-9);
                assert!((book.best_ask_c - 64.0).abs() < 1e-9);
            }
            other => panic!("unexpected {other:?}"),
        }
    }

    #[cfg(feature = "live")]
    #[test]
    fn maps_all_four_assets_to_official_cf_rti_ids_and_sigma_floors() {
        assert_eq!(live_ws::cf_rti_id_for_product("BTC-USD"), "BRTI");
        assert_eq!(live_ws::cf_rti_id_for_product("ETH-USD"), "ETHUSD_RTI");
        assert_eq!(live_ws::cf_rti_id_for_product("SOL-USD"), "SOLUSD_RTI");
        assert_eq!(live_ws::cf_rti_id_for_product("XRP-USD"), "XRPUSD_RTI");
        let sol = SpotImpulseTracker::new(SpotImpulseConfig {
            product_id: "SOL-USD".into(),
            sigma_per_sqrt_s: 0.00010,
            sigma_mult: 1.2,
            kalshi_twap_mode: true,
            ..SpotImpulseConfig::default()
        });
        assert!((sol.current_sigma() - 0.00035).abs() < 1e-9);
    }

    #[cfg(feature = "live")]
    #[test]
    fn parses_live_kalshi_5hz_and_1hz_avg60s_and_fuses_synthetic_l2_brti() {
        let f5 = r#"{"type":"cfbenchmarks_value_5hz","sid":1,"seq":1,"msg":{"index_id":"BRTI","value_usd":"59828.64000000","source_ts_ms":1796191468200}}"#;
        assert_eq!(
            live_ws::parse_kalshi_cfbenchmarks_ws_frame(f5, "BRTI", 1_796_191_468_220_000_000),
            Some(live_ws::KalshiCfWsUpdate::Tick5Hz { ts_ns: 1_796_191_468_200_000_000, px_usd: 59828.64 })
        );
        assert!(live_ws::parse_kalshi_cfbenchmarks_ws_frame(f5, "SOLUSD_RTI", 0).is_none());

        let f1 = r#"{"type":"cfbenchmarks_value","sid":2,"seq":5,"msg":{"index_id":"BRTI","data":"{\"type\":\"value\",\"time\":1796191502000,\"id\":\"BRTI\",\"value\":\"59822.36\"}","last_60s_windowed_average_15min":{"value":"59840.63000000","window_size":22}}}"#;
        assert_eq!(
            live_ws::parse_kalshi_cfbenchmarks_ws_frame(f1, "BRTI", 1_796_191_502_050_000_000),
            Some(live_ws::KalshiCfWsUpdate::Tick1Hz { sec_s: 1_796_191_502, px_usd: 59822.36, avg_15m: Some((22, 59840.63)) })
        );

        let end_s = 1_700_000_900i64;
        let t_late = (end_s - 35) * NS;
        let mut tracker = SpotImpulseTracker::new(SpotImpulseConfig {
            window_open_usd: 60_000.0,
            window_end_s: end_s,
            sigma_per_sqrt_s: 0.00022,
            theta_max_tte_s: 52.0,
            theta_min_dist_bps: 1.5,
            theta_sigma_scale: 0.75,
            kalshi_twap_mode: true,
            dip_hunter_only: true,
            brti_bias_bps: 0.6,
            ..SpotImpulseConfig::default()
        });
        // Feed authoritative 25s accumulator ($60,022 > strike) with ZERO local ring entries!
        tracker.on_official_avg_60s(t_late - 200_000_000, 25, 60_022.0);
        // Official 5Hz sits above avg_done ($60,026 > $60,022) -> holds fire
        assert!(tracker.on_official_brti_5hz(t_late - 100_000_000, 60_026.0).is_none());
        // Corrupt Layer 2 outlier (>0.5% away from 5Hz) is ignored and falls back to 5Hz
        let _ = tracker.on_synthetic_l2_brti(t_late - 50_000_000, 59_000.0);
        assert_eq!(tracker.preferred_brti_spot(t_late, 60_026.0), (60_026.0, true));
        // Clean Layer 2 L2-BRTI dip ($60,016 <= $60,022) fires K1d Dip-Hunter immediately!
        match tracker.on_synthetic_l2_brti(t_late, 60_016.0) {
            Some(MarketEvent::ThetaLeaderTick { allowed_side: Side::BuyUp, fair_up, .. }) => {
                assert!(fair_up > 0.78, "authoritative avg60s + Layer 2 L2 BRTI keeps fair high: {fair_up}");
            }
            other => panic!("expected K1d ThetaLeaderTick from Layer 2 synthetic L2 BRTI, got {other:?}"),
        }
    }

    #[test]
    fn kalshi_full_minute_twap_mode_emits_without_dip_pullback_gate() {
        let end_s = 1_796_200_900i64;
        let t_late = (end_s - 50) * NS;
        let mut tracker = SpotImpulseTracker::new(SpotImpulseConfig {
            window_open_usd: 60_000.0,
            window_end_s: end_s,
            sigma_per_sqrt_s: 0.00022,
            theta_max_tte_s: 58.0,
            theta_min_dist_bps: 0.0,
            theta_sigma_scale: 1.0,
            kalshi_twap_mode: true,
            dip_hunter_only: false,
            brti_bias_bps: 0.0,
            ..SpotImpulseConfig::default()
        });
        tracker.on_official_avg_60s(t_late - 200_000_000, 10, 60_030.0);
        // Official 5Hz sits ABOVE avg_done ($60,035 > $60,030) -> full-minute TWAP mode still emits immediately!
        match tracker.on_official_brti_5hz(t_late, 60_035.0) {
            Some(MarketEvent::ThetaLeaderTick { allowed_side: Side::BuyUp, fair_up, .. }) => {
                assert!(fair_up > 0.70 && fair_up < 0.85, "expected locked TWAP fair_up ~0.77, got {fair_up}");
            }
            other => panic!("expected full-minute TWAP ThetaLeaderTick without dip gate, got {other:?}"),
        }
    }
}
