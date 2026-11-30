//! Async Tokio Live & Shadow Execution Runtime for `doppel-core-exec`.
//!
//! Runs the exact same sub-microsecond [`ExecutionCore`] state machine in either:
//! - [`RunMode::Shadow`] (`$0` risk): appends every encoded [`HttpWireRequest`] to a
//!   JSONL paper journal without transmitting live exchange orders.
//! - [`RunMode::Live`]: dispatches signed HTTP requests over persistent `reqwest` keep-alive
//!   connections, polls 5-second venue reconciliation snapshots, schedules exchange
//!   Dead-Man's Switch heartbeats, and executes dual-venue `DELETE` kill-to-cancel on any
//!   `KILL` file, reconciliation drift, or malformed snapshot timeout.

use std::fs::OpenOptions;
use std::future::Future;
use std::io::Write;
use std::path::PathBuf;
use std::pin::Pin;
use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{json, Value};
use tokio::sync::mpsc;

use crate::oms::RiskLatch;
use crate::runner::{CoreAction, CoreConfig, ExecutionCore, MarketEvent};
use crate::transport::{encode_wire_request, parse_reconcile_snapshot, HttpWireRequest, KALSHI_REST_BASE, PMUS_REST_BASE};
use crate::venue_oms::{translate_action, ClientOrderIdGen, DeadMansSwitch, Venue};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum RunMode {
    Shadow,
    Live,
}

#[derive(Clone, Debug)]
pub struct RuntimeConfig {
    pub mode: RunMode,
    pub market_ticker: String,
    pub kill_file: PathBuf,
    pub journal_path: Option<PathBuf>,
    pub reconcile_interval: Duration,
    pub kill_poll_interval: Duration,
    pub dms_interval_ns: i64,
    pub dms_ttl_ms: u64,
    pub core: CoreConfig,
}

impl RuntimeConfig {
    pub fn shadow_default(market_ticker: impl Into<String>, kill_file: PathBuf) -> Self {
        Self {
            mode: RunMode::Shadow,
            market_ticker: market_ticker.into(),
            kill_file,
            journal_path: None,
            reconcile_interval: Duration::from_secs(2),
            kill_poll_interval: Duration::from_millis(250),
            dms_interval_ns: 2_000_000_000,
            dms_ttl_ms: 5_000,
            core: CoreConfig::default(),
        }
    }
}

pub type BoxFuture<'a, T> = Pin<Box<dyn Future<Output = T> + Send + 'a>>;

/// Pluggable async venue transport (real HTTP in production, JSONL recorder in Shadow, mock in tests).
pub trait WireTransport: Send + Sync {
    fn send_request<'a>(&'a self, req: &'a HttpWireRequest) -> BoxFuture<'a, Result<Value, String>>;
    fn fetch_reconcile<'a>(&'a self, venue: Venue, ticker: &'a str) -> BoxFuture<'a, Result<(Value, Value), String>>;
}

/// Shadow `$0` transport: records every wire request to JSONL and never sends live orders.
pub struct ShadowJournalTransport {
    journal: Mutex<Option<std::fs::File>>,
}

impl ShadowJournalTransport {
    pub fn new(journal_path: Option<&PathBuf>) -> Result<Self, String> {
        let file = match journal_path {
            Some(path) => {
                if let Some(parent) = path.parent() {
                    std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
                }
                Some(OpenOptions::new().create(true).append(true).open(path).map_err(|e| e.to_string())?)
            }
            None => None,
        };
        Ok(Self { journal: Mutex::new(file) })
    }
}

impl WireTransport for ShadowJournalTransport {
    fn send_request<'a>(&'a self, req: &'a HttpWireRequest) -> BoxFuture<'a, Result<Value, String>> {
        Box::pin(async move {
            let entry = json!({
                "mode": "shadow",
                "ts_ns": wall_ns(),
                "venue": format!("{:?}", req.venue),
                "method": req.method,
                "path": req.path,
                "body": req.body,
            });
            if let Ok(mut guard) = self.journal.lock() {
                if let Some(ref mut f) = *guard {
                    let line = serde_json::to_string(&entry).map_err(|e| e.to_string())?;
                    writeln!(f, "{line}").map_err(|e| e.to_string())?;
                    f.flush().map_err(|e| e.to_string())?;
                }
            }
            Ok(json!({"shadow_recorded": true}))
        })
    }

