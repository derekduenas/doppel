//! WebSocket book-frame decoders (PM US `marketData`, Kalshi `orderbook_snapshot`) and, behind the
//! `live` feature only, venue request signing (Kalshi REST + host-isolated PM US REST Unix-socket signer).
//!
//! PM US auth never holds a raw trading key in-process: it requests per-request `X-PM-*` headers
//! from a dedicated host order-signer Unix socket (`/run/pmus-riskd-order-signer/orders.sock`),
//! isolated from the market-data WS signer (`/run/pmus-riskd-market-signer/markets.sock`).

use std::collections::BTreeMap;

use serde_json::Value;

use crate::engines::BookTop;
use crate::runner::MarketEvent;

#[cfg(feature = "live")]
pub mod signing {
    use std::path::Path;
    use std::time::Duration;

    use doppel_tape::kalshi::{Credential as KalshiCredential, SigningKey};
    use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
    use tokio::net::UnixStream;

    pub const DEFAULT_PMUS_ORDER_SIGNER_SOCK: &str = "/run/pmus-riskd-order-signer/orders.sock";
    pub const DEFAULT_KALSHI_ORDER_SIGNER_SOCK: &str = "/run/kalshi-riskd-order-signer/orders.sock";
    pub const PMUS_HEADER_NAMES: [&str; 3] = ["X-PM-Access-Key", "X-PM-Timestamp", "X-PM-Signature"];
    pub const KALSHI_HEADER_NAMES: [&str; 3] = ["KALSHI-ACCESS-KEY", "KALSHI-ACCESS-TIMESTAMP", "KALSHI-ACCESS-SIGNATURE"];

    /// Signed Kalshi REST headers. The signature covers timestamp + method + path.
    pub fn sign_kalshi_http_headers(cred: &KalshiCredential, method: &str, path: &str, now_ms: i64) -> Vec<(String, String)> {
        let ts_ms = now_ms.to_string();
        let sig = cred.key.sign(&ts_ms, method, path);
        vec![
            ("KALSHI-ACCESS-KEY".into(), cred.key_id.clone()),
            ("KALSHI-ACCESS-TIMESTAMP".into(), ts_ms),
            ("KALSHI-ACCESS-SIGNATURE".into(), sig),
        ]
    }

    /// Load a Kalshi JSON credential `{"key_id", "private_key_pem"}` without echoing secrets on error.
    pub fn load_kalshi_credential_file(path: &Path) -> Result<KalshiCredential, String> {
        let bytes = std::fs::read(path).map_err(|e| format!("kalshi credential read failed: {:?}", e.kind()))?;
        let v: serde_json::Value = serde_json::from_slice(&bytes).map_err(|_| "kalshi credential JSON malformed".to_string())?;
        let key_id = v.get("key_id").and_then(|x| x.as_str()).filter(|s| !s.is_empty()).ok_or("missing key_id")?.to_string();
        let pem = v.get("private_key_pem").and_then(|x| x.as_str()).ok_or("missing private_key_pem")?;
        let key = SigningKey::from_pem(pem).map_err(|e| format!("invalid kalshi key: {e}"))?;
        Ok(KalshiCredential { key_id, key })
    }

    fn validate_rest_target(prefix: &str, method: &str, path: &str, required_prefix: &str) -> Result<String, String> {
        if !matches!(method, "GET" | "POST" | "DELETE") {
            return Err(format!("unsupported {prefix} method {method:?}"));
        }
        let clean = path.split('?').next().unwrap_or(path);
        if !clean.starts_with(required_prefix) || clean.bytes().any(|b| !(0x21..0x7f).contains(&b)) {
            return Err(format!("invalid {prefix} REST path"));
        }
        Ok(clean.to_string())
    }

