//! `doppel-core-exec`: runs one execution core for one PM US window.
//!
//!     doppel-core-exec --self-test
//!     doppel-core-exec [--mode shadow] --slug SLUG [--feed-jsonl FILE] [--replay-once]
//!                      [--enable-maker] [--maker-min-edge-c C] [--maker-size Q] [--maker-skew-c S]
//!                      [--max-inventory Q] [--kalshi-ticker T] [--journal FILE] [--kill-file FILE]
//!     doppel-core-exec --mode live --arming RECEIPT --pmus-signer-sock SOCK ...  (`--features live`)
//!
//! Shadow (the default and the only mode of a default build) journals every request it would send and
//! sends nothing. All revenue engines are OFF by default and must be explicitly enabled via CLI flags.
//!
//! Live mode requires all of: a `--features live` build; a riskd arming receipt (JSON) signed by the
//! owner's Ed25519 key, whose public half is at `/etc/doppel/riskd/owner-arming.pub` (64 hex chars) and
//! whose signature is `RECEIPT.sig` (128 hex chars over the receipt's exact bytes); an unexpired
//! `not_after_ns`; and a host-isolated PM US order signer Unix socket (`--pmus-signer-sock`).
//!
//! Exit codes: 0 stopped with nothing resting; 2 refused (usage, arming, build); 10 halted and every
//! venue confirmed nothing rests; 11 halted WITHOUT confirmation: an operator must check the venues.

use std::env;
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;

use doppel_core::engines::BookTop;
use doppel_core::fair_spine::{SpineInput, REBATE_CUTOFF_NS};
use doppel_core::feed_producer::spawn_jsonl_feed_tailer;
use doppel_core::live_runtime::{run_event_loop, wall_ns, HaltReason, RunMode, RuntimeConfig, ShadowJournalTransport};
use doppel_core::runner::{CoreAction, CoreConfig, ExecutionCore, MarketEvent};
use doppel_core::transport::encode_wire_request;
use doppel_core::venue_oms::{translate_action, ClientOrderIdGen, Venue, VenueWireCommand, WireCtx};
use tokio::sync::mpsc;

fn self_test() -> Result<(), String> {
    let t0 = REBATE_CUTOFF_NS - 10_000_000_000;
    let ctx = WireCtx { pmus_slug: "btc-updown-5m-selftest".into(), kalshi_ticker: None, inv_up: 0.0, quote_ttl_s: 20 };
    let default = ExecutionCore::new(CoreConfig::default(), t0);
    if default.config().enable_taker || default.config().enable_maker || default.config().enable_tactics || default.config().enable_pair {
        return Err("an engine is enabled by default".into());
    }
    let mut core = ExecutionCore::new(CoreConfig { enable_maker: true, ..CoreConfig::default() }, t0);
    core.on_event(MarketEvent::PmusBook {
        ts_ns: t0 + 1,
        seq: 1,
        book: BookTop { best_bid_c: 48.0, best_ask_c: 52.0, bid_size: 100.0, ask_size: 100.0 },
    });
    let spine = SpineInput {
        brti_fair_up: 0.5,
        delta_meta_logit: 0.0,
        delta_kalshi_logit: 0.0,
        delta_perp_logit: 0.0,
        tte_s: 120.0,
        oracle_basis_abs_c: 0.0,
    };
    let act = core.on_event(MarketEvent::FairTick { ts_ns: t0 + 2, spine });
    let mut ids = ClientOrderIdGen::new(0x42);
    let reqs: Vec<_> = translate_action(act, &mut ids, &ctx).iter().filter_map(|c| encode_wire_request(c, &ctx, t0)).collect();
    if !reqs.iter().any(|r| r.method == "POST" && r.path == "/v1/orders" && r.body["participateDontInitiate"] == true) {
        return Err(format!("expected a post-only PM US quote, got {act:?}"));
    }
    let kill = translate_action(CoreAction::EmergencyKill { latch: doppel_core::oms::RiskLatch::KilledOperator }, &mut ids, &ctx);
    if !kill.iter().any(|c| c == VenueWireCommand::CancelAll { venue: Venue::Pmus }) {
        return Err("kill does not cancel PM US".into());
    }
    if cfg!(feature = "live") {
        println!("note: this build includes the live transport (arming still required)");
    }
    println!("doppel-core-exec self-test OK: engines off by default, post-only quote, kill cancels");
    Ok(())
}

