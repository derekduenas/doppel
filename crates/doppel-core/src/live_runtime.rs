//! Async runtime for `doppel-core-exec`: runs one [`ExecutionCore`] and sends what it decides through a
//! [`WireTransport`].
//!
//! Default builds contain only [`ShadowJournalTransport`], which appends every request it would send to
//! a JSONL journal and sends nothing. The HTTP transport exists only with `--features live`, and the
//! binary additionally refuses live mode without an owner-signed riskd arming receipt (`bin/`).
//!
//! Kill path (audit C4). Triggers: the kill file, SIGTERM / SIGINT / SIGHUP, a risk latch in the core,
//! a reconciliation timeout, or `max_send_failures` consecutive failed requests.
//! 1. The kill file is written FIRST (if absent), so a restart refuses to trade until an operator removes it.
//! 2. Cancel-all is sent to every venue, retried with backoff on failure.
//! 3. Each venue is then asked what still rests; the halt is CONFIRMED only when every venue reports zero.
//!    An unconfirmed halt is returned as such and the binary exits non-zero, so nothing reports success.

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
use crate::transport::{
    encode_wire_request, open_orders_request, parse_open_orders, parse_pmus_order_fill, parse_reconcile_snapshot, reconcile_requests,
    HttpWireRequest,
};
use crate::venue_oms::{translate_action, ClientOrderIdGen, Venue, VenueWireCommand, WireCtx};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum RunMode {
    Shadow,
    Live,
}

#[derive(Clone, Debug)]
pub struct RuntimeConfig {
    pub mode: RunMode,
    pub ctx: WireCtx,
    pub kill_file: PathBuf,
    pub journal_path: Option<PathBuf>,
    pub reconcile_interval: Duration,
    pub kill_poll_interval: Duration,
    pub max_run: Option<Duration>,
    pub max_send_failures: u32,
    pub cancel_attempts: u32,
    pub cancel_backoff: Duration,
    pub core: CoreConfig,
}

impl RuntimeConfig {
    pub fn shadow_default(pmus_slug: impl Into<String>, kill_file: PathBuf) -> Self {
        Self {
            mode: RunMode::Shadow,
            ctx: WireCtx { pmus_slug: pmus_slug.into(), kalshi_ticker: None, inv_up: 0.0, quote_ttl_s: 20 },
            kill_file,
            journal_path: None,
            reconcile_interval: Duration::from_secs(2),
            kill_poll_interval: Duration::from_millis(250),
            max_run: None,
            max_send_failures: 3,
            cancel_attempts: 4,
            cancel_backoff: Duration::from_millis(200),
            core: CoreConfig::default(),
        }
    }

    fn venues(&self) -> Vec<Venue> {
        let mut v = vec![Venue::Pmus];
        if self.ctx.kalshi_ticker.is_some() {
            v.push(Venue::Kalshi);
        }
        v
    }
}

pub type BoxFuture<'a, T> = Pin<Box<dyn Future<Output = T> + Send + 'a>>;

/// Sends one request and returns the venue's JSON answer.
pub trait WireTransport: Send + Sync {
    fn send_request<'a>(&'a self, req: &'a HttpWireRequest) -> BoxFuture<'a, Result<Value, String>>;
}

/// Shadow: records every request it would send and sends nothing. It answers like a venue with no
/// positions, no cash and nothing resting.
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
            let entry = json!({"mode": "shadow", "ts_ns": wall_ns(), "venue": format!("{:?}", req.venue),
                               "method": req.method, "path": req.path, "body": req.body});
            if let Ok(mut guard) = self.journal.lock() {
                if let Some(f) = guard.as_mut() {
                    writeln!(f, "{entry}").map_err(|e| e.to_string())?;
                    f.flush().map_err(|e| e.to_string())?;
                }
            }
            Ok(match (req.venue, req.method, req.path.as_str()) {
                (Venue::Pmus, "GET", "/v1/portfolio/positions") => json!({"positions": {}, "eof": true}),
                (Venue::Pmus, "GET", _) => json!({"balances": [{"buyingPower": "0"}]}),
                (Venue::Pmus, "POST", "/v1/orders/open/cancel") => json!({"canceledOrderIds": []}),
                (Venue::Kalshi, "GET", p) if p.starts_with("/trade-api/v2/portfolio/positions") => json!({"market_positions": []}),
                (Venue::Kalshi, "GET", p) if p.starts_with("/trade-api/v2/portfolio/orders") => json!({"orders": []}),
                (Venue::Kalshi, "GET", _) => json!({"balance": 0}),
                _ => json!({"shadow_recorded": true}),
            })
        })
    }
}