    async fn fetch_unix_signer_headers(
        sock: &Path,
        header_names: [&str; 3],
        req_line: &str,
        label: &str,
        timeout: Duration,
    ) -> Result<Vec<(String, String)>, String> {
        let mut s = tokio::time::timeout(timeout, UnixStream::connect(sock))
            .await
            .map_err(|_| format!("{label} signer connect failed: Timeout"))?
            .map_err(|e| format!("{label} signer connect failed: {:?}", e.kind()))?;
        let mut line = Vec::new();
        let io = async {
            s.write_all(req_line.as_bytes()).await?;
            let mut r = BufReader::new(&mut s);
            r.read_until(b'\n', &mut line).await
        };
        tokio::time::timeout(timeout, io)
            .await
            .map_err(|_| format!("{label} signer read failed: Timeout"))?
            .map_err(|e| format!("{label} signer read failed: {:?}", e.kind()))?;
        if !line.ends_with(b"\n") {
            return Err(format!("{label} signer reply malformed"));
        }
        let body = line.strip_suffix(b"\n").unwrap();
        let body = body.strip_suffix(b"\r").unwrap_or(body);
        let parts: Vec<&[u8]> = body.split(|b| *b == b'\t').collect();
        if parts.len() != 3 || parts.iter().any(|p| p.is_empty()) || !parts[1].iter().all(u8::is_ascii_digit) {
            return Err(format!("{label} signer reply malformed"));
        }
        if parts.iter().any(|p| p.iter().any(|b| !(0x20..0x7f).contains(b))) {
            return Err(format!("{label} signer reply has invalid characters"));
        }
        Ok(header_names.iter().zip(parts).map(|(n, p)| ((*n).to_string(), String::from_utf8(p.to_vec()).expect("ascii"))).collect())
    }

    /// Ask the host-isolated PM US order signer on a Unix socket for fresh `X-PM-*` headers.
    pub async fn fetch_pmus_rest_headers(
        sock: &Path,
        method: &str,
        path: &str,
        timeout: Duration,
    ) -> Result<Vec<(String, String)>, String> {
        let clean_path = validate_rest_target("PM US", method, path, "/")?;
        let req_line = format!("sign-rest\t{method}\t{clean_path}\n");
        fetch_unix_signer_headers(sock, PMUS_HEADER_NAMES, &req_line, "pmus order", timeout).await
    }

    /// Ask the host-isolated Kalshi signer on a Unix socket for fresh `KALSHI-ACCESS-*` headers.
    pub async fn fetch_kalshi_rest_headers(
        sock: &Path,
        method: &str,
        path: &str,
        timeout: Duration,
    ) -> Result<Vec<(String, String)>, String> {
        let clean_path = validate_rest_target("Kalshi", method, path, "/trade-api/")?;
        let req_line = format!("sign-rest\t{method}\t{clean_path}\n");
        fetch_unix_signer_headers(sock, KALSHI_HEADER_NAMES, &req_line, "kalshi order", timeout).await
    }
}

fn json_f64(v: &Value) -> Option<f64> {
    v.as_f64().or_else(|| v.as_str().and_then(|s| s.parse::<f64>().ok())).filter(|x| x.is_finite())
}

/// Decode a PM US `marketData` WebSocket frame into `MarketEvent::PmusBook`.
/// Rejects closed/halted market states and scans all levels for the best positive-quantity bid/ask.
pub fn decode_pmus_book_frame(ts_ns: i64, seq: u64, frame: &Value) -> Option<MarketEvent> {
    let md = frame.get("marketData").unwrap_or(frame);
    if let Some(state) = md.get("state").and_then(|v| v.as_str()) {
        if state != "MARKET_STATE_OPEN" {
            return None;
        }
    }
    let bids = md.get("bids").and_then(|v| v.as_array())?;
    let asks = md.get("offers").or_else(|| md.get("asks")).and_then(|v| v.as_array())?;

    let mut best_bid_c = f64::NEG_INFINITY;
    let mut bid_qty = 0.0;
    for lvl in bids {
        let px_usd = json_f64(lvl.get("px").and_then(|p| p.get("value")).unwrap_or(lvl.get("price").unwrap_or(&Value::Null)))?;
        let qty = json_f64(lvl.get("qty").unwrap_or(lvl.get("size").unwrap_or(&Value::Null)))?;
        if qty > 0.0 {
            let px_c = if lvl.get("px").is_some() || px_usd < 1.0 { px_usd * 100.0 } else { px_usd };
            if px_c > best_bid_c + 1e-9 {
                best_bid_c = px_c;
                bid_qty = qty;
            } else if (px_c - best_bid_c).abs() <= 1e-9 {
                bid_qty += qty;
            }
        }
    }

    let mut best_ask_c = f64::INFINITY;
    let mut ask_qty = 0.0;
    for lvl in asks {
        let px_usd = json_f64(lvl.get("px").and_then(|p| p.get("value")).unwrap_or(lvl.get("price").unwrap_or(&Value::Null)))?;
        let qty = json_f64(lvl.get("qty").unwrap_or(lvl.get("size").unwrap_or(&Value::Null)))?;
        if qty > 0.0 {
            let px_c = if lvl.get("px").is_some() || px_usd < 1.0 { px_usd * 100.0 } else { px_usd };
            if px_c < best_ask_c - 1e-9 {
                best_ask_c = px_c;
                ask_qty = qty;
            } else if (px_c - best_ask_c).abs() <= 1e-9 {
                ask_qty += qty;
            }
        }
    }

    if !best_bid_c.is_finite()
        || !best_ask_c.is_finite()
        || !(0.0..=100.0).contains(&best_bid_c)
        || !(0.0..=100.0).contains(&best_ask_c)
        || best_bid_c >= best_ask_c
    {
        return None;
    }

    Some(MarketEvent::PmusBook { ts_ns, seq, book: BookTop { best_bid_c, best_ask_c, bid_size: bid_qty, ask_size: ask_qty } })
}

