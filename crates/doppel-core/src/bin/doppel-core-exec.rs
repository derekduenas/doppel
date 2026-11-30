//! Runnable DOPPEL v4 Async Execution Plane binary (`doppel-core-exec`).
//!
//! Supports:
//! - `--self-test` : runs full end-to-end order-submit, malformed-reconcile rejection,
//!   and dual-venue `DELETE` kill-to-cancel verification.
//! - `--mode shadow` (default): `$0` risk live loop logging every encoded wire command to JSONL.
//! - `--mode live --armed`: explicit owner-armed live execution via `HttpVenueTransport`.

use std::env;
use std::path::PathBuf;
use std::process::ExitCode;

use doppel_core::engines::BookTop;
use doppel_core::fair_spine::{SpineInput, REBATE_CUTOFF_NS};
use doppel_core::live_runtime::{run_event_loop, wall_ns, HttpVenueTransport, RunMode, RuntimeConfig, ShadowJournalTransport};
use doppel_core::oms::RiskLatch;
use doppel_core::runner::{CoreAction, CoreConfig, ExecutionCore, MarketEvent};
use doppel_core::transport::{encode_wire_request, parse_reconcile_snapshot};
use doppel_core::venue_oms::{translate_action, ClientOrderIdGen, Venue};
use serde_json::json;
use tokio::sync::mpsc;

fn run_self_test() -> Result<(), String> {
    let t0 = REBATE_CUTOFF_NS - 10_000_000_000;
    let ticker = "btc-updown-5m-selftest";
    let mut core = ExecutionCore::new(CoreConfig::default(), t0);
    let mut id_gen = ClientOrderIdGen::new(0x42);

    let book = BookTop { best_bid_c: 48.0, best_ask_c: 50.0, bid_size: 100.0, ask_size: 100.0 };
    core.on_event(MarketEvent::PmusBook { ts_ns: t0 + 100, seq: 1, book });
    let action = core.on_event(MarketEvent::FairTick {
        ts_ns: t0 + 200,
        spine: SpineInput {
            brti_fair_up: 0.54,
            delta_meta_logit: 0.0,
            delta_kalshi_logit: 0.0,
            delta_perp_logit: 0.0,
            tte_s: 120.0,
            oracle_basis_abs_c: 0.0,
        },
    });
    let batch = translate_action(action, &mut id_gen);
    if batch.is_empty() {
        return Err("expected non-empty wire batch on favorable FairTick".into());
    }
    let has_order_post = (0..batch.len()).any(|i| {
        let req = encode_wire_request(ticker, batch.get(i).unwrap());
        req.method == "POST" && req.path == "/v1/orders"
    });
    if !has_order_post {
        return Err("expected POST /v1/orders in favorable FairTick batch".into());
    }

    // Verify 9 identical neutral maker ticks never breach the 100-contract exposure cap!
    let mut mk_core =
        ExecutionCore::new(CoreConfig { enable_predatory: false, enable_taker_b: false, enable_arb_c: false, ..CoreConfig::default() }, t0);
    let neutral_book = BookTop { best_bid_c: 49.0, best_ask_c: 51.0, bid_size: 100.0, ask_size: 100.0 };
    mk_core.on_event(MarketEvent::PmusBook { ts_ns: t0 + 100, seq: 1, book: neutral_book });
    for i in 0..9 {
        mk_core.on_event(MarketEvent::FairTick {
            ts_ns: t0 + 200 + i * 10,
            spine: SpineInput {
                brti_fair_up: 0.50,
                delta_meta_logit: 0.0,
                delta_kalshi_logit: 0.0,
                delta_perp_logit: 0.0,
                tte_s: 120.0,
                oracle_basis_abs_c: 0.0,
            },
        });
    }
    if mk_core.reserved_buy_qty > 100.0 || mk_core.reserved_sell_qty > 100.0 {
        return Err(format!("exposure reservation breached cap: buy={} sell={}", mk_core.reserved_buy_qty, mk_core.reserved_sell_qty));
    }

    if parse_reconcile_snapshot(Venue::Pmus, ticker, t0 + 500, &json!({}), &json!({"availableUsd": 100.0})).is_ok() {
        return Err("malformed reconciliation snapshot was accepted".into());
    }

    let snap = parse_reconcile_snapshot(
        Venue::Pmus,
        ticker,
        t0 + 1_000_000_000,
        &json!({"positions": [{"marketSlug": ticker, "netQuantity": 5.0}]}),
        &json!({"availableUsd": 0.0}),
    )
    .map_err(|e| format!("valid reconcile snapshot failed: {e}"))?;

    let kill_action = core.on_event(snap);
    if kill_action != (CoreAction::EmergencyKill { latch: RiskLatch::KilledPositionDrift }) {
        return Err(format!("expected EmergencyKill on drift, got {kill_action:?}"));
    }
    let kill_batch = translate_action(kill_action, &mut id_gen);
    if kill_batch.len() != 2 {
        return Err("expected 2 dual-venue cancel-all commands on kill".into());
    }
    let pmus_cancel = encode_wire_request(ticker, kill_batch.get(0).unwrap());
    let kalshi_cancel = encode_wire_request(ticker, kill_batch.get(1).unwrap());
    if pmus_cancel.method != "POST" || pmus_cancel.path != "/v1/orders/open/cancel" {
        return Err(format!("unexpected PMUS cancel wire request: {pmus_cancel:?}"));
    }
    if kalshi_cancel.method != "DELETE" || kalshi_cancel.path != "/trade-api/v2/portfolio/events/orders" {
        return Err(format!("unexpected Kalshi cancel wire request: {kalshi_cancel:?}"));
    }

    println!("doppel-core-exec self-test OK: order-submit, exposure-cap, malformed-reconcile-reject, kill-to-cancel verified");
    Ok(())
}