fn flag(args: &[String], name: &str) -> Option<String> {
    args.windows(2).find(|w| w[0] == name).map(|w| w[1].clone())
}

fn flag_f64(args: &[String], name: &str) -> Result<Option<f64>, String> {
    let Some(raw) = flag(args, name) else {
        return Ok(None);
    };
    let val: f64 = raw.parse().map_err(|_| format!("invalid float for {name}: {raw:?}"))?;
    if !val.is_finite() || val < 0.0 {
        return Err(format!("{name} must be finite and non-negative, got {raw:?}"));
    }
    Ok(Some(val))
}

#[cfg(feature = "live")]
fn verify_arming(path: &str, venues: &[Venue]) -> Result<(), String> {
    use ed25519_dalek::{Signature, Verifier, VerifyingKey};
    const PUB: &str = "/etc/doppel/riskd/owner-arming.pub";
    let pk_hex = std::fs::read_to_string(PUB).map_err(|_| format!("no owner arming key at {PUB}"))?;
    let pk: [u8; 32] = hex::decode(pk_hex.trim()).map_err(|_| "bad key hex")?.try_into().map_err(|_| "key must be 32 bytes")?;
    let key = VerifyingKey::from_bytes(&pk).map_err(|_| "invalid key")?;
    let receipt = std::fs::read(path).map_err(|_| "cannot read arming receipt")?;
    let sig_hex = std::fs::read_to_string(format!("{path}.sig")).map_err(|_| "no arming signature")?;
    let sig: [u8; 64] =
        hex::decode(sig_hex.trim()).map_err(|_| "bad signature hex")?.try_into().map_err(|_| "signature must be 64 bytes")?;
    key.verify(&receipt, &Signature::from_bytes(&sig)).map_err(|_| "arming signature does not verify")?;
    let doc: serde_json::Value = serde_json::from_slice(&receipt).map_err(|_| "receipt is not JSON")?;
    if doc["schema"] != "doppel.riskd-arming/v1" {
        return Err("wrong receipt schema".into());
    }
    if doc["not_after_ns"].as_i64().unwrap_or(0) <= wall_ns() {
        return Err("arming receipt expired".into());
    }
    let armed: Vec<&str> = doc["venues"].as_array().map(|a| a.iter().filter_map(|v| v.as_str()).collect()).unwrap_or_default();
    for v in venues {
        let name = if *v == Venue::Pmus { "pmus" } else { "kalshi" };
        if !armed.contains(&name) {
            return Err(format!("receipt does not arm {name}"));
        }
    }
    Ok(())
}

fn exit_for(h: &HaltReason) -> ExitCode {
    match h {
        HaltReason::ChannelClosed => ExitCode::SUCCESS,
        HaltReason::Killed { outcome, .. } if outcome.confirmed => ExitCode::from(10),
        HaltReason::Killed { .. } => ExitCode::from(11),
    }
}