/// Zero-allocation slice helper: extracts the unescaped JSON string value immediately following `key`
/// (e.g., `key = "\"marketSlug\""`).
#[inline]
pub fn json_str_after<'a>(haystack: &'a str, key: &str) -> Option<&'a str> {
    let idx = haystack.find(key)?;
    let rest = haystack[idx + key.len()..].trim_start();
    let rest = rest.strip_prefix(':')?.trim_start();
    let rest = rest.strip_prefix('"')?;
    let end = rest.find('"')?;
    Some(&rest[..end])
}

/// Zero-allocation slice helper: extracts a finite `f64` (quoted string or bare JSON number)
/// immediately following `key`.
#[inline]
pub fn json_f64_after(haystack: &str, key: &str) -> Option<f64> {
    let idx = haystack.find(key)?;
    let rest = haystack[idx + key.len()..].trim_start();
    let rest = rest.strip_prefix(':')?.trim_start();
    let token = if let Some(inner) = rest.strip_prefix('"') {
        let end = inner.find('"')?;
        &inner[..end]
    } else {
        let end = rest.find(|c: char| !(c.is_ascii_digit() || matches!(c, '.' | '-' | '+' | 'e' | 'E'))).unwrap_or(rest.len());
        &rest[..end]
    };
    token.parse::<f64>().ok().filter(|v| v.is_finite())
}

#[inline]
fn json_array_slice<'a>(haystack: &'a str, key: &str) -> Option<&'a str> {
    let idx = haystack.find(key)?;
    let rest = haystack[idx + key.len()..].trim_start();
    let rest = rest.strip_prefix(':')?.trim_start();
    if !rest.starts_with('[') {
        return None;
    }
    let bytes = rest.as_bytes();
    let mut depth = 0i32;
    let mut in_str = false;
    let mut esc = false;
    for (i, &b) in bytes.iter().enumerate() {
        if in_str {
            if esc {
                esc = false;
            } else if b == b'\\' {
                esc = true;
            } else if b == b'"' {
                in_str = false;
            }
            continue;
        }
        match b {
            b'"' => in_str = true,
            b'[' => depth += 1,
            b']' => {
                depth -= 1;
                if depth == 0 {
                    return Some(&rest[1..i]);
                }
            }
            _ => {}
        }
    }
    None
}

fn scan_pmus_levels(arr_inner: &str, is_bid: bool) -> Option<(f64, f64)> {
    let bytes = arr_inner.as_bytes();
    let mut best_c = if is_bid { f64::NEG_INFINITY } else { f64::INFINITY };
    let mut best_qty = 0.0;
    let mut obj_start: Option<usize> = None;
    let mut depth = 0i32;
    let mut in_str = false;
    let mut esc = false;
    for (i, &b) in bytes.iter().enumerate() {
        if in_str {
            if esc {
                esc = false;
            } else if b == b'\\' {
                esc = true;
            } else if b == b'"' {
                in_str = false;
            }
            continue;
        }
        match b {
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
                        let obj = &arr_inner[st..=i];
                        let has_px_obj = obj.contains("\"px\"");
                        let px_usd = if has_px_obj { json_f64_after(obj, "\"value\"")? } else { json_f64_after(obj, "\"price\"")? };
                        let qty = json_f64_after(obj, "\"qty\"").or_else(|| json_f64_after(obj, "\"size\""))?;
                        if qty > 0.0 {
                            let px_c = if has_px_obj || px_usd < 1.0 { px_usd * 100.0 } else { px_usd };
                            if is_bid {
                                if px_c > best_c + 1e-9 {
                                    best_c = px_c;
                                    best_qty = qty;
                                } else if (px_c - best_c).abs() <= 1e-9 {
                                    best_qty += qty;
                                }
                            } else if px_c < best_c - 1e-9 {
                                best_c = px_c;
                                best_qty = qty;
                            } else if (px_c - best_c).abs() <= 1e-9 {
                                best_qty += qty;
                            }
                        }
                    }
                }
            }
            _ => {}
        }
    }
    Some((best_c, best_qty))
}