fn flag_value(args: &[String], name: &str) -> Option<String> {
    args.windows(2).find(|w| w[0] == name).map(|w| w[1].clone())
}

#[tokio::main]
async fn main() -> ExitCode {
    let args: Vec<String> = env::args().skip(1).collect();
    if args.iter().any(|a| a == "--self-test") {
        return match run_self_test() {
            Ok(()) => ExitCode::SUCCESS,
            Err(err) => {
                eprintln!("doppel-core-exec self-test FAILED: {err}");
                ExitCode::FAILURE
            }
        };
    }

    let mode_str = flag_value(&args, "--mode").unwrap_or_else(|| "shadow".to_string());
    let armed = args.iter().any(|a| a == "--armed");
    let mode = match mode_str.as_str() {
        "shadow" => RunMode::Shadow,
        "live" => {
            if !armed {
                eprintln!("REFUSED: --mode live requires explicit --armed owner authorization");
                return ExitCode::FAILURE;
            }
            RunMode::Live
        }
        other => {
            eprintln!("invalid --mode {other:?}; expected 'shadow' or 'live'");
            return ExitCode::FAILURE;
        }
    };

    let ticker = flag_value(&args, "--ticker").unwrap_or_else(|| "btc-updown-5m".to_string());
    let kill_file = flag_value(&args, "--kill-file").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("/var/lib/doppel-core/KILL"));
    let journal_path = flag_value(&args, "--journal").map(PathBuf::from);

    let mut cfg = RuntimeConfig::shadow_default(ticker, kill_file);
    cfg.mode = mode;
    cfg.journal_path = journal_path.clone();

    let (_tx, rx) = mpsc::channel::<MarketEvent>(1024);
    let start = wall_ns();
    eprintln!("doppel-core-exec starting (mode={:?}, ticker={}, kill_file={})", cfg.mode, cfg.market_ticker, cfg.kill_file.display());

    let halt = match mode {
        RunMode::Shadow => match ShadowJournalTransport::new(journal_path.as_ref()) {
            Ok(transport) => run_event_loop(cfg, &transport, rx, start).await,
            Err(err) => {
                eprintln!("failed to open shadow journal: {err}");
                return ExitCode::FAILURE;
            }
        },
        RunMode::Live => match HttpVenueTransport::new() {
            Ok(transport) => run_event_loop(cfg, &transport, rx, start).await,
            Err(err) => {
                eprintln!("failed to build HTTP transport: {err}");
                return ExitCode::FAILURE;
            }
        },
    };
    eprintln!("doppel-core-exec halted: {halt:?}");
    ExitCode::SUCCESS
}
