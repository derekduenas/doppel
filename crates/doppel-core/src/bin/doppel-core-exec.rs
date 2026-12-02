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
use doppel_core::feed_producer::{spawn_jsonl_feed_tailer, SpotImpulseConfig};
use doppel_core::live_runtime::{run_event_loop, wall_ns, HaltReason, RunMode, RuntimeConfig, ShadowJournalTransport};
use doppel_core::runner::{CoreAction, CoreConfig, ExecutionCore, MarketEvent};
use doppel_core::transport::encode_wire_request;
use doppel_core::venue_oms::{translate_action, ClientOrderIdGen, Venue, VenueWireCommand, WireCtx};
use tokio::sync::mpsc;

fn self_test() -> Result<(), String> {
    let t0 = REBATE_CUTOFF_NS - 10_000_000_000;
    let ctx = WireCtx {
        primary_venue: Venue::Pmus,
        pmus_slug: "btc-updown-5m-selftest".into(),
        kalshi_ticker: None,
        inv_up: 0.0,
        quote_ttl_s: 20,
    };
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

fn flag_i64(args: &[String], name: &str) -> Result<Option<i64>, String> {
    let Some(raw) = flag(args, name) else {
        return Ok(None);
    };
    let val: i64 = raw.parse().map_err(|_| format!("invalid integer for {name}: {raw:?}"))?;
    if val <= 0 {
        return Err(format!("{name} must be positive, got {raw:?}"));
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
    let primary_venue = match flag(&args, "--venue").as_deref().unwrap_or("pmus") {
        "pmus" => Venue::Pmus,
        "kalshi" => Venue::Kalshi,
        other => {
            eprintln!("invalid --venue {other:?}");
            return ExitCode::from(2);
        }
    };
    let kalshi_ticker = flag(&args, "--kalshi-ticker");
    let slug = match (flag(&args, "--slug"), primary_venue, &kalshi_ticker) {
        (Some(s), _, _) => s,
        (None, Venue::Kalshi, Some(t)) => t.clone(),
        _ => {
            eprintln!("--slug is required (or pass --venue kalshi --kalshi-ticker TICKER)");
            return ExitCode::from(2);
        }
    };
    let kill_file = flag(&args, "--kill-file").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("/var/lib/doppel-core/KILL"));
    let mut cfg = RuntimeConfig::shadow_default(slug.clone(), kill_file);
    cfg.mode = mode;
    cfg.ctx.primary_venue = primary_venue;
    cfg.ctx.kalshi_ticker = kalshi_ticker;
    cfg.core.primary_venue = primary_venue;
    if primary_venue == Venue::Kalshi {
        cfg.core.taker.use_kalshi_fees = true;
        cfg.core.theta_sweep.use_kalshi_fees = true;
    }
    cfg.journal_path = flag(&args, "--journal").map(PathBuf::from);
    cfg.shock_lock_file = flag(&args, "--shock-lock-file").map(PathBuf::from);
    if args.iter().any(|a| a == "--enable-maker") {
        cfg.core.enable_maker = true;
    }
    if args.iter().any(|a| a == "--enable-taker") {
        cfg.core.enable_taker = true;
    }
    if args.iter().any(|a| a == "--enable-theta-sweep") {
        cfg.core.enable_theta_sweep = true;
    }
    if args.iter().any(|a| a == "--enable-edge-conv-exit") {
        cfg.core.enable_edge_conv_exit = true;
    }
    if args.iter().any(|a| a == "--enable-endgame-hold") {
        cfg.core.enable_endgame_hold = true;
    }
    if args.iter().any(|a| a == "--allow-positive-cash-inflow") {
        cfg.core.allow_positive_cash_inflow = true;
    }
    match flag_i64(&args, "--reconcile-interval-ms") {
        Ok(Some(ms)) => cfg.reconcile_interval = Duration::from_millis(ms as u64),
        Ok(None) => {}
        Err(e) => {
            eprintln!("refused: {e}");
            return ExitCode::from(2);
        }
    }
    match flag_i64(&args, "--reconcile-timeout-ms") {
        Ok(Some(ms)) => cfg.core.reconcile_timeout_ns = ms * 1_000_000,
        Ok(None) => {}
        Err(e) => {
            eprintln!("refused: {e}");
            return ExitCode::from(2);
        }
    }
    match flag_i64(&args, "--taker-exit-after-ms") {
        Ok(Some(ms)) => cfg.core.taker_exit_after_ns = ms * 1_000_000,
        Ok(None) => {}
        Err(e) => {
            eprintln!("refused: {e}");
            return ExitCode::from(2);
        }
    }
    match flag_i64(&args, "--taker-cooldown-ms") {
        Ok(Some(ms)) => cfg.core.taker_cooldown_ns = ms * 1_000_000,
        Ok(None) => {}
        Err(e) => {
            eprintln!("refused: {e}");
            return ExitCode::from(2);
        }
    }
    match flag_i64(&args, "--shock-lock-cooldown-ms") {
        Ok(Some(ms)) => cfg.core.shock_lock_cooldown_ns = ms * 1_000_000,
        Ok(None) => {}
        Err(e) => {
            eprintln!("refused: {e}");
            return ExitCode::from(2);
        }
    }
    match flag_i64(&args, "--max-run-ms") {
        Ok(Some(ms)) => cfg.max_run = Some(Duration::from_millis(ms as u64)),
        Ok(None) => {}
        Err(e) => {
            eprintln!("refused: {e}");
            return ExitCode::from(2);
        }
    }
    for (name, dst) in [
        ("--maker-min-edge-c", &mut cfg.core.maker.min_edge_c),
        ("--maker-size", &mut cfg.core.maker.quote_size),
        ("--maker-skew-c", &mut cfg.core.maker.inv_skew_c_per_qty),
        ("--max-inventory", &mut cfg.core.maker.max_inventory),
        ("--taker-adverse-buffer-c", &mut cfg.core.taker.adverse_buffer_c),
        ("--taker-max-qty", &mut cfg.core.taker.max_qty),
        ("--taker-max-inventory", &mut cfg.core.taker.max_inventory),
        ("--taker-min-entry-c", &mut cfg.core.taker.min_entry_c),
        ("--taker-max-entry-c", &mut cfg.core.taker.max_entry_c),
        ("--taker-slippage-c", &mut cfg.core.taker.slippage_c),
        ("--taker-max-spread-c", &mut cfg.core.taker.max_spread_c),
        ("--taker-min-unpriced-impulse-c", &mut cfg.core.taker.min_unpriced_impulse_c),
        ("--theta-min-entry-c", &mut cfg.core.theta_sweep.min_entry_c),
        ("--theta-max-entry-c", &mut cfg.core.theta_sweep.max_entry_c),
        ("--theta-min-edge-c", &mut cfg.core.theta_sweep.min_net_edge_post31_c),
        ("--theta-max-spread-c", &mut cfg.core.theta_sweep.max_spread_c),
        ("--theta-max-slip-c", &mut cfg.core.theta_sweep.max_slip_c),
        ("--max-cash-drift-usd", &mut cfg.core.max_cash_drift_usd),
    ] {
        match flag_f64(&args, name) {
            Ok(Some(v)) => *dst = v,
            Ok(None) => {}
            Err(e) => {
                eprintln!("refused: {e}");
                return ExitCode::from(2);
            }
        }
    }
    let spot_cfg = match (flag_f64(&args, "--window-open-usd"), flag_i64(&args, "--window-end-s")) {
        (Ok(Some(open_usd)), Ok(Some(end_s))) => {
            let lb_ms = match flag_i64(&args, "--spot-lb-ms") {
                Ok(v) => v.unwrap_or(500),
                Err(e) => {
                    eprintln!("refused: {e}");
                    return ExitCode::from(2);
                }
            };
            cfg.core.spot_lookback_ns = lb_ms * 1_000_000;
            let thresh_usd = match flag_f64(&args, "--spot-thresh-usd") {
                Ok(v) => v.unwrap_or(25.0),
                Err(e) => {
                    eprintln!("refused: {e}");
                    return ExitCode::from(2);
                }
            };
            let sigma_bps = match flag_f64(&args, "--sigma-bps") {
                Ok(v) => v.unwrap_or(2.5),
                Err(e) => {
                    eprintln!("refused: {e}");
                    return ExitCode::from(2);
                }
            };
            let cooldown_ms = match flag_i64(&args, "--spot-cooldown-ms") {
                Ok(v) => v.unwrap_or(15_000),
                Err(e) => {
                    eprintln!("refused: {e}");
                    return ExitCode::from(2);
                }
            };
            let max_tte_s = match flag_f64(&args, "--spot-max-tte-s") {
                Ok(v) => v.unwrap_or(290.0),
                Err(e) => {
                    eprintln!("refused: {e}");
                    return ExitCode::from(2);
                }
            };
            let min_thresh_bps = match flag_f64(&args, "--spot-min-thresh-bps") {
                Ok(v) => v.unwrap_or(0.0),
                Err(e) => {
                    eprintln!("refused: {e}");
                    return ExitCode::from(2);
                }
            };
            let sigma_mult = match flag_f64(&args, "--spot-sigma-mult") {
                Ok(v) => v.unwrap_or(0.0),
                Err(e) => {
                    eprintln!("refused: {e}");
                    return ExitCode::from(2);
                }
            };
            let impulse_delay_ms = match flag_i64(&args, "--spot-impulse-delay-ms") {
                Ok(v) => v.unwrap_or(0),
                Err(e) => {
                    eprintln!("refused: {e}");
                    return ExitCode::from(2);
                }
            };
            let theta_max_tte_s = match flag_f64(&args, "--theta-max-tte-s") {
                Ok(v) => v.unwrap_or(0.0),
                Err(e) => {
                    eprintln!("refused: {e}");
                    return ExitCode::from(2);
                }
            };
            let theta_min_dist_bps = match flag_f64(&args, "--theta-min-dist-bps") {
                Ok(v) => v.unwrap_or(3.0),
                Err(e) => {
                    eprintln!("refused: {e}");
                    return ExitCode::from(2);
                }
            };
            let theta_sigma_scale = match flag_f64(&args, "--theta-sigma-scale") {
                Ok(Some(v)) if v > 0.0 => v,
                Ok(None) => 1.0,
                Ok(Some(v)) => {
                    eprintln!("refused: --theta-sigma-scale must be positive, got {v}");
                    return ExitCode::from(2);
                }
                Err(e) => {
                    eprintln!("refused: {e}");
                    return ExitCode::from(2);
                }
            };
            let brti_bias_bps = match flag_f64(&args, "--brti-bias-bps") {
                Ok(v) => v.unwrap_or(0.0),
                Err(e) => {
                    eprintln!("refused: {e}");
                    return ExitCode::from(2);
                }
            };
            if flag(&args, "--taker-min-entry-c").is_none() {
                cfg.core.taker.min_entry_c = 20.0;
            }
            if flag(&args, "--taker-max-entry-c").is_none() {
                cfg.core.taker.max_entry_c = 80.0;
            }
            Some(SpotImpulseConfig {
                product_id: flag(&args, "--spot-product").unwrap_or_else(|| "BTC-USD".into()),
                lookback_ns: lb_ms * 1_000_000,
                thresh_usd,
                cooldown_ns: cooldown_ms * 1_000_000,
                window_open_usd: open_usd,
                window_end_s: end_s,
                sigma_per_sqrt_s: sigma_bps / 10_000.0,
                max_tte_s,
                min_thresh_bps,
                sigma_mult,
                emit_fair_updates: cfg.core.enable_edge_conv_exit,
                require_trend_align: args.iter().any(|a| a == "--spot-trend-align"),
                impulse_delay_ns: impulse_delay_ms * 1_000_000,
                enable_binance_lead: args.iter().any(|a| a == "--enable-binance-lead"),
                theta_max_tte_s,
                theta_min_dist_bps,
                theta_sigma_scale,
                kalshi_twap_mode: args.iter().any(|a| a == "--kalshi-twap-mode"),
                dip_hunter_only: args.iter().any(|a| a == "--kalshi-dip-hunter"),
                perp_only_trigger: args.iter().any(|a| a == "--perp-only-trigger"),
                brti_bias_bps,
                enable_synthetic_l2_brti: args.iter().any(|a| a == "--enable-synthetic-l2-brti"),
            })
        }
        (Ok(None), Ok(None)) => None,
        (Err(e), _) | (_, Err(e)) => {
            eprintln!("refused: {e}");
            return ExitCode::from(2);
        }
        _ => {
            eprintln!("refused: --window-open-usd and --window-end-s must be supplied together");
            return ExitCode::from(2);
        }
    };
    #[cfg_attr(not(feature = "live"), allow(unused_variables))]
    let kalshi_signer_sock = flag(&args, "--kalshi-signer-sock").map(PathBuf::from);
    #[cfg_attr(not(feature = "live"), allow(unused_variables))]
    let kalshi_cred_file = flag(&args, "--kalshi-cred-file").map(PathBuf::from).or_else(|| {
        std::env::var_os("CREDENTIALS_DIRECTORY").map(|d| PathBuf::from(d).join("kalshi-profile.json")).filter(|p| p.is_file())
    });

    let (tx, rx) = mpsc::channel::<MarketEvent>(1024);
    let mut _feed_handles: Vec<tokio::task::JoinHandle<()>> = Vec::new();
    if args.iter().any(|a| a == "--live-ws") {
        #[cfg(not(feature = "live"))]
        {
            eprintln!("refused: --live-ws requires building with --features live");
            return ExitCode::from(2);
        }
        #[cfg(feature = "live")]
        {
            if primary_venue == Venue::Kalshi {
                let Some(ref k_ticker) = cfg.ctx.kalshi_ticker else {
                    eprintln!("refused: --venue kalshi --live-ws requires --kalshi-ticker");
                    return ExitCode::from(2);
                };
                let auth = if let Some(ref sock) = kalshi_signer_sock {
                    doppel_core::feed_producer::live_ws::KalshiAuthSource::SignerSock(sock.clone())
                } else if let Some(ref cred_p) = kalshi_cred_file {
                    doppel_core::feed_producer::live_ws::KalshiAuthSource::CredFile(cred_p.clone())
                } else {
                    eprintln!(
                        "refused: Kalshi --live-ws requires --kalshi-signer-sock, --kalshi-cred-file, or kalshi-profile.json credential"
                    );
                    return ExitCode::from(2);
                };
                _feed_handles.push(doppel_core::feed_producer::live_ws::spawn_kalshi_ws_producer(
                    k_ticker.clone(),
                    auth.clone(),
                    tx.clone(),
                ));
                if let Some(sc) = spot_cfg.clone() {
                    _feed_handles.push(doppel_core::feed_producer::live_ws::spawn_coinbase_ws_producer_with_brti(
                        sc,
                        Some(auth),
                        tx.clone(),
                    ));
                }
            } else {
                let mkt_sock = flag(&args, "--pmus-market-signer-sock")
                    .unwrap_or_else(|| doppel_core::feed_producer::live_ws::DEFAULT_MARKET_SIGNER_SOCK.into());
                _feed_handles.push(doppel_core::feed_producer::live_ws::spawn_pmus_ws_producer(slug.clone(), mkt_sock, tx.clone()));
                if let Some(sc) = spot_cfg.clone() {
                    _feed_handles.push(doppel_core::feed_producer::live_ws::spawn_coinbase_ws_producer(sc, tx.clone()));
                }
            }
        }
    } else if let Some(feed_path) = flag(&args, "--feed-jsonl").map(PathBuf::from) {
        let follow = !args.iter().any(|a| a == "--replay-once");
        _feed_handles.push(spawn_jsonl_feed_tailer(feed_path, slug, follow, Duration::from_millis(25), spot_cfg, tx));
    } else {
        // Keep sender alive so channel stays open until kill-file or signal.
        _feed_handles.push(tokio::spawn(async move {
            let _keep_open = tx;
            std::future::pending::<()>().await;
        }));
    }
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
                let venues = cfg.venues();
                let Some(receipt) = flag(&args, "--arming") else {
                    eprintln!("refused: live mode needs --arming RECEIPT signed by the owner");
                    return ExitCode::from(2);
                };
                if let Err(e) = verify_arming(&receipt, &venues) {
                    eprintln!("refused: {e}");
                    return ExitCode::from(2);
                }
                let pmus_signer_sock = flag(&args, "--pmus-signer-sock").map(PathBuf::from);
                let kalshi_cred = if venues.contains(&Venue::Kalshi) && kalshi_signer_sock.is_none() {
                    let Some(ref p) = kalshi_cred_file else {
                        eprintln!("refused: Kalshi live mode needs --kalshi-signer-sock or --kalshi-cred-file");
                        return ExitCode::from(2);
                    };
                    match doppel_core::auth_feeds::signing::load_kalshi_credential_file(p) {
                        Ok(c) => Some(c),
                        Err(e) => {
                            eprintln!("refused: {e}");
                            return ExitCode::from(2);
                        }
                    }
                } else {
                    None
                };
                match doppel_core::live_runtime::http::HttpVenueTransport::new_with_signers(
                    &venues,
                    kalshi_cred,
                    kalshi_signer_sock,
                    pmus_signer_sock,
                    cfg.journal_path.as_ref(),
                ) {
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