/// Zero-heap-allocation fast decoder for live PM US `marketData` WebSocket text frames.
/// Verifies `marketSlug == target_slug` (when present) and `state == "MARKET_STATE_OPEN"`,
/// returning the exact same `MarketEvent::PmusBook` as [`decode_pmus_book_frame`] without DOM allocation.
pub fn decode_pmus_book_str(ts_ns: i64, seq: u64, target_slug: &str, raw: &str) -> Option<MarketEvent> {
    if !raw.contains("\"marketData\"") {
        return None;
    }
    if let Some(slug) = json_str_after(raw, "\"marketSlug\"").or_else(|| json_str_after(raw, "\"slug\"")) {
        if slug != target_slug {
            return None;
        }
    }
    let md_idx = raw.find("\"marketData\"")?;
    let md_slice = &raw[md_idx..];
    if let Some(state) = json_str_after(md_slice, "\"state\"") {
        if state != "MARKET_STATE_OPEN" {
            return None;
        }
    }
    let bids_s = json_array_slice(md_slice, "\"bids\"")?;
    let asks_s = json_array_slice(md_slice, "\"offers\"").or_else(|| json_array_slice(md_slice, "\"asks\""))?;
    let (best_bid_c, bid_size) = scan_pmus_levels(bids_s, true)?;
    let (best_ask_c, ask_size) = scan_pmus_levels(asks_s, false)?;
    if !best_bid_c.is_finite()
        || !best_ask_c.is_finite()
        || !(0.0..=100.0).contains(&best_bid_c)
        || !(0.0..=100.0).contains(&best_ask_c)
        || best_bid_c >= best_ask_c
    {
        return None;
    }
    Some(MarketEvent::PmusBook { ts_ns, seq, book: BookTop { best_bid_c, best_ask_c, bid_size, ask_size } })
}

/// Decode a Kalshi `orderbook_snapshot` WebSocket frame into `MarketEvent::KalshiBook`.
/// Supports both modern fixed-point dollar arrays (`yes_dollars_fp`/`no_dollars_fp`, `yes_dollars`/`no_dollars`)
/// and legacy cent arrays (`yes`/`no`). Filters out zero-quantity deleted levels.
pub fn decode_kalshi_book_frame(ts_ns: i64, close_s: i64, frame: &Value) -> Option<MarketEvent> {
    let msg = frame.get("msg").or_else(|| frame.get("orderbook_fp")).unwrap_or(frame);
    let (yes_bids, is_dollars) = if let Some(a) = msg.get("yes_dollars_fp").or_else(|| msg.get("yes_dollars")).and_then(|v| v.as_array()) {
        (a, true)
    } else {
        (msg.get("yes").and_then(|v| v.as_array())?, false)
    };
    let no_bids = msg.get("no_dollars_fp").or_else(|| msg.get("no_dollars")).or_else(|| msg.get("no")).and_then(|v| v.as_array())?;

    let best_yes_bid = yes_bids
        .iter()
        .filter_map(|lvl| {
            let a = lvl.as_array()?;
            let raw_px = json_f64(a.first()?)?;
            let qty = json_f64(a.get(1)?)?;
            (qty > 0.0).then_some(if is_dollars { raw_px * 100.0 } else { raw_px })
        })
        .fold(f64::NEG_INFINITY, f64::max);
    let best_no_bid = no_bids
        .iter()
        .filter_map(|lvl| {
            let a = lvl.as_array()?;
            let raw_px = json_f64(a.first()?)?;
            let qty = json_f64(a.get(1)?)?;
            (qty > 0.0).then_some(if is_dollars { raw_px * 100.0 } else { raw_px })
        })
        .fold(f64::NEG_INFINITY, f64::max);
    if !best_yes_bid.is_finite() || !best_no_bid.is_finite() {
        return None;
    }

    let up_ask_c = (100.0 - best_no_bid).clamp(1.0, 99.0);
    let down_ask_c = (100.0 - best_yes_bid).clamp(1.0, 99.0);
    let mid_up_c = 0.5 * (best_yes_bid + up_ask_c);
    Some(MarketEvent::KalshiBook { ts_ns, close_s, up_ask_c, down_ask_c, mid_up_c })
}

