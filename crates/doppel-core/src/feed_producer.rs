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

use crate::auth_feeds::decode_pmus_book_frame;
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
    /// Optional delay (ns) before forwarding a `DirectedFairTick` on live Coinbase WS so higher-gamma
    /// `5m` streams claim any shared cross-stream shock lock before `15m` streams.
    pub impulse_delay_ns: i64,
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

/// Rolling millisecond spot-impulse tracker that emits [`MarketEvent::DirectedFairTick`] on breakout
/// and optional [`MarketEvent::SpotFairUpdate`] ticks for adaptive edge-convergence exits.
#[derive(Clone, Debug)]
pub struct SpotImpulseTracker {
    cfg: SpotImpulseConfig,
    ticks: VecDeque<(i64, f64)>,
    ticks_2500: VecDeque<(i64, f64)>,
    last_trigger_ns: i64,
    last_fair_emit_ns: i64,
    prev_closed_sec: Option<(i64, f64)>,
    cur_sec: Option<(i64, f64)>,
    live_var_sum: f64,
    live_var_n: u32,
}

impl SpotImpulseTracker {
    pub fn new(cfg: SpotImpulseConfig) -> Self {
        Self {
            cfg,
            ticks: VecDeque::with_capacity(256),
            ticks_2500: VecDeque::with_capacity(512),
            last_trigger_ns: i64::MIN / 2,
            last_fair_emit_ns: i64::MIN / 2,
            prev_closed_sec: None,
            cur_sec: None,
            live_var_sum: 0.0,
            live_var_n: 0,
        }
    }

    pub fn product_id(&self) -> &str {
        &self.cfg.product_id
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
        let (min_sig, max_sig) =
            if self.cfg.product_id == "BTC-USD" { (0.00012, 0.00060) } else { ((0.48 * base).max(0.00010), (2.4 * base).max(0.00060)) };
        sig.clamp(min_sig, max_sig)
    }

