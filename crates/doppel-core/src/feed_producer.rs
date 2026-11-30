//! Live & replay NDJSON market-data feed producer for `doppel-core-exec`.
//!
//! Tails a newline-delimited JSON stream containing PM US `marketData` frames, fair-value ticks
//! (`brti_fair_up`, `tte_s`), public trades, and feed-reset markers, translating them into
//! [`MarketEvent`] values for [`crate::runner::ExecutionCore`].

use std::fs::File;
use std::io::{BufRead, BufReader, Seek, SeekFrom};
use std::path::PathBuf;
use std::time::Duration;

use serde_json::Value;
use tokio::sync::mpsc;

use crate::auth_feeds::decode_pmus_book_frame;
use crate::fair_spine::SpineInput;
use crate::live_runtime::wall_ns;
use crate::runner::MarketEvent;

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
    let v: Value = serde_json::from_str(line.trim()).ok()?;
    let ts_ns = json_i64(v.get("ts_ns").or_else(|| v.get("received_ns"))).unwrap_or_else(wall_ns);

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
    tx: mpsc::Sender<MarketEvent>,
) -> tokio::task::JoinHandle<()> {
    tokio::spawn(async move {
        let mut seq = 0u64;
        let mut offset = 0u64;
        let mut buf = String::new();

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
                                    if let Some(ev) = decode_feed_line(&buf, &target_slug, &mut seq) {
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
}