    fn fetch_reconcile<'a>(&'a self, venue: Venue, ticker: &'a str) -> BoxFuture<'a, Result<(Value, Value), String>> {
        let ticker = ticker.to_string();
        Box::pin(async move {
            match venue {
                Venue::Pmus => Ok((json!({"positions": [{"marketSlug": ticker, "netQuantity": 0.0}]}), json!({"availableUsd": 0.0}))),
                Venue::Kalshi => Ok((json!({"market_positions": [{"ticker": ticker, "position": 0.0}]}), json!({"balance": 0.0}))),
            }
        })
    }
}

/// Real keep-alive `reqwest` HTTP transport for PM US & Kalshi live execution with live signing.
pub struct HttpVenueTransport {
    client: reqwest::Client,
    pmus_base: String,
    kalshi_base: String,
    pmus_signer_sock: Option<String>,
    kalshi_cred: Option<doppel_tape::kalshi::Credential>,
}

impl HttpVenueTransport {
    pub fn new() -> Result<Self, String> {
        Self::with_auth(None, None)
    }

    pub fn with_auth(pmus_signer_sock: Option<String>, kalshi_cred: Option<doppel_tape::kalshi::Credential>) -> Result<Self, String> {
        let client = reqwest::Client::builder()
            .pool_idle_timeout(Duration::from_secs(30))
            .timeout(Duration::from_secs(3))
            .user_agent("doppel-core-exec/0.1")
            .build()
            .map_err(|e| e.to_string())?;
        Ok(Self { client, pmus_base: PMUS_REST_BASE.to_string(), kalshi_base: KALSHI_REST_BASE.to_string(), pmus_signer_sock, kalshi_cred })
    }

    fn base_for(&self, venue: Venue) -> &str {
        match venue {
            Venue::Pmus => &self.pmus_base,
            Venue::Kalshi => &self.kalshi_base,
        }
    }
}

impl WireTransport for HttpVenueTransport {
    fn send_request<'a>(&'a self, req: &'a HttpWireRequest) -> BoxFuture<'a, Result<Value, String>> {
        Box::pin(async move {
            let url = format!("{}{}", self.base_for(req.venue), req.path);
            let mut builder = match req.method {
                "POST" => self.client.post(&url).body(req.body.to_string()),
                "DELETE" => self.client.delete(&url).body(req.body.to_string()),
                "GET" => self.client.get(&url),
                other => return Err(format!("unsupported HTTP method: {other}")),
            };
            builder = builder.header("Content-Type", "application/json");
            match req.venue {
                Venue::Pmus => {
                    if let Some(ref sock) = self.pmus_signer_sock {
                        let hdrs = crate::auth_feeds::fetch_pmus_http_headers(sock, Duration::from_millis(500)).await?;
                        for (k, v) in hdrs {
                            builder = builder.header(k, v);
                        }
                    }
                }
                Venue::Kalshi => {
                    if let Some(ref cred) = self.kalshi_cred {
                        for (k, v) in crate::auth_feeds::sign_kalshi_http_headers(cred, req.method, &req.path) {
                            builder = builder.header(k, v);
                        }
                    }
                }
            }
            let resp = builder.send().await.map_err(|e| format!("http send error: {e}"))?;
            let status = resp.status();
            let text = resp.text().await.unwrap_or_default();
            if !status.is_success() {
                return Err(format!("http {status}: {text}"));
            }
            serde_json::from_str(&text).or_else(|_| Ok(json!({"raw": text})))
        })
    }

    fn fetch_reconcile<'a>(&'a self, venue: Venue, _ticker: &'a str) -> BoxFuture<'a, Result<(Value, Value), String>> {
        Box::pin(async move {
            let (pos_path, bal_path) = match venue {
                Venue::Pmus => ("/v1/portfolio/positions", "/v1/portfolio/balance"),
                Venue::Kalshi => ("/trade-api/v2/portfolio/positions", "/trade-api/v2/portfolio/balance"),
            };
            let pos_req = HttpWireRequest { venue, method: "GET", path: pos_path.to_string(), body: Value::Null };
            let bal_req = HttpWireRequest { venue, method: "GET", path: bal_path.to_string(), body: Value::Null };
            let pos = self.send_request(&pos_req).await?;
            let bal = self.send_request(&bal_req).await?;
            Ok((pos, bal))
        })
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum HaltReason {
    ChannelClosed,
    KillFileDetected,
    RiskLatch(RiskLatch),
}

pub fn wall_ns() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos() as i64).unwrap_or(0)
}