#[cfg(feature = "live")]
pub mod http {
    //! Real HTTP transport. Built only with `--features live`.
    //! - Kalshi requests are signed with an operator-supplied credential.
    //! - PM US requests are signed via a host-isolated Unix-socket order signer (`pmus_signer_sock`);
    //!   construction refuses fail-closed if PM US is enabled without a live signer socket path.
    //! - For `POST /v1/orders`, a background pre-signer keeps one fresh (`<= 2.5s` old, single-use)
    //!   `(X-PM-Access-Key, X-PM-Timestamp, X-PM-Signature)` header tuple warm in RAM (`0 us` IPC on the
    //!   hot order path), falling back to synchronous signing if consumed or expired.
    use super::*;
    use crate::transport::{KALSHI_REST_BASE, PMUS_REST_BASE};
    use std::sync::Arc;
    use std::time::Instant;

    type PresignedSlot = tokio::sync::Mutex<Option<(i64, Vec<(String, String)>)>>;
    const PRESIGN_MAX_AGE_NS: i64 = 2_500_000_000;

    pub struct HttpVenueTransport {
        client: reqwest::Client,
        kalshi: Option<doppel_tape::kalshi::Credential>,
        pmus_signer_sock: Option<PathBuf>,
        signer_timeout: Duration,
        presigned_order: Arc<PresignedSlot>,
        journal: Mutex<Option<std::fs::File>>,
    }

    impl HttpVenueTransport {
        pub fn new(
            venues: &[Venue],
            kalshi: Option<doppel_tape::kalshi::Credential>,
            pmus_signer_sock: Option<PathBuf>,
        ) -> Result<Self, String> {
            Self::new_with_journal(venues, kalshi, pmus_signer_sock, None)
        }

        pub fn new_with_journal(
            venues: &[Venue],
            kalshi: Option<doppel_tape::kalshi::Credential>,
            pmus_signer_sock: Option<PathBuf>,
            journal_path: Option<&PathBuf>,
        ) -> Result<Self, String> {
            if venues.contains(&Venue::Pmus) {
                let Some(ref sock) = pmus_signer_sock else {
                    return Err("refused: PM US live mode requires --pmus-signer-sock pointing to the host order signer socket".into());
                };
                if !sock.exists() {
                    return Err(format!("refused: PM US order signer socket does not exist at {}", sock.display()));
                }
            }
            if venues.contains(&Venue::Kalshi) && kalshi.is_none() {
                return Err("refused: Kalshi requires a trading credential".into());
            }
            let file = match journal_path {
                Some(path) => {
                    if let Some(parent) = path.parent() {
                        std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
                    }
                    Some(OpenOptions::new().create(true).append(true).open(path).map_err(|e| e.to_string())?)
                }
                None => None,
            };
            let client = reqwest::Client::builder()
                .timeout(Duration::from_secs(3))
                .tcp_nodelay(true)
                .tcp_keepalive(Duration::from_secs(20))
                .http2_keep_alive_interval(Some(Duration::from_secs(10)))
                .http2_keep_alive_timeout(Duration::from_secs(5))
                .http2_keep_alive_while_idle(true)
                .pool_idle_timeout(Duration::from_secs(90))
                .pool_max_idle_per_host(4)
                .user_agent("doppel-core-exec/0.4")
                .build()
                .map_err(|e| e.to_string())?;
            let signer_timeout = Duration::from_millis(1500);
            let presigned_order = Arc::new(tokio::sync::Mutex::new(None));
            if let Some(ref sock) = pmus_signer_sock {
                let weak = Arc::downgrade(&presigned_order);
                let sock_bg = sock.clone();
                tokio::spawn(async move {
                    let mut tick = tokio::time::interval(Duration::from_millis(1500));
                    tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
                    loop {
                        tick.tick().await;
                        let Some(slot) = weak.upgrade() else { break };
                        if let Ok(hdrs) =
                            crate::auth_feeds::signing::fetch_pmus_rest_headers(&sock_bg, "POST", "/v1/orders", signer_timeout).await
                        {
                            *slot.lock().await = Some((wall_ns(), hdrs));
                        }
                    }
                });
            }
            Ok(Self { client, kalshi, pmus_signer_sock, signer_timeout, presigned_order, journal: Mutex::new(file) })
        }
    }