#[tokio::main]
async fn main() -> ExitCode {
    let args: Vec<String> = env::args().skip(1).collect();
    if args.iter().any(|a| a == "--self-test") {
        return match self_test() {
            Ok(()) => ExitCode::SUCCESS,
            Err(e) => {
                eprintln!("self-test FAILED: {e}");
                ExitCode::from(2)
            }
        };
    }
    let mode = match flag(&args, "--mode").as_deref().unwrap_or("shadow") {
        "shadow" => RunMode::Shadow,
        "live" => RunMode::Live,
        other => {
            eprintln!("invalid --mode {other:?}");
            return ExitCode::from(2);
        }
    };
    let Some(slug) = flag(&args, "--slug") else {
        eprintln!("--slug is required");
        return ExitCode::from(2);
    };
    let kill_file = flag(&args, "--kill-file").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("/var/lib/doppel-core/KILL"));
    let mut cfg = RuntimeConfig::shadow_default(slug.clone(), kill_file);
    cfg.mode = mode;
    cfg.ctx.kalshi_ticker = flag(&args, "--kalshi-ticker");
    cfg.journal_path = flag(&args, "--journal").map(PathBuf::from);
    if args.iter().any(|a| a == "--enable-maker") {
        cfg.core.enable_maker = true;
    }
    match flag_f64(&args, "--maker-min-edge-c") {
        Ok(Some(v)) => cfg.core.maker.min_edge_c = v,
        Ok(None) => {}
        Err(e) => {
            eprintln!("refused: {e}");
            return ExitCode::from(2);
        }
    }
    match flag_f64(&args, "--maker-size") {
        Ok(Some(v)) => cfg.core.maker.quote_size = v,
        Ok(None) => {}
        Err(e) => {
            eprintln!("refused: {e}");
            return ExitCode::from(2);
        }
    }
    match flag_f64(&args, "--maker-skew-c") {
        Ok(Some(v)) => cfg.core.maker.inv_skew_c_per_qty = v,
        Ok(None) => {}
        Err(e) => {
            eprintln!("refused: {e}");
            return ExitCode::from(2);
        }
    }
    match flag_f64(&args, "--max-inventory") {
        Ok(Some(v)) => cfg.core.maker.max_inventory = v,
        Ok(None) => {}
        Err(e) => {
            eprintln!("refused: {e}");
            return ExitCode::from(2);
        }
    }
    let (tx, rx) = mpsc::channel::<MarketEvent>(1024);
    let _feed_handle = if let Some(feed_path) = flag(&args, "--feed-jsonl").map(PathBuf::from) {
        let follow = !args.iter().any(|a| a == "--replay-once");
        Some(spawn_jsonl_feed_tailer(feed_path, slug, follow, Duration::from_millis(25), tx))
    } else {
        // Keep sender alive so channel stays open until kill-file or signal.
        Some(tokio::spawn(async move {
            let _keep_open = tx;
            std::future::pending::<()>().await;
        }))
    };
    let halt = match mode {
        RunMode::Shadow => match ShadowJournalTransport::new(cfg.journal_path.as_ref()) {
            Ok(t) => run_event_loop(cfg, &t, rx, wall_ns()).await,
            Err(e) => {
                eprintln!("cannot open shadow journal: {e}");
                return ExitCode::from(2);
            }
        },
        RunMode::Live => {
            #[cfg(not(feature = "live"))]
            {
                eprintln!("refused: this build has no live transport (it was built without --features live)");
                return ExitCode::from(2);
            }
            #[cfg(feature = "live")]
            {
                let mut venues = vec![Venue::Pmus];
                if cfg.ctx.kalshi_ticker.is_some() {
                    venues.push(Venue::Kalshi);
                }
                let Some(receipt) = flag(&args, "--arming") else {
                    eprintln!("refused: live mode needs --arming RECEIPT signed by the owner");
                    return ExitCode::from(2);
                };
                if let Err(e) = verify_arming(&receipt, &venues) {
                    eprintln!("refused: {e}");
                    return ExitCode::from(2);
                }
                let pmus_signer_sock = flag(&args, "--pmus-signer-sock").map(PathBuf::from);
                match doppel_core::live_runtime::http::HttpVenueTransport::new(&venues, None, pmus_signer_sock) {
                    Ok(t) => run_event_loop(cfg, &t, rx, wall_ns()).await,
                    Err(e) => {
                        eprintln!("{e}");
                        return ExitCode::from(2);
                    }
                }
            }
        }
    };
    eprintln!("doppel-core-exec halted: {halt:?}");
    exit_for(&halt)
}