async fn dispatch_action<T: WireTransport>(transport: &T, ticker: &str, action: CoreAction, id_gen: &mut ClientOrderIdGen) {
    let batch = translate_action(action, id_gen);
    for i in 0..batch.len() {
        if let Some(cmd) = batch.get(i) {
            let req = encode_wire_request(ticker, cmd);
            let _ = transport.send_request(&req).await;
        }
    }
}

/// Run the unified async Tokio execution loop until halted by `KILL` file, risk latch, or stream close.
pub async fn run_event_loop<T: WireTransport>(
    cfg: RuntimeConfig,
    transport: &T,
    mut rx: mpsc::Receiver<MarketEvent>,
    start_ns: i64,
) -> HaltReason {
    let mut core = ExecutionCore::new(cfg.core, start_ns);
    let mut id_gen = ClientOrderIdGen::new(start_ns as u64 ^ (std::process::id() as u64));
    let mut dms = DeadMansSwitch::new(cfg.dms_interval_ns, cfg.dms_ttl_ms, start_ns);

    // Fail-closed startup check: never enter the loop if KILL latch already exists.
    if cfg.kill_file.exists() {
        dispatch_action(transport, &cfg.market_ticker, CoreAction::EmergencyKill { latch: RiskLatch::KilledReconcileTimeout }, &mut id_gen)
            .await;
        return HaltReason::KillFileDetected;
    }

    let mut kill_tick = tokio::time::interval(cfg.kill_poll_interval);
    kill_tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    let mut rec_tick = tokio::time::interval(cfg.reconcile_interval);
    rec_tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    // Consume immediate initial ticks so we wait a full interval before first reconcile.
    kill_tick.tick().await;
    rec_tick.tick().await;

    loop {
        tokio::select! {
            _ = tokio::signal::ctrl_c() => {
                dispatch_action(
                    transport,
                    &cfg.market_ticker,
                    CoreAction::EmergencyKill { latch: RiskLatch::KilledReconcileTimeout },
                    &mut id_gen,
                ).await;
                return HaltReason::KillFileDetected;
            }
            _ = kill_tick.tick() => {
                if cfg.kill_file.exists() {
                    dispatch_action(
                        transport,
                        &cfg.market_ticker,
                        CoreAction::EmergencyKill { latch: RiskLatch::KilledReconcileTimeout },
                        &mut id_gen,
                    ).await;
                    return HaltReason::KillFileDetected;
                }
                let now = wall_ns();
                if let Some(hb_cmd) = dms.poll(now, Venue::Pmus) {
                    let req = encode_wire_request(&cfg.market_ticker, hb_cmd);
                    let _ = transport.send_request(&req).await;
                }
            }
            _ = rec_tick.tick() => {
                let now = wall_ns();
                if let Ok((pos_j, bal_j)) = transport.fetch_reconcile(Venue::Pmus, &cfg.market_ticker).await {
                    if let Ok(snap_ev) = parse_reconcile_snapshot(Venue::Pmus, &cfg.market_ticker, now, &pos_j, &bal_j) {
                        let act = core.on_event(snap_ev);
                        if let CoreAction::EmergencyKill { latch } = act {
                            dispatch_action(transport, &cfg.market_ticker, act, &mut id_gen).await;
                            return HaltReason::RiskLatch(latch);
                        }
                    }
                }
                // If fetch or parse failed, heartbeat timeout trips without invoking any trading engine.
                let hb = core.check_reconcile_heartbeat(now);
                if let CoreAction::EmergencyKill { latch } = hb {
                    dispatch_action(transport, &cfg.market_ticker, hb, &mut id_gen).await;
                    return HaltReason::RiskLatch(latch);
                }
            }
            maybe_ev = rx.recv() => {
                match maybe_ev {
                    None => return HaltReason::ChannelClosed,
                    Some(ev) => {
                        let act = core.on_event(ev);
                        dispatch_action(transport, &cfg.market_ticker, act, &mut id_gen).await;
                        if let CoreAction::EmergencyKill { latch } = act {
                            return HaltReason::RiskLatch(latch);
                        }
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::engines::BookTop;
    use crate::fair_spine::{SpineInput, REBATE_CUTOFF_NS};
    use std::sync::Arc;

    struct MockTransport {
        sent: Mutex<Vec<HttpWireRequest>>,
        malformed_reconcile: bool,
    }

    impl WireTransport for MockTransport {
        fn send_request<'a>(&'a self, req: &'a HttpWireRequest) -> BoxFuture<'a, Result<Value, String>> {
            let cloned = req.clone();
            Box::pin(async move {
                self.sent.lock().unwrap().push(cloned);
                Ok(json!({"ok": true}))
            })
        }

        fn fetch_reconcile<'a>(&'a self, _venue: Venue, ticker: &'a str) -> BoxFuture<'a, Result<(Value, Value), String>> {
            let malformed = self.malformed_reconcile;
            let t = ticker.to_string();
            Box::pin(async move {
                if malformed {
                    Ok((json!({}), json!({"availableUsd": 0.0})))
                } else {
                    Ok((json!({"positions": [{"marketSlug": t, "netQuantity": 0.0}]}), json!({"availableUsd": 0.0})))
                }
            })
        }
    }

    #[tokio::test]
    async fn kill_file_triggers_dual_venue_delete_and_halts_cleanly() {
        let dir = std::env::temp_dir().join(format!("doppel-kill-test-{}", wall_ns()));
        std::fs::create_dir_all(&dir).unwrap();
        let kill_file = dir.join("KILL");
        let mut cfg = RuntimeConfig::shadow_default("btc-updown-5m-live", kill_file.clone());
        cfg.kill_poll_interval = Duration::from_millis(20);
        cfg.reconcile_interval = Duration::from_secs(60);

        let transport = Arc::new(MockTransport { sent: Mutex::new(Vec::new()), malformed_reconcile: false });
        let (tx, rx) = mpsc::channel(16);
        let t0 = REBATE_CUTOFF_NS - 10_000_000_000;

        tx.send(MarketEvent::PmusBook {
            ts_ns: t0 + 10,
            seq: 1,
            book: BookTop { best_bid_c: 48.0, best_ask_c: 50.0, bid_size: 100.0, ask_size: 100.0 },
        })
        .await
        .unwrap();
        tx.send(MarketEvent::FairTick {
            ts_ns: t0 + 20,
            spine: SpineInput {
                brti_fair_up: 0.54,
                delta_meta_logit: 0.0,
                delta_kalshi_logit: 0.0,
                delta_perp_logit: 0.0,
                tte_s: 120.0,
                oracle_basis_abs_c: 0.0,
            },
        })
        .await
        .unwrap();

        let kf_clone = kill_file.clone();
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(40)).await;
            std::fs::write(&kf_clone, b"KILL\n").unwrap();
        });

        let reason = run_event_loop(cfg, transport.as_ref(), rx, t0).await;
        assert_eq!(reason, HaltReason::KillFileDetected);
        let sent = transport.sent.lock().unwrap();
        assert!(sent.iter().any(|r| r.method == "POST" && r.path == "/v1/orders"));
        assert!(sent.iter().any(|r| r.method == "POST" && r.path == "/v1/orders/open/cancel"));
        assert!(sent.iter().any(|r| r.method == "DELETE" && r.path == "/trade-api/v2/portfolio/events/orders"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn malformed_reconcile_trips_timeout_kill_and_cancels_both_venues() {
        let dir = std::env::temp_dir().join(format!("doppel-rec-test-{}", wall_ns()));
        std::fs::create_dir_all(&dir).unwrap();
        let mut cfg = RuntimeConfig::shadow_default("btc-updown-5m-rec", dir.join("KILL"));
        cfg.reconcile_interval = Duration::from_millis(20);
        cfg.kill_poll_interval = Duration::from_secs(60);

        let transport = MockTransport { sent: Mutex::new(Vec::new()), malformed_reconcile: true };
        let (_tx, rx) = mpsc::channel(4);
        // Start timestamp 10 seconds in the past so the first malformed reconcile trips timeout immediately.
        let reason = run_event_loop(cfg, &transport, rx, wall_ns() - 10_000_000_000).await;
        assert_eq!(reason, HaltReason::RiskLatch(RiskLatch::KilledReconcileTimeout));
        let sent = transport.sent.lock().unwrap();
        assert!(sent.iter().any(|r| r.method == "POST" && r.path == "/v1/orders/open/cancel"));
        assert!(sent.iter().any(|r| r.method == "DELETE" && r.path == "/trade-api/v2/portfolio/events/orders"));
        let _ = std::fs::remove_dir_all(&dir);
    }
}