    impl WireTransport for HttpVenueTransport {
        fn send_request<'a>(&'a self, req: &'a HttpWireRequest) -> BoxFuture<'a, Result<Value, String>> {
            Box::pin(async move {
                let base = match req.venue {
                    Venue::Pmus => PMUS_REST_BASE,
                    Venue::Kalshi => KALSHI_REST_BASE,
                };
                let url = format!("{base}{}", req.path);
                let mut b = match req.method {
                    "POST" => self.client.post(&url).body(req.body.to_string()),
                    "DELETE" => self.client.delete(&url),
                    "GET" => self.client.get(&url),
                    other => return Err(format!("unsupported method {other}")),
                };
                b = b.header("Content-Type", "application/json");
                for (k, v) in &req.headers {
                    b = b.header(*k, v);
                }
                let t_sign = Instant::now();
                let is_pmus_order = req.venue == Venue::Pmus && req.method == "POST" && req.path == "/v1/orders";
                match req.venue {
                    Venue::Pmus => {
                        let sock = self.pmus_signer_sock.as_ref().ok_or("no PM US order signer socket")?;
                        let cached = if is_pmus_order {
                            let taken = self.presigned_order.lock().await.take();
                            taken.filter(|(ts, _)| wall_ns().saturating_sub(*ts) <= PRESIGN_MAX_AGE_NS).map(|(_, h)| h)
                        } else {
                            None
                        };
                        let headers = match cached {
                            Some(h) => {
                                // Replenish immediately in background for any follow-up order (e.g., +2s exit).
                                let slot = Arc::clone(&self.presigned_order);
                                let sock_bg = sock.clone();
                                let timeout = self.signer_timeout;
                                tokio::spawn(async move {
                                    if let Ok(hdrs) =
                                        crate::auth_feeds::signing::fetch_pmus_rest_headers(&sock_bg, "POST", "/v1/orders", timeout).await
                                    {
                                        *slot.lock().await = Some((wall_ns(), hdrs));
                                    }
                                });
                                h
                            }
                            None => {
                                crate::auth_feeds::signing::fetch_pmus_rest_headers(sock, req.method, &req.path, self.signer_timeout)
                                    .await?
                            }
                        };
                        for (k, v) in headers {
                            b = b.header(k, v);
                        }
                    }
                    Venue::Kalshi => {
                        let cred = self.kalshi.as_ref().ok_or("no Kalshi credential")?;
                        let path = req.path.split('?').next().unwrap_or(&req.path);
                        for (k, v) in crate::auth_feeds::signing::sign_kalshi_http_headers(cred, req.method, path, wall_ns() / 1_000_000) {
                            b = b.header(k, v);
                        }
                    }
                }
                let sign_us = t_sign.elapsed().as_micros() as u64;
                let t_http = Instant::now();
                let resp = b.send().await.map_err(|e| format!("send: {e}"))?;
                let status = resp.status();
                let ver = format!("{:?}", resp.version());
                let text = resp.text().await.unwrap_or_default();
                let http_ms = t_http.elapsed().as_secs_f64() * 1000.0;
                if is_pmus_order {
                    eprintln!("pmus_order_telemetry: sign_us={sign_us} http_ms={http_ms:.2} ver={ver} status={}", status.as_u16());
                }
                if !status.is_success() {
                    let snippet: String = text.replace(['\r', '\n'], " ").chars().take(300).collect();
                    if is_pmus_order {
                        if let Ok(mut guard) = self.journal.lock() {
                            if let Some(f) = guard.as_mut() {
                                let _ = writeln!(
                                    f,
                                    "{}",
                                    json!({
                                        "mode": "live", "ts_ns": wall_ns(), "venue": "Pmus",
                                        "method": req.method, "path": req.path, "body": req.body,
                                        "status": status.as_u16(), "sign_us": sign_us, "http_ms": http_ms,
                                        "error_body": snippet,
                                    })
                                );
                                let _ = f.flush();
                            }
                        }
                    }
                    return Err(format!("http {status}: {snippet}"));
                }
                let parsed: Value = if text.trim().is_empty() {
                    json!({})
                } else {
                    serde_json::from_str(&text).map_err(|_| "non-JSON response".to_string())?
                };
                if is_pmus_order {
                    if let Ok(mut guard) = self.journal.lock() {
                        if let Some(f) = guard.as_mut() {
                            let _ = writeln!(
                                f,
                                "{}",
                                json!({
                                    "mode": "live", "ts_ns": wall_ns(), "venue": "Pmus",
                                    "method": req.method, "path": req.path, "body": req.body,
                                    "status": status.as_u16(), "sign_us": sign_us, "http_ms": http_ms,
                                    "response": parsed,
                                })
                            );
                            let _ = f.flush();
                        }
                    }
                }
                Ok(parsed)
            })
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct KillOutcome {
    /// Every venue answered that nothing rests.
    pub confirmed: bool,
    /// Per venue: resting order count after the last attempt, or the last error.
    pub venues: Vec<(Venue, Result<usize, String>)>,
}

#[derive(Clone, Debug, PartialEq)]
pub enum HaltReason {
    /// The market-data channel closed and nothing was resting.
    ChannelClosed,
    Killed {
        latch: RiskLatch,
        why: &'static str,
        outcome: KillOutcome,
    },
}

pub fn wall_ns() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos() as i64).unwrap_or(0)
}

fn write_latch(path: &PathBuf, why: &str) {
    if path.exists() {
        return;
    }
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    if let Ok(mut f) = OpenOptions::new().create_new(true).write(true).open(path) {
        let _ = writeln!(f, "{}", json!({"latched_by": "doppel-core-exec", "why": why, "ts_ns": wall_ns()}));
        let _ = f.sync_all();
    }
}

async fn cancel_and_confirm<T: WireTransport>(cfg: &RuntimeConfig, transport: &T) -> KillOutcome {
    let mut venues = Vec::new();
    for venue in cfg.venues() {
        let cancel = crate::venue_oms::VenueWireCommand::CancelAll { venue };
        let mut last: Result<usize, String> = Err("not attempted".into());
        let mut wait = cfg.cancel_backoff;
        for attempt in 0..cfg.cancel_attempts.max(1) {
            if attempt > 0 {
                tokio::time::sleep(wait).await;
                wait *= 3;
            }
            if let Some(req) = encode_wire_request(cancel, &cfg.ctx, wall_ns()) {
                if let Err(e) = transport.send_request(&req).await {
                    last = Err(format!("cancel: {e}"));
                    continue;
                }
            }
            let check = open_orders_request(venue, &cfg.ctx);
            last = match transport.send_request(&check).await {
                Ok(v) => parse_open_orders(venue, &v).map_err(|e| e.to_string()),
                Err(e) => Err(format!("verify: {e}")),
            };
            if last == Ok(0) {
                break;
            }
        }
        venues.push((venue, last));
    }
    let confirmed = venues.iter().all(|(_, r)| *r == Ok(0));
    KillOutcome { confirmed, venues }
}

/// Write the latch, cancel everything on every venue, and confirm nothing rests.
pub async fn kill_all<T: WireTransport>(cfg: &RuntimeConfig, transport: &T, why: &'static str) -> KillOutcome {
    write_latch(&cfg.kill_file, why);
    cancel_and_confirm(cfg, transport).await
}

async fn run_reconcile_pass<T: WireTransport>(cfg: &RuntimeConfig, transport: &T, core: &mut ExecutionCore, now: i64) -> CoreAction {
    let mut act = CoreAction::None;
    for venue in cfg.venues() {
        let market = match venue {
            Venue::Pmus => cfg.ctx.pmus_slug.clone(),
            Venue::Kalshi => cfg.ctx.kalshi_ticker.clone().unwrap_or_default(),
        };
        let (pos_req, bal_req) = reconcile_requests(venue);
        let snap = match (transport.send_request(&pos_req).await, transport.send_request(&bal_req).await) {
            (Ok(p), Ok(b)) => parse_reconcile_snapshot(venue, &market, now, &p, &b).ok(),
            _ => None,
        };
        // A failed or malformed reconcile does not refresh the heartbeat; it times out instead.
        if let Some(ev) = snap {
            act = core.on_event(ev);
            if matches!(act, CoreAction::EmergencyKill { .. }) {
                break;
            }
        }
    }
    if act == CoreAction::None {
        act = core.check_reconcile_heartbeat(now);
    }
    act
}

async fn halt<T: WireTransport>(cfg: &RuntimeConfig, transport: &T, latch: RiskLatch, why: &'static str) -> HaltReason {
    let outcome = kill_all(cfg, transport, why).await;
    HaltReason::Killed { latch, why, outcome }
}

#[cfg(unix)]
async fn termination() {
    use tokio::signal::unix::{signal, SignalKind};
    let (mut term, mut hup) = match (signal(SignalKind::terminate()), signal(SignalKind::hangup())) {
        (Ok(t), Ok(h)) => (t, h),
        _ => {
            let _ = tokio::signal::ctrl_c().await;
            return;
        }
    };
    tokio::select! {
        _ = term.recv() => {}
        _ = hup.recv() => {}
        _ = tokio::signal::ctrl_c() => {}
    }
}

#[cfg(not(unix))]
async fn termination() {
    let _ = tokio::signal::ctrl_c().await;
}

/// Run until the channel closes or a kill trigger fires.
pub async fn run_event_loop<T: WireTransport>(
    mut cfg: RuntimeConfig,
    transport: &T,
    mut rx: mpsc::Receiver<MarketEvent>,
    start_ns: i64,
) -> HaltReason {
    let mut core = ExecutionCore::new(cfg.core, start_ns);
    let mut ids = ClientOrderIdGen::new(start_ns as u64 ^ u64::from(std::process::id()));
    if cfg.kill_file.exists() {
        return halt(&cfg, transport, RiskLatch::KilledOperator, "kill_file_present_at_start").await;
    }
    if cfg.mode == RunMode::Live {
        // Seed initial venue cash offset and warm the TLS 1.3 + HTTP/2 stream before the first tick.
        if let CoreAction::EmergencyKill { latch } = run_reconcile_pass(&cfg, transport, &mut core, wall_ns()).await {
            return halt(&cfg, transport, latch, "initial_reconcile_failed").await;
        }
    }
    let mut failures = 0u32;
    let mut kill_tick = tokio::time::interval(cfg.kill_poll_interval);
    kill_tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    let mut rec_tick = tokio::time::interval(cfg.reconcile_interval);
    rec_tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    let mut exit_tick = tokio::time::interval(Duration::from_millis(25));
    exit_tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    kill_tick.tick().await;
    rec_tick.tick().await;
    exit_tick.tick().await;
    let has_max_run = cfg.max_run.is_some();
    let max_run_sleep = tokio::time::sleep(cfg.max_run.unwrap_or(Duration::from_secs(86_400 * 365)));
    tokio::pin!(max_run_sleep);
    let term = termination();
    tokio::pin!(term);

    loop {
        let action = tokio::select! {
            _ = &mut term => return halt(&cfg, transport, RiskLatch::KilledOperator, "signal").await,
            _ = &mut max_run_sleep, if has_max_run => {
                if core.has_resting() {
                    let outcome = cancel_and_confirm(&cfg, transport).await;
                    if !outcome.confirmed {
                        write_latch(&cfg.kill_file, "max_run_unconfirmed_cancel");
                        return HaltReason::Killed { latch: RiskLatch::KilledOperator, why: "max_run_unconfirmed_cancel", outcome };
                    }
                }
                return HaltReason::ChannelClosed;
            }
            _ = kill_tick.tick() => {
                if cfg.kill_file.exists() {
                    return halt(&cfg, transport, RiskLatch::KilledOperator, "kill_file").await;
                }
                continue;
            }
            _ = exit_tick.tick(), if cfg.core.taker_exit_after_ns > 0 => {
                core.on_event(MarketEvent::TimerTick { ts_ns: wall_ns() })
            }
            _ = rec_tick.tick() => run_reconcile_pass(&cfg, transport, &mut core, wall_ns()).await,
            ev = rx.recv() => match ev {
                None => {
                    if core.has_resting() {
                        return halt(&cfg, transport, RiskLatch::KilledOperator, "market_data_closed_with_orders_resting").await;
                    }
                    return HaltReason::ChannelClosed;
                }
                Some(ev) => core.on_event(ev),
            },
        };
        if let CoreAction::EmergencyKill { latch } = action {
            return halt(&cfg, transport, latch, "risk_latch").await;
        }
        cfg.ctx.inv_up = core.internal_pos;
        let batch = translate_action(action, &mut ids, &cfg.ctx);
        for cmd in batch.iter() {
            let Some(req) = encode_wire_request(cmd, &cfg.ctx, wall_ns()) else { continue };
            match transport.send_request(&req).await {
                Ok(resp) => {
                    failures = 0;
                    if let VenueWireCommand::PmusOrder { intent, limit_c, .. } = cmd {
                        if let Some(fill_ev) = parse_pmus_order_fill(intent, limit_c, wall_ns(), &resp) {
                            let _ = core.on_event(fill_ev);
                            cfg.ctx.inv_up = core.internal_pos;
                        }
                    }
                }
                Err(e) => {
                    failures += 1;
                    eprintln!("request failed ({failures}/{}): {} {}: {e}", cfg.max_send_failures, req.method, req.path);
                    if failures >= cfg.max_send_failures {
                        core.kill(RiskLatch::KilledTransport);
                        return halt(&cfg, transport, RiskLatch::KilledTransport, "repeated_send_failures").await;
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
    use std::sync::atomic::{AtomicUsize, Ordering};

    struct Mock {
        sent: Mutex<Vec<HttpWireRequest>>,
        fail_cancels: usize,
        cancels_seen: AtomicUsize,
        resting_until_attempt: usize,
        fail_orders: bool,
    }

    impl Mock {
        fn new() -> Self {
            Self {
                sent: Mutex::new(Vec::new()),
                fail_cancels: 0,
                cancels_seen: AtomicUsize::new(0),
                resting_until_attempt: 0,
                fail_orders: false,
            }
        }
    }

    impl WireTransport for Mock {
        fn send_request<'a>(&'a self, req: &'a HttpWireRequest) -> BoxFuture<'a, Result<Value, String>> {
            let r = req.clone();
            Box::pin(async move {
                self.sent.lock().unwrap().push(r.clone());
                let is_cancel = r.path == "/v1/orders/open/cancel" || (r.method == "DELETE" && r.path.ends_with("/events/orders"));
                if is_cancel {
                    let n = self.cancels_seen.fetch_add(1, Ordering::SeqCst);
                    if n < self.fail_cancels {
                        return Err("http 503".into());
                    }
                    let left = usize::from(n < self.resting_until_attempt);
                    return Ok(json!({"canceledOrderIds": vec!["x"; left]}));
                }
                if r.path.starts_with("/trade-api/v2/portfolio/orders") {
                    return Ok(json!({"orders": []}));
                }
                if r.method == "POST" && self.fail_orders {
                    return Err("http 500".into());
                }
                if r.method == "GET" && r.path == "/v1/portfolio/positions" {
                    return Ok(json!({"positions": {}, "eof": true}));
                }
                if r.method == "GET" {
                    return Ok(json!({"balances": [{"buyingPower": "100"}]}));
                }
                Ok(json!({}))
            })
        }
    }

    fn cfg(dir: &std::path::Path) -> RuntimeConfig {
        let mut c = RuntimeConfig::shadow_default("cpc-btc-updown-5m-x", dir.join("KILL"));
        c.kill_poll_interval = Duration::from_millis(10);
        c.reconcile_interval = Duration::from_secs(60);
        c.cancel_backoff = Duration::from_millis(1);
        c
    }

    fn tmp(name: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("doppel-core-{name}-{}-{}", std::process::id(), wall_ns()));
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    #[tokio::test]
    async fn kill_file_cancels_confirms_and_reports() {
        let d = tmp("kill");
        let c = cfg(&d);
        let t = Mock { resting_until_attempt: 1, ..Mock::new() };
        let (_tx, rx) = mpsc::channel::<MarketEvent>(4);
        let k = c.kill_file.clone();
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(30)).await;
            std::fs::write(&k, b"KILL\n").unwrap();
        });
        match run_event_loop(c, &t, rx, wall_ns()).await {
            HaltReason::Killed { latch, outcome, .. } => {
                assert_eq!(latch, RiskLatch::KilledOperator);
                assert!(outcome.confirmed, "{outcome:?}");
            }
            other => panic!("{other:?}"),
        }
        let _ = std::fs::remove_dir_all(&d);
    }

    #[tokio::test]
    async fn failing_cancels_are_retried_then_reported_unconfirmed() {
        let d = tmp("unconfirmed");
        let c = cfg(&d);
        let t = Mock { fail_cancels: 100, ..Mock::new() };
        let out = kill_all(&c, &t, "test").await;
        assert!(!out.confirmed);
        assert_eq!(t.cancels_seen.load(Ordering::SeqCst), c.cancel_attempts as usize, "one try per attempt");
        assert!(c.kill_file.exists(), "the latch is written before any cancel");
        let _ = std::fs::remove_dir_all(&d);
    }

    #[tokio::test]
    async fn repeated_send_failures_latch_a_kill() {
        let d = tmp("sendfail");
        let mut c = cfg(&d);
        c.core.enable_taker = true;
        let t = Mock { fail_orders: true, ..Mock::new() };
        let (tx, rx) = mpsc::channel::<MarketEvent>(64);
        let t0 = REBATE_CUTOFF_NS - 3_600_000_000_000;
        tx.send(MarketEvent::PmusBook {
            ts_ns: wall_ns(),
            seq: 1,
            book: BookTop { best_bid_c: 48.0, best_ask_c: 50.0, bid_size: 500.0, ask_size: 500.0 },
        })
        .await
        .unwrap();
        for i in 0..8 {
            let _ = t0;
            tx.send(MarketEvent::FairTick {
                ts_ns: wall_ns() + i * 300_000_000,
                spine: SpineInput {
                    brti_fair_up: 0.56,
                    delta_meta_logit: 0.0,
                    delta_kalshi_logit: 0.0,
                    delta_perp_logit: 0.0,
                    tte_s: 200.0,
                    oracle_basis_abs_c: 0.0,
                },
            })
            .await
            .unwrap();
        }
        match run_event_loop(c, &t, rx, wall_ns()).await {
            HaltReason::Killed { latch, .. } => assert_eq!(latch, RiskLatch::KilledTransport),
            other => panic!("{other:?}"),
        }
        let _ = std::fs::remove_dir_all(&d);
    }

    #[tokio::test]
    async fn an_existing_latch_refuses_to_start() {
        let d = tmp("latched");
        let c = cfg(&d);
        std::fs::write(&c.kill_file, b"x").unwrap();
        let t = Mock::new();
        let (_tx, rx) = mpsc::channel::<MarketEvent>(4);
        assert!(matches!(run_event_loop(c, &t, rx, wall_ns()).await, HaltReason::Killed { why: "kill_file_present_at_start", .. }));
        assert!(t.sent.lock().unwrap().iter().all(|r| !r.path.contains("/v1/orders") || r.path.contains("cancel")), "no order may be sent");
        let _ = std::fs::remove_dir_all(&d);
    }

    #[tokio::test]
    async fn max_run_cancels_resting_without_writing_kill_latch() {
        let d = tmp("maxrun");
        let mut c = cfg(&d);
        c.core.enable_maker = true;
        c.max_run = Some(Duration::from_millis(40));
        let t = Mock::new();
        let (tx, rx) = mpsc::channel::<MarketEvent>(16);
        let now = wall_ns();
        tx.send(MarketEvent::PmusBook {
            ts_ns: now,
            seq: 1,
            book: BookTop { best_bid_c: 48.0, best_ask_c: 52.0, bid_size: 200.0, ask_size: 200.0 },
        })
        .await
        .unwrap();
        tx.send(MarketEvent::FairTick {
            ts_ns: now + 1,
            spine: SpineInput {
                brti_fair_up: 0.50,
                delta_meta_logit: 0.0,
                delta_kalshi_logit: 0.0,
                delta_perp_logit: 0.0,
                tte_s: 120.0,
                oracle_basis_abs_c: 0.0,
            },
        })
        .await
        .unwrap();
        assert_eq!(run_event_loop(c.clone(), &t, rx, now).await, HaltReason::ChannelClosed);
        assert!(!c.kill_file.exists(), "scheduled window rollover must not write KILL latch");
        assert!(t.cancels_seen.load(Ordering::SeqCst) >= 1, "resting maker quote must be cancelled on rollover");
        let _ = std::fs::remove_dir_all(&d);
    }
}
