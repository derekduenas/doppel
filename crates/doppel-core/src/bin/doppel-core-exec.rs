//! Runnable DOPPEL v4 Execution Plane binary (`doppel-core-exec`).
//!
//! Wires `ExecutionCore` -> `venue_oms::translate_action` -> `transport::encode_wire_request`
//! and `transport::parse_reconcile_snapshot`, with a built-in `--self-test` mode that
//! verifies end-to-end order submission encoding, reconciliation rejection of malformed
//! snapshots, and kill-to-cancel dual-venue `DELETE` generation.

use std::env;
use std::path::PathBuf;
use std::process::ExitCode;
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use doppel_core::engines::BookTop;
use doppel_core::fair_spine::{SpineInput, REBATE_CUTOFF_NS};
use doppel_core::oms::RiskLatch;
use doppel_core::runner::{CoreAction, CoreConfig, ExecutionCore, MarketEvent};
use doppel_core::transport::{encode_wire_request, parse_reconcile_snapshot};
use doppel_core::venue_oms::{translate_action, ClientOrderIdGen, Venue};
use serde_json::json;

fn now_ns() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos() as i64).unwrap_or(0)
}

fn run_self_test() -> Result<(), String> {
    let t0 = REBATE_CUTOFF_NS - 10_000_000_000;
    let ticker = "btc-updown-5m-selftest";
    let mut core = ExecutionCore::new(CoreConfig::default(), t0);
    let mut id_gen = ClientOrderIdGen::new(0x42);

    // 1. Feed book + FairTick -> verify order submission wire encoding.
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
    let req = encode_wire_request(ticker, batch.get(0).unwrap());
    if req.method != "POST" || req.path != "/v1/orders" {
        return Err(format!("unexpected order wire request: {req:?}"));
    }

    // 2. Malformed reconciliation payload must fail (never masquerade as 0 position).
    if parse_reconcile_snapshot(Venue::Pmus, ticker, t0 + 500, &json!({}), &json!({"availableUsd": 100.0})).is_ok() {
        return Err("malformed reconciliation snapshot was accepted".into());
    }

    // 3. Position drift triggers EmergencyKill -> dual-venue DELETE cancel-all wire requests.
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
        return Err(format!("expected 2 dual-venue cancel-all commands on kill, got {}", kill_batch.len()));
    }
    let pmus_cancel = encode_wire_request(ticker, kill_batch.get(0).unwrap());
    let kalshi_cancel = encode_wire_request(ticker, kill_batch.get(1).unwrap());
    if pmus_cancel.method != "DELETE" || kalshi_cancel.method != "DELETE" {
        return Err("kill-to-cancel did not emit DELETE requests for both venues".into());
    }

    println!("doppel-core-exec self-test OK: order-submit, malformed-reconcile-reject, kill-to-cancel verified");
    Ok(())
}

fn main() -> ExitCode {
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

    let kill_file = args
        .windows(2)
        .find(|w| w[0] == "--kill-file")
        .map(|w| PathBuf::from(&w[1]))
        .unwrap_or_else(|| PathBuf::from("/var/lib/doppel-core/KILL"));

    eprintln!("doppel-core-exec armed in shadow/standby mode (kill_file={})", kill_file.display());
    let mut id_gen = ClientOrderIdGen::new(now_ns() as u64);
    loop {
        if kill_file.exists() {
            let kill_batch = translate_action(CoreAction::EmergencyKill { latch: RiskLatch::KilledReconcileTimeout }, &mut id_gen);
            for i in 0..kill_batch.len() {
                if let Some(cmd) = kill_batch.get(i) {
                    let req = encode_wire_request("*", cmd);
                    eprintln!("KILL_LATCH_DETECTED -> {} {}", req.method, req.path);
                }
            }
            return ExitCode::SUCCESS;
        }
        thread::sleep(Duration::from_millis(250));
    }
}
