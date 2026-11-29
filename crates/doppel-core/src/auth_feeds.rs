//! Live Venue Auth Signers & WebSocket Frame Decoders (reusing `doppel-tape`).
//!
//! - Kalshi HTTP signing: Ed25519 / RSA-PSS via `doppel_tape::kalshi::Credential` for `GET`/`POST`/`DELETE`.
//! - PM US HTTP signing: Unix-socket host signer via `doppel_tape::pmus::fetch_signed_headers`
//!   (private keys never enter `doppel-core-exec` process memory).
//! - Live WS frame decoders: converts raw PM US & Kalshi L2 book JSON into `MarketEvent`.

use std::time::Duration;

use doppel_tape::clock::wall_ns;
use doppel_tape::kalshi::Credential as KalshiCredential;
use doppel_tape::pmus::fetch_signed_headers as fetch_pmus_signer_headers;
use serde_json::Value;

use crate::engines::BookTop;
use crate::runner::MarketEvent;

/// Generate signed Kalshi REST headers for any HTTP method (`GET`, `POST`, `DELETE`).
pub fn sign_kalshi_http_headers(cred: &KalshiCredential, method: &str, path: &str) -> Vec<(String, String)> {
    let ts_ms = (wall_ns() / 1_000_000).to_string();
    let sig = cred.key.sign(&ts_ms, method, path);
    vec![
        ("KALSHI-ACCESS-KEY".into(), cred.key_id.clone()),
        ("KALSHI-ACCESS-TIMESTAMP".into(), ts_ms),
        ("KALSHI-ACCESS-SIGNATURE".into(), sig),
    ]
}

/// Request fresh signed `X-PM-*` headers from the host PM US Unix-socket signer.
pub async fn fetch_pmus_http_headers(signer_sock: &str, timeout: Duration) -> Result<Vec<(String, String)>, String> {
    fetch_pmus_signer_headers(signer_sock, timeout).await
}

fn json_f64(v: &Value) -> Option<f64> {
    v.as_f64().or_else(|| v.as_str().and_then(|s| s.parse::<f64>().ok())).filter(|x| x.is_finite())
}

/// Decode a PM US `marketData` WebSocket frame into `MarketEvent::PmusBook`.
/// Scans all levels for the best positive-quantity bid and ask (never trusts unsorted index 0).
pub fn decode_pmus_book_frame(ts_ns: i64, seq: u64, frame: &Value) -> Option<MarketEvent> {
    let md = frame.get("marketData").unwrap_or(frame);
    let bids = md.get("bids").and_then(|v| v.as_array())?;
    let asks = md.get("offers").or_else(|| md.get("asks")).and_then(|v| v.as_array())?;

    let mut best_bid_c = f64::NEG_INFINITY;
    let mut bid_qty = 0.0;
    for lvl in bids {
        let px_usd = json_f64(lvl.get("px").and_then(|p| p.get("value")).unwrap_or(lvl.get("price").unwrap_or(&Value::Null)))?;
        let qty = json_f64(lvl.get("qty").unwrap_or(lvl.get("size").unwrap_or(&Value::Null)))?;
        if qty > 0.0 {
            let px_c = if lvl.get("px").is_some() || px_usd < 1.0 { px_usd * 100.0 } else { px_usd };
            if px_c > best_bid_c {
                best_bid_c = px_c;
                bid_qty = qty;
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
            if px_c < best_ask_c {
                best_ask_c = px_c;
                ask_qty = qty;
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

/// Decode a Kalshi `orderbook_snapshot` WebSocket frame into `MarketEvent::KalshiBook`.
/// Supports both modern fixed-point dollar arrays (`yes_dollars_fp`/`no_dollars_fp`, `yes_dollars`/`no_dollars`)
/// and legacy cent arrays (`yes`/`no`). Filters out zero-quantity deleted levels.
pub fn decode_kalshi_book_frame(ts_ns: i64, frame: &Value) -> Option<MarketEvent> {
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
    Some(MarketEvent::KalshiBook { ts_ns, up_ask_c, down_ask_c, mid_up_c })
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

        let kalshi_frame = json!({
            "msg": {
                "yes": [[47, 50], [49, 80]],
                "no": [[48, 40], [50, 60]]
            }
        });
        let kev = decode_kalshi_book_frame(2_000, &kalshi_frame).expect("kalshi decode ok");
        match kev {
            MarketEvent::KalshiBook { up_ask_c, down_ask_c, mid_up_c, .. } => {
                assert!((up_ask_c - 50.0).abs() < 1e-9);
                assert!((down_ask_c - 51.0).abs() < 1e-9);
                assert!((mid_up_c - 49.5).abs() < 1e-9);
            }
            other => panic!("unexpected event: {other:?}"),
        }
    }
}