    fn update_sec_close(&mut self, ts_ns: i64, price: f64) {
        let sec = ts_ns.div_euclid(NS);
        match self.cur_sec {
            None => self.cur_sec = Some((sec, price)),
            Some((s, _)) if sec == s => self.cur_sec = Some((sec, price)),
            Some((s, prev_px)) if sec > s => {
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

    fn maybe_passive_fair(&mut self, ts_ns: i64, price: f64, sigma: f64, tte_s: f64) -> Option<MarketEvent> {
        if !self.cfg.emit_fair_updates || ts_ns.saturating_sub(self.last_fair_emit_ns) < 50_000_000 {
            return None;
        }
        self.last_fair_emit_ns = ts_ns;
        let fair_up = instant_fair_up(price, self.cfg.window_open_usd, sigma, tte_s.max(1.0));
        Some(MarketEvent::SpotFairUpdate { ts_ns, fair_up })
    }

    pub fn on_spot_match(&mut self, ts_ns: i64, price: f64) -> Option<MarketEvent> {
        if !price.is_finite() || price <= 0.0 {
            return None;
        }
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
        if self.cfg.require_trend_align {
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
        if self.ticks.len() < 2 {
            return self.maybe_passive_fair(ts_ns, price, sigma, tte_s);
        }
        let base_px = self.ticks.front()?.1;
        let dpx = price - base_px;
        let eff_thresh_usd = if self.cfg.min_thresh_bps > 0.0 && self.cfg.sigma_mult > 0.0 {
            base_px * (self.cfg.min_thresh_bps / 10_000.0).max(self.cfg.sigma_mult * sigma)
        } else {
            self.cfg.thresh_usd
        };
        if dpx.abs() < eff_thresh_usd {
            return self.maybe_passive_fair(ts_ns, price, sigma, tte_s);
        }
        if !(15.0..=self.cfg.max_tte_s).contains(&tte_s) {
            return self.maybe_passive_fair(ts_ns, price, sigma, tte_s);
        }
        if ts_ns.saturating_sub(self.last_trigger_ns) < self.cfg.cooldown_ns {
            return self.maybe_passive_fair(ts_ns, price, sigma, tte_s);
        }
        self.last_trigger_ns = ts_ns;
        if self.cfg.require_trend_align && self.ticks_2500.len() >= 2 {
            let b25 = self.ticks_2500.front()?.1;
            let ret = dpx / base_px;
            let ret25 = (price - b25) / b25;
            let side_sign = if dpx > 0.0 { 1.0 } else { -1.0 };
            if ret25 * side_sign < 0.5 * ret.abs() {
                return self.maybe_passive_fair(ts_ns, price, sigma, tte_s);
            }
        }
        self.last_fair_emit_ns = ts_ns;
        let brti_fair_up = instant_fair_up(price, self.cfg.window_open_usd, sigma, tte_s);
        let base_tte_s = tte_s + (self.cfg.lookback_ns.max(0) as f64 / NS as f64);
        let base_fair_up = instant_fair_up(base_px, self.cfg.window_open_usd, sigma, base_tte_s);
        let allowed_side = if dpx > 0.0 { Side::BuyUp } else { Side::SellUp };
        let impulse_delta_c = 100.0
            * if allowed_side == Side::BuyUp { (brti_fair_up - base_fair_up).max(0.0) } else { (base_fair_up - brti_fair_up).max(0.0) };
        Some(MarketEvent::DirectedFairTick {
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
        })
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
    decode_feed_line_with_spot(line, target_slug, seq, None)
}

/// Decode one NDJSON line with optional Coinbase spot-impulse tracking.
pub fn decode_feed_line_with_spot(
    line: &str,
    target_slug: &str,
    seq: &mut u64,
    spot: Option<&mut SpotImpulseTracker>,
) -> Option<MarketEvent> {
    let v: Value = serde_json::from_str(line.trim()).ok()?;
    let ts_ns = json_i64(v.get("ts_ns").or_else(|| v.get("tw")).or_else(|| v.get("received_ns"))).unwrap_or_else(wall_ns);

    // Support Coinbase match frames directly or wrapped inside a tape envelope's `raw` JSON string.
    if let Some(tracker) = spot {
        let candidate = if v.get("type").and_then(|t| t.as_str()) == Some("match") {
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

    if let Some(slug) = frame_slug(&v) {
        if slug != target_slug {
            return None;
        }
    }

    let kind = v.get("kind").or_else(|| v.get("ctl")).and_then(|k| k.as_str()).unwrap_or("");
    if matches!(kind, "feed_reset" | "reconnect") {
        *seq = 0;
        return Some(MarketEvent::PmusFeedReset { ts_ns });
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
        let mut spot = spot_cfg.map(SpotImpulseTracker::new);

        loop {
            match File::open(&path) {
                Ok(mut f) => {
                    if let Ok(meta) = f.metadata() {
                        if meta.len() < offset {
                            // File truncated/rotated: reset offset and notify core of feed reset.
                            offset = 0;
                            seq = 0;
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
                                    if let Some(ev) = decode_feed_line_with_spot(&buf, &target_slug, &mut seq, spot.as_mut()) {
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

/// Direct in-process WebSocket producers (`--features live`, `--live-ws`): zero disk I/O,
/// zero JSONL poll lag (`<50 us` decode-to-channel latency).
#[cfg(feature = "live")]
pub mod live_ws {
    use super::*;
    use futures_util::{SinkExt, StreamExt};
    use serde_json::json;
    use tokio_tungstenite::tungstenite::client::IntoClientRequest;
    use tokio_tungstenite::tungstenite::http::header::{HeaderName, HeaderValue};
    use tokio_tungstenite::tungstenite::Message;

    pub const COINBASE_WS_URL: &str = "wss://ws-feed.exchange.coinbase.com";
    pub const PMUS_WS_URL: &str = "wss://api.polymarket.us/v1/ws/markets";
    pub const DEFAULT_MARKET_SIGNER_SOCK: &str = "/run/pmus-riskd-market-signer/markets.sock";

    /// Connects directly to Coinbase Exchange WS (`matches`), feeding ticks into `SpotImpulseTracker`.
    pub fn spawn_coinbase_ws_producer(spot_cfg: SpotImpulseConfig, tx: mpsc::Sender<MarketEvent>) -> tokio::task::JoinHandle<()> {
        tokio::spawn(async move {
            let mut tracker = SpotImpulseTracker::new(spot_cfg.clone());
            let mut backoff = Duration::from_millis(250);
            loop {
                match tokio_tungstenite::connect_async_with_config(COINBASE_WS_URL, None, true).await {
                    Ok((mut ws, _)) => {
                        backoff = Duration::from_millis(250);
                        let sub = json!({
                            "type": "subscribe",
                            "product_ids": [spot_cfg.product_id],
                            "channels": ["matches"]
                        })
                        .to_string();
                        if ws.send(Message::Text(sub.into())).await.is_err() {
                            tokio::time::sleep(backoff).await;
                            continue;
                        }
                        while let Some(msg) = ws.next().await {
                            let Ok(Message::Text(txt)) = msg else { continue };
                            let Ok(v) = serde_json::from_str::<Value>(&txt) else { continue };
                            if v.get("type").and_then(|t| t.as_str()) != Some("match") {
                                continue;
                            }
                            if v.get("product_id").and_then(|p| p.as_str()) != Some(tracker.product_id()) {
                                continue;
                            }
                            if let Some(px) = json_f64(v.get("price")) {
                                if let Some(mut ev) = tracker.on_spot_match(wall_ns(), px) {
                                    if spot_cfg.impulse_delay_ns > 0 {
                                        if let MarketEvent::DirectedFairTick { ref mut ts_ns, ref mut spine, .. } = ev {
                                            tokio::time::sleep(Duration::from_nanos(spot_cfg.impulse_delay_ns as u64)).await;
                                            let now = wall_ns();
                                            let dt_s = (now.saturating_sub(*ts_ns)) as f64 / 1_000_000_000.0;
                                            *ts_ns = now;
                                            spine.tte_s = (spine.tte_s - dt_s).max(0.0);
                                        }
                                    }
                                    if tx.send(ev).await.is_err() {
                                        return;
                                    }
                                }
                            }
                        }
                    }
                    Err(e) => {
                        eprintln!("coinbase ws connect error: {e}");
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

    /// Connects directly to PM US Markets WS using the host market-data signer socket, emitting
    /// `PmusFeedReset` on every (re)connect and `PmusBook` on every `marketData` frame.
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
                            let Ok(v) = serde_json::from_str::<Value>(&txt) else { continue };
                            if let Some(s) = frame_slug(&v) {
                                if s != slug {
                                    continue;
                                }
                            }
                            if v.get("marketData").is_some() {
                                seq = seq.saturating_add(1);
                                if let Some(ev) = decode_pmus_book_frame(wall_ns(), seq, &v) {
                                    if tx.send(ev).await.is_err() {
                                        return;
                                    }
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
            min_thresh_bps: 0.0,
            sigma_mult: 0.0,
            emit_fair_updates: false,
            require_trend_align: false,
            impulse_delay_ns: 0,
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
}