#[derive(Clone, Copy, Debug)]
pub enum KalshiBookUpdate {
    Book(MarketEvent),
    GapReset,
    Ignored,
}

/// Real-time incremental L2 Kalshi book maintaining `yes_bids` and `no_bids` across
/// `orderbook_snapshot` + contiguous `orderbook_delta` WebSocket frames (sequence-gap guarded).
#[derive(Clone, Debug, Default)]
pub struct KalshiOrderBook {
    yes_bids: BTreeMap<i32, f64>,
    no_bids: BTreeMap<i32, f64>,
    sid: Option<u64>,
    last_seq: Option<u64>,
    synced: bool,
}

impl KalshiOrderBook {
    pub fn reset(&mut self) {
        self.yes_bids.clear();
        self.no_bids.clear();
        self.sid = None;
        self.last_seq = None;
        self.synced = false;
    }

    fn parse_tick(v: &Value, is_dollars: bool) -> Option<i32> {
        let px = json_f64(v)?;
        let ticks = if is_dollars { (px * 10_000.0).round() as i32 } else { (px * 100.0).round() as i32 };
        (1..=9_999).contains(&ticks).then_some(ticks)
    }

    fn load_side(arr: &[Value], is_dollars: bool, dst: &mut BTreeMap<i32, f64>) {
        dst.clear();
        for lvl in arr {
            let Some(a) = lvl.as_array() else { continue };
            let Some(tick) = a.first().and_then(|v| Self::parse_tick(v, is_dollars)) else { continue };
            let Some(qty) = a.get(1).and_then(json_f64) else { continue };
            if qty > 1e-6 {
                dst.insert(tick, qty);
            }
        }
    }

    #[inline]
    pub fn top_book(&self) -> Option<BookTop> {
        let (&yt, &y_sz) = self.yes_bids.iter().next_back()?;
        let (&nt, &n_sz) = self.no_bids.iter().next_back()?;
        let best_bid_c = f64::from(yt) / 100.0;
        let best_ask_c = 100.0 - f64::from(nt) / 100.0;
        if !(0.0..100.0).contains(&best_bid_c)
            || !(0.0..=100.0).contains(&best_ask_c)
            || best_bid_c <= 0.0
            || best_ask_c >= 100.0
            || best_bid_c >= best_ask_c
        {
            return None;
        }
        Some(BookTop { best_bid_c, best_ask_c, bid_size: y_sz, ask_size: n_sz })
    }

    pub fn apply_frame(&mut self, expected_ticker: &str, ts_ns: i64, frame: &Value) -> KalshiBookUpdate {
        let typ = frame.get("type").and_then(|v| v.as_str()).unwrap_or("");
        let msg = frame.get("msg").unwrap_or(frame);
        let ticker_ok = msg.get("market_ticker").and_then(|v| v.as_str()).is_none_or(|t| t == expected_ticker);
        let frame_sid = frame.get("sid").and_then(|v| v.as_u64());
        let frame_seq = frame.get("seq").and_then(|v| v.as_u64());

        match typ {
            "orderbook_snapshot" => {
                if !ticker_ok {
                    return KalshiBookUpdate::Ignored;
                }
                self.yes_bids.clear();
                self.no_bids.clear();
                if let Some(a) = msg.get("yes_dollars_fp").or_else(|| msg.get("yes_dollars")).and_then(|v| v.as_array()) {
                    Self::load_side(a, true, &mut self.yes_bids);
                } else if let Some(a) = msg.get("yes").and_then(|v| v.as_array()) {
                    Self::load_side(a, false, &mut self.yes_bids);
                }
                if let Some(a) = msg.get("no_dollars_fp").or_else(|| msg.get("no_dollars")).and_then(|v| v.as_array()) {
                    Self::load_side(a, true, &mut self.no_bids);
                } else if let Some(a) = msg.get("no").and_then(|v| v.as_array()) {
                    Self::load_side(a, false, &mut self.no_bids);
                }
                self.sid = frame_sid;
                self.last_seq = frame_seq;
                self.synced = true;
                match self.top_book() {
                    Some(book) => {
                        KalshiBookUpdate::Book(MarketEvent::KalshiPrimaryBook { ts_ns, seq: frame_seq.unwrap_or(1).max(1), book })
                    }
                    None => KalshiBookUpdate::Ignored,
                }
            }
            "orderbook_delta" => {
                if !self.synced || self.sid.is_some_and(|s| frame_sid.is_some_and(|fs| fs != s)) {
                    return KalshiBookUpdate::Ignored;
                }
                if let (Some(prev), Some(seq)) = (self.last_seq, frame_seq) {
                    if seq != prev + 1 {
                        self.reset();
                        return KalshiBookUpdate::GapReset;
                    }
                    self.last_seq = Some(seq);
                }
                if !ticker_ok {
                    return KalshiBookUpdate::Ignored;
                }
                let Some(side) = msg.get("side").and_then(|v| v.as_str()) else { return KalshiBookUpdate::Ignored };
                let is_dollars = msg.get("price_dollars").is_some();
                let Some(tick) = msg.get("price_dollars").or_else(|| msg.get("price")).and_then(|v| Self::parse_tick(v, is_dollars)) else {
                    return KalshiBookUpdate::Ignored;
                };
                let Some(delta) = msg.get("delta_fp").or_else(|| msg.get("delta")).and_then(json_f64) else {
                    return KalshiBookUpdate::Ignored;
                };
                let map = match side {
                    "yes" => &mut self.yes_bids,
                    "no" => &mut self.no_bids,
                    _ => return KalshiBookUpdate::Ignored,
                };
                let new_q = map.get(&tick).copied().unwrap_or(0.0) + delta;
                if new_q > 1e-6 {
                    map.insert(tick, new_q);
                } else {
                    map.remove(&tick);
                }
                let seq = self.last_seq.unwrap_or(1).max(1);
                match self.top_book() {
                    Some(book) => KalshiBookUpdate::Book(MarketEvent::KalshiPrimaryBook { ts_ns, seq, book }),
                    None => KalshiBookUpdate::Ignored,
                }
            }
            _ => KalshiBookUpdate::Ignored,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn decodes_pmus_and_kalshi_ws_book_frames_into_market_events() {
        let pmus_frame = json!({
            "marketData": {
                "bids": [{"px": {"value": "0.48"}, "qty": "120"}],
                "offers": [{"px": {"value": "0.50"}, "qty": "95"}]
            }
        });
        let ev = decode_pmus_book_frame(1_000, 7, &pmus_frame).expect("pmus decode ok");
        match ev {
            MarketEvent::PmusBook { seq, book, .. } => {
                assert_eq!(seq, 7);
                assert!((book.best_bid_c - 48.0).abs() < 1e-9);
                assert!((book.best_ask_c - 50.0).abs() < 1e-9);
                assert!((book.bid_size - 120.0).abs() < 1e-9);
            }
            other => panic!("unexpected event: {other:?}"),
        }

        let agg_frame = json!({
            "marketData": {
                "bids": [
                    {"px": {"value": "0.47"}, "qty": "200"},
                    {"px": {"value": "0.48"}, "qty": "15"},
                    {"px": {"value": "0.48"}, "qty": "25"}
                ],
                "offers": [
                    {"px": {"value": "0.50"}, "qty": "3"},
                    {"px": {"value": "0.50"}, "qty": "17"},
                    {"px": {"value": "0.51"}, "qty": "100"}
                ]
            }
        });
        match decode_pmus_book_frame(1_500, 8, &agg_frame).expect("aggregated pmus decode ok") {
            MarketEvent::PmusBook { book, .. } => {
                assert!((book.best_bid_c - 48.0).abs() < 1e-9);
                assert!((book.best_ask_c - 50.0).abs() < 1e-9);
                assert!((book.bid_size - 40.0).abs() < 1e-9);
                assert!((book.ask_size - 20.0).abs() < 1e-9);
            }
            other => panic!("unexpected event: {other:?}"),
        }

        let kalshi_frame = json!({
            "msg": {
                "yes": [[47, 50], [49, 80]],
                "no": [[48, 40], [50, 60]]
            }
        });
        let kev = decode_kalshi_book_frame(2_000, 900, &kalshi_frame).expect("kalshi decode ok");
        match kev {
            MarketEvent::KalshiBook { up_ask_c, down_ask_c, mid_up_c, close_s, .. } => {
                assert_eq!(close_s, 900);
                assert!((up_ask_c - 50.0).abs() < 1e-9);
                assert!((down_ask_c - 51.0).abs() < 1e-9);
                assert!((mid_up_c - 49.5).abs() < 1e-9);
            }
            other => panic!("unexpected event: {other:?}"),
        }

        // Verify zero-allocation `decode_pmus_book_str` matches `decode_pmus_book_frame` bit-for-bit
        // including same-price level aggregation and slug/state filtering.
        let raw_agg = json!({
            "marketData": {
                "marketSlug": "cpc-btc-updown-5m-live",
                "state": "MARKET_STATE_OPEN",
                "bids": [
                    {"px": {"value": "0.68"}, "qty": "15"},
                    {"px": {"value": "0.68"}, "qty": "25"},
                    {"px": {"value": "0.66"}, "qty": "100"}
                ],
                "offers": [
                    {"px": {"value": "0.71"}, "qty": "12"},
                    {"px": {"value": "0.71"}, "qty": "8"},
                    {"px": {"value": "0.73"}, "qty": "50"}
                ]
            }
        });
        let raw_txt = raw_agg.to_string();
        let dom_ev = decode_pmus_book_frame(9_999, 7, &raw_agg);
        let zc_ev = decode_pmus_book_str(9_999, 7, "cpc-btc-updown-5m-live", &raw_txt);
        match (zc_ev, dom_ev) {
            (
                Some(MarketEvent::PmusBook { ts_ns: t1, seq: s1, book: b1 }),
                Some(MarketEvent::PmusBook { ts_ns: t2, seq: s2, book: b2 }),
            ) => {
                assert_eq!((t1, s1, b1), (t2, s2, b2));
            }
            other => panic!("expected matching PmusBook events, got {other:?}"),
        }
        assert!(decode_pmus_book_str(9_999, 7, "wrong-slug", &raw_txt).is_none());
    }

    #[cfg(feature = "live")]
    #[tokio::test]
    async fn pmus_rest_signer_socket_validates_and_signs() {
        use std::time::Duration;
        use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
        use tokio::net::UnixListener;

        let dir = std::env::temp_dir().join(format!("doppel-pmus-signer-{}", std::process::id()));
        let _ = std::fs::create_dir_all(&dir);
        let sock = dir.join("orders.sock");
        let _ = std::fs::remove_file(&sock);

        let listener = UnixListener::bind(&sock).expect("bind unix sock");
        let srv = tokio::spawn(async move {
            for _ in 0..2 {
                let (mut stream, _) = listener.accept().await.unwrap();
                let mut line = String::new();
                let mut r = BufReader::new(&mut stream);
                r.read_line(&mut line).await.unwrap();
                if line == "sign-rest\tPOST\t/v1/orders\n" {
                    stream.write_all(b"key-123\t1796000400000\tsig-abc\n").await.unwrap();
                } else {
                    stream.write_all(b"bad-reply\n").await.unwrap();
                }
            }
        });

        let headers = signing::fetch_pmus_rest_headers(&sock, "POST", "/v1/orders?foo=bar", Duration::from_secs(1))
            .await
            .expect("valid signed headers");
        assert_eq!(
            headers,
            vec![
                ("X-PM-Access-Key".into(), "key-123".into()),
                ("X-PM-Timestamp".into(), "1796000400000".into()),
                ("X-PM-Signature".into(), "sig-abc".into()),
            ]
        );

        let err = signing::fetch_pmus_rest_headers(&sock, "GET", "/v1/account/balances", Duration::from_secs(1))
            .await
            .expect_err("malformed signer reply must fail");
        assert!(!err.contains("bad-reply"), "error must not echo signer bytes: {err}");

        assert!(signing::fetch_pmus_rest_headers(&sock, "PUT", "/v1/orders", Duration::from_secs(1)).await.is_err());
        assert!(signing::fetch_pmus_rest_headers(&sock, "POST", "v1/orders", Duration::from_secs(1)).await.is_err());

        srv.await.unwrap();
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn kalshi_orderbook_applies_snapshots_deltas_and_detects_seq_gaps() {
        let mut ob = KalshiOrderBook::default();
        let tk = "KXBTC15M-26DEC012130-30";

        let snap = json!({
            "type": "orderbook_snapshot",
            "sid": 7,
            "seq": 10,
            "msg": {
                "market_ticker": tk,
                "yes_dollars_fp": [["0.4000", "10.00"], ["0.4200", "5.00"]],
                "no_dollars_fp": [["0.5500", "7.00"]]
            }
        });
        match ob.apply_frame(tk, 1_000, &snap) {
            KalshiBookUpdate::Book(MarketEvent::KalshiPrimaryBook { seq, book, .. }) => {
                assert_eq!(seq, 10);
                assert!((book.best_bid_c - 42.0).abs() < 1e-9);
                assert!((book.best_ask_c - 45.0).abs() < 1e-9);
                assert!((book.bid_size - 5.0).abs() < 1e-9);
                assert!((book.ask_size - 7.0).abs() < 1e-9);
            }
            other => panic!("expected snapshot Book, got {other:?}"),
        }

        // seq=11: improve NO bid to 0.5600 -> YES ask drops to 44.00c
        let d1 = json!({
            "type": "orderbook_delta", "sid": 7, "seq": 11,
            "msg": {"market_ticker": tk, "side": "no", "price_dollars": "0.5600", "delta_fp": "4.00"}
        });
        match ob.apply_frame(tk, 2_000, &d1) {
            KalshiBookUpdate::Book(MarketEvent::KalshiPrimaryBook { seq, book, .. }) => {
                assert_eq!(seq, 11);
                assert!((book.best_ask_c - 44.0).abs() < 1e-9);
                assert!((book.ask_size - 4.0).abs() < 1e-9);
            }
            other => panic!("expected delta Book, got {other:?}"),
        }

        // seq=12: cancel top YES bid 0.4200 -> falls back to 0.4000 (qty 10.0)
        let d2 = json!({
            "type": "orderbook_delta", "sid": 7, "seq": 12,
            "msg": {"market_ticker": tk, "side": "yes", "price_dollars": "0.4200", "delta_fp": "-5.00"}
        });
        match ob.apply_frame(tk, 3_000, &d2) {
            KalshiBookUpdate::Book(MarketEvent::KalshiPrimaryBook { book, .. }) => {
                assert!((book.best_bid_c - 40.0).abs() < 1e-9);
                assert!((book.bid_size - 10.0).abs() < 1e-9);
            }
            other => panic!("expected fallback Book, got {other:?}"),
        }

        // seq=14 (skipped 13!) -> GapReset and book invalidated!
        let gap = json!({
            "type": "orderbook_delta", "sid": 7, "seq": 14,
            "msg": {"market_ticker": tk, "side": "yes", "price_dollars": "0.4100", "delta_fp": "2.00"}
        });
        assert!(matches!(ob.apply_frame(tk, 4_000, &gap), KalshiBookUpdate::GapReset));
        assert!(ob.top_book().is_none());
    }

    #[cfg(feature = "live")]
    #[tokio::test]
    async fn kalshi_rest_signer_socket_validates_and_signs() {
        use std::time::Duration;
        use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
        use tokio::net::UnixListener;

        let dir = std::env::temp_dir().join(format!("doppel-kalshi-signer-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let sock = dir.join("orders.sock");

        let listener = UnixListener::bind(&sock).expect("bind unix sock");
        let srv = tokio::spawn(async move {
            let (mut stream, _) = listener.accept().await.unwrap();
            let mut line = String::new();
            let mut r = BufReader::new(&mut stream);
            r.read_line(&mut line).await.unwrap();
            assert_eq!(line, "sign-rest\tPOST\t/trade-api/v2/portfolio/events/orders\n");
            stream.write_all(b"k-kid\t1796180000123\tk-sig\n").await.unwrap();
        });

        let headers = signing::fetch_kalshi_rest_headers(&sock, "POST", "/trade-api/v2/portfolio/events/orders", Duration::from_secs(1))
            .await
            .expect("kalshi headers");
        assert_eq!(
            headers,
            vec![
                ("KALSHI-ACCESS-KEY".into(), "k-kid".into()),
                ("KALSHI-ACCESS-TIMESTAMP".into(), "1796180000123".into()),
                ("KALSHI-ACCESS-SIGNATURE".into(), "k-sig".into()),
            ]
        );
        assert!(signing::fetch_kalshi_rest_headers(&sock, "GET", "/v1/account/balances", Duration::from_secs(1)).await.is_err());

        srv.await.unwrap();
        let _ = std::fs::remove_dir_all(&dir);
    }
}
