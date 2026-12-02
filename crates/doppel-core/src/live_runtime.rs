//! Async runtime for `doppel-core-exec`: runs one [`ExecutionCore`] and sends what it decides through a
//! [`WireTransport`].
//!
//! Default builds contain only [`ShadowJournalTransport`], which appends every request it would send to
//! a JSONL journal and sends nothing. The HTTP transport exists only with `--features live`, and the
//! binary additionally refuses live mode without an owner-signed riskd arming receipt (`bin/`).
//!
//! Kill path (audit C4). Triggers: the kill file, a risk latch in the core, a reconciliation
//! timeout, `max_send_failures` consecutive failed requests, or an unconfirmed cancel on shutdown.
//! 1. On hard halt triggers, the kill file is written FIRST (if absent), so a restart refuses to
//!    trade until an operator removes it.
//! 2. On SIGTERM / SIGINT / SIGHUP (clean restart/stop) or scheduled `max_run`, any resting orders are
//!    cancelled and confirmed cleanly without writing the kill file unless cancel confirmation fails.
//! 3. Cancel-all is sent to every venue, retried with backoff on failure.
//! 4. Each venue is then asked what still rests; the halt is CONFIRMED only when every venue reports zero.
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
    encode_wire_request, open_orders_request, parse_kalshi_order_fill, parse_open_orders, parse_pmus_order_fill, parse_reconcile_snapshot,
    reconcile_requests, HttpWireRequest,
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
    pub shock_lock_file: Option<PathBuf>,
    pub reconcile_interval: Duration,
    pub gw_warm_interval: Duration,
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
            ctx: WireCtx { primary_venue: Venue::Pmus, pmus_slug: pmus_slug.into(), kalshi_ticker: None, inv_up: 0.0, quote_ttl_s: 20 },
            kill_file,
            journal_path: None,
            shock_lock_file: None,
            reconcile_interval: Duration::from_secs(2),
            gw_warm_interval: Duration::from_secs(20),
            kill_poll_interval: Duration::from_millis(250),
            max_run: None,
            max_send_failures: 3,
            cancel_attempts: 4,
            cancel_backoff: Duration::from_millis(200),
            core: CoreConfig::default(),
        }
    }

    pub fn venues(&self) -> Vec<Venue> {
        if self.ctx.primary_venue == Venue::Kalshi {
            return vec![Venue::Kalshi];
        }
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
    use crate::transport::{KALSHI_TRADE_REST_BASE, PMUS_REST_BASE};
    use std::sync::Arc;
    use std::time::Instant;

    type PresignedSlot = tokio::sync::Mutex<Option<(i64, Vec<(String, String)>)>>;
    const PRESIGN_MAX_AGE_NS: i64 = 2_500_000_000;

    pub struct HttpVenueTransport {
        client: reqwest::Client,
        kalshi: Option<doppel_tape::kalshi::Credential>,
        kalshi_signer_sock: Option<PathBuf>,
        pmus_signer_sock: Option<PathBuf>,
        signer_timeout: Duration,
        presigned_order: Arc<PresignedSlot>,
        presigned_kalshi_order: Arc<PresignedSlot>,
        journal: Mutex<Option<std::fs::File>>,
    }

    impl HttpVenueTransport {
        pub fn new(
            venues: &[Venue],
            kalshi: Option<doppel_tape::kalshi::Credential>,
            pmus_signer_sock: Option<PathBuf>,
        ) -> Result<Self, String> {
            Self::new_with_signers(venues, kalshi, None, pmus_signer_sock, None)
        }

        pub fn new_with_journal(
            venues: &[Venue],
            kalshi: Option<doppel_tape::kalshi::Credential>,
            pmus_signer_sock: Option<PathBuf>,
            journal_path: Option<&PathBuf>,
        ) -> Result<Self, String> {
            Self::new_with_signers(venues, kalshi, None, pmus_signer_sock, journal_path)
        }

        pub fn new_with_signers(
            venues: &[Venue],
            kalshi: Option<doppel_tape::kalshi::Credential>,
            kalshi_signer_sock: Option<PathBuf>,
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
                let Some(ref sock) = kalshi_signer_sock else {
                    return Err("refused: Kalshi live mode requires --kalshi-signer-sock or --kalshi-cred-file".into());
                };
                if !sock.exists() {
                    return Err(format!("refused: Kalshi order signer socket does not exist at {}", sock.display()));
                }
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
            let presigned_kalshi_order = Arc::new(tokio::sync::Mutex::new(None));
            if let Some(ref sock) = kalshi_signer_sock {
                let weak = Arc::downgrade(&presigned_kalshi_order);
                let sock_bg = sock.clone();
                tokio::spawn(async move {
                    let mut tick = tokio::time::interval(Duration::from_millis(1500));
                    tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
                    loop {
                        tick.tick().await;
                        let Some(slot) = weak.upgrade() else { break };
                        if let Ok(hdrs) = crate::auth_feeds::signing::fetch_kalshi_rest_headers(
                            &sock_bg,
                            "POST",
                            "/trade-api/v2/portfolio/events/orders",
                            signer_timeout,
                        )
                        .await
                        {
                            *slot.lock().await = Some((wall_ns(), hdrs));
                        }
                    }
                });
            }
            Ok(Self {
                client,
                kalshi,
                kalshi_signer_sock,
                pmus_signer_sock,
                signer_timeout,
                presigned_order,
                presigned_kalshi_order,
                journal: Mutex::new(file),
            })
        }
    }

    impl WireTransport for HttpVenueTransport {
        fn send_request<'a>(&'a self, req: &'a HttpWireRequest) -> BoxFuture<'a, Result<Value, String>> {
            Box::pin(async move {
                let base = match req.venue {
                    Venue::Pmus => PMUS_REST_BASE,
                    Venue::Kalshi => KALSHI_TRADE_REST_BASE,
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
                let is_kalshi_order =
                    req.venue == Venue::Kalshi && req.method == "POST" && req.path == "/trade-api/v2/portfolio/events/orders";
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
                        let path = req.path.split('?').next().unwrap_or(&req.path);
                        let headers = if let Some(ref sock) = self.kalshi_signer_sock {
                            let cached = if is_kalshi_order {
                                let taken = self.presigned_kalshi_order.lock().await.take();
                                taken.filter(|(ts, _)| wall_ns().saturating_sub(*ts) <= PRESIGN_MAX_AGE_NS).map(|(_, h)| h)
                            } else {
                                None
                            };
                            match cached {
                                Some(h) => {
                                    let slot = Arc::clone(&self.presigned_kalshi_order);
                                    let sock_bg = sock.clone();
                                    let timeout = self.signer_timeout;
                                    tokio::spawn(async move {
                                        if let Ok(hdrs) = crate::auth_feeds::signing::fetch_kalshi_rest_headers(
                                            &sock_bg,
                                            "POST",
                                            "/trade-api/v2/portfolio/events/orders",
                                            timeout,
                                        )
                                        .await
                                        {
                                            *slot.lock().await = Some((wall_ns(), hdrs));
                                        }
                                    });
                                    h
                                }
                                None => {
                                    crate::auth_feeds::signing::fetch_kalshi_rest_headers(sock, req.method, path, self.signer_timeout)
                                        .await?
                                }
                            }
                        } else {
                            let cred = self.kalshi.as_ref().ok_or("no Kalshi credential")?;
                            crate::auth_feeds::signing::sign_kalshi_http_headers(cred, req.method, path, wall_ns() / 1_000_000)
                        };
                        for (k, v) in headers {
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
                if is_pmus_order || is_kalshi_order {
                    let tag = if is_pmus_order { "pmus_order_telemetry" } else { "kalshi_order_telemetry" };
                    eprintln!("{tag}: sign_us={sign_us} http_ms={http_ms:.2} ver={ver} status={}", status.as_u16());
                }
                if !status.is_success() {
                    let snippet: String = text.replace(['\r', '\n'], " ").chars().take(300).collect();
                    if is_pmus_order || is_kalshi_order {
                        if let Ok(mut guard) = self.journal.lock() {
                            if let Some(f) = guard.as_mut() {
                                let _ = writeln!(
                                    f,
                                    "{}",
                                    json!({
                                        "mode": "live", "ts_ns": wall_ns(), "venue": format!("{:?}", req.venue),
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
                if is_pmus_order || is_kalshi_order {
                    if let Ok(mut guard) = self.journal.lock() {
                        if let Some(f) = guard.as_mut() {
                            let _ = writeln!(
                                f,
                                "{}",
                                json!({
                                    "mode": "live", "ts_ns": wall_ns(), "venue": format!("{:?}", req.venue),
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

fn venue_targets(cfg: &RuntimeConfig) -> Vec<(Venue, String)> {
    cfg.venues()
        .into_iter()
        .map(|venue| {
            let market = match venue {
                Venue::Pmus => cfg.ctx.pmus_slug.clone(),
                Venue::Kalshi => cfg.ctx.kalshi_ticker.clone().unwrap_or_default(),
            };
            (venue, market)
        })
        .collect()
}

struct ReconcileBatch {
    snaps: Vec<Option<MarketEvent>>,
    rate_limited: bool,
}

fn is_rate_limited_err(err: &str) -> bool {
    err.contains("429") || err.contains("1015") || err.contains("Too Many Requests")
}

fn kalshi_reconcile_spacing(cfg: &RuntimeConfig) -> Option<(Duration, Duration)> {
    if cfg.mode == RunMode::Live && cfg.reconcile_interval >= Duration::from_secs(1) {
        Some((Duration::from_millis(250), Duration::from_millis(650)))
    } else {
        None
    }
}

async fn kalshi_get_once_with_429_retry<T: WireTransport>(
    transport: &T,
    req: &HttpWireRequest,
    rl_retry_delay: Duration,
) -> Result<Value, String> {
    match transport.send_request(req).await {
        Ok(v) => Ok(v),
        Err(e) if !rl_retry_delay.is_zero() && is_rate_limited_err(&e) => {
            tokio::time::sleep(rl_retry_delay).await;
            transport.send_request(req).await
        }
        Err(e) => Err(e),
    }
}

fn fetch_reconcile_events<'a, T: WireTransport>(
    targets: Vec<(Venue, String)>,
    transport: &'a T,
    kalshi_spacing: Option<(Duration, Duration)>,
) -> BoxFuture<'a, ReconcileBatch> {
    fetch_reconcile_events_after(Duration::ZERO, targets, transport, kalshi_spacing)
}

fn fetch_reconcile_events_after<'a, T: WireTransport>(
    delay: Duration,
    targets: Vec<(Venue, String)>,
    transport: &'a T,
    kalshi_spacing: Option<(Duration, Duration)>,
) -> BoxFuture<'a, ReconcileBatch> {
    Box::pin(async move {
        if !delay.is_zero() {
            tokio::time::sleep(delay).await;
        }
        let mut snaps = Vec::with_capacity(targets.len());
        let mut rate_limited = false;
        for (venue, market) in targets {
            let (pos_req, bal_req) = reconcile_requests(venue);
            let (pos_res, bal_res) = if venue == Venue::Kalshi {
                let (gap, rl_delay) = kalshi_spacing.unwrap_or((Duration::ZERO, Duration::ZERO));
                match kalshi_get_once_with_429_retry(transport, &pos_req, rl_delay).await {
                    Ok(p) => {
                        if !gap.is_zero() {
                            tokio::time::sleep(gap).await;
                        }
                        (Ok(p), kalshi_get_once_with_429_retry(transport, &bal_req, rl_delay).await)
                    }
                    Err(ep) => (Err(ep), Ok(Value::Null)),
                }
            } else {
                tokio::join!(transport.send_request(&pos_req), transport.send_request(&bal_req))
            };
            let snap = match (pos_res, bal_res) {
                (Ok(p), Ok(b)) => match parse_reconcile_snapshot(venue, &market, wall_ns(), &p, &b) {
                    Ok(ev) => Some(ev),
                    Err(e) => {
                        eprintln!("reconcile_warn: venue={venue:?} parse_err={e}");
                        None
                    }
                },
                (Err(ep), bal_other) => {
                    if is_rate_limited_err(&ep) {
                        rate_limited = true;
                    }
                    if let Err(ref eb) = bal_other {
                        if is_rate_limited_err(eb) {
                            rate_limited = true;
                        }
                    }
                    eprintln!("reconcile_warn: venue={venue:?} positions_err={ep}");
                    None
                }
                (_, Err(eb)) => {
                    if is_rate_limited_err(&eb) {
                        rate_limited = true;
                    }
                    eprintln!("reconcile_warn: venue={venue:?} balances_err={eb}");
                    None
                }
            };
            snaps.push(snap);
        }
        ReconcileBatch { snaps, rate_limited }
    })
}

async fn run_reconcile_pass<T: WireTransport>(
    cfg: &RuntimeConfig,
    transport: &T,
    core: &mut ExecutionCore,
    now: i64,
) -> (CoreAction, bool) {
    let mut act = CoreAction::None;
    let batch = fetch_reconcile_events(venue_targets(cfg), transport, kalshi_reconcile_spacing(cfg)).await;
    // A failed or malformed reconcile yields None and does not refresh the heartbeat; it times out instead.
    for ev in batch.snaps.into_iter().flatten() {
        act = core.on_event(ev);
        if matches!(act, CoreAction::EmergencyKill { .. }) {
            break;
        }
    }
    if act == CoreAction::None {
        act = core.check_reconcile_heartbeat(now);
    }
    (act, batch.rate_limited)
}

async fn halt<T: WireTransport>(cfg: &RuntimeConfig, transport: &T, latch: RiskLatch, why: &'static str) -> HaltReason {
    let outcome = kill_all(cfg, transport, why).await;
    HaltReason::Killed { latch, why, outcome }
}

async fn graceful_shutdown<T: WireTransport>(
    cfg: &RuntimeConfig,
    transport: &T,
    has_resting: bool,
    unconfirmed_why: &'static str,
) -> HaltReason {
    if has_resting {
        let outcome = cancel_and_confirm(cfg, transport).await;
        if !outcome.confirmed {
            write_latch(&cfg.kill_file, unconfirmed_why);
            return HaltReason::Killed { latch: RiskLatch::KilledOperator, why: unconfirmed_why, outcome };
        }
    }
    HaltReason::ChannelClosed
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
    let mut core = ExecutionCore::new(cfg.core, start_ns).with_shock_lock(cfg.shock_lock_file.clone());
    let mut ids = ClientOrderIdGen::new(start_ns as u64 ^ u64::from(std::process::id()));
    if cfg.kill_file.exists() {
        return halt(&cfg, transport, RiskLatch::KilledOperator, "kill_file_present_at_start").await;
    }
    let keep_orders_gw_hot =
        cfg.mode == RunMode::Live && cfg.ctx.primary_venue == Venue::Pmus && !cfg.core.enable_maker && !cfg.core.enable_pair;
    if cfg.mode == RunMode::Live {
        // Seed initial venue cash offset and warm TLS 1.3 + HTTP/2 stream.
        // Retry up to 3 times on transient HTTP hiccups (backing off longer on HTTP 429 / Cloudflare 1015)
        // so startup never arms without a verified baseline.
        let mut last_rate_limited = false;
        for attempt in 0..3u32 {
            if attempt > 0 {
                let backoff = if last_rate_limited { Duration::from_millis(3500) } else { Duration::from_millis(250) };
                tokio::time::sleep(backoff).await;
            }
            let (rec_act, rl) = run_reconcile_pass(&cfg, transport, &mut core, wall_ns()).await;
            last_rate_limited = rl;
            if let CoreAction::EmergencyKill { latch } = rec_act {
                return halt(&cfg, transport, latch, "initial_reconcile_failed").await;
            }
            if core.has_reconcile_baseline() {
                break;
            }
        }
        if !core.has_reconcile_baseline() {
            return halt(&cfg, transport, RiskLatch::KilledReconcileTimeout, "initial_reconcile_failed").await;
        }
    }
    let mut failures = 0u32;
    let mut order_epoch: u64 = 0;
    let mut fast_retried_this_tick = false;
    let mut rec_fut: Option<(u64, BoxFuture<'_, ReconcileBatch>)> = None;
    let mut gw_warm_fut: Option<BoxFuture<'_, ()>> = None;
    let mut kill_tick = tokio::time::interval(cfg.kill_poll_interval);
    kill_tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    let mut rec_tick = tokio::time::interval(cfg.reconcile_interval);
    rec_tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    let mut exit_tick = tokio::time::interval(Duration::from_millis(25));
    exit_tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    let mut gw_warm_tick = tokio::time::interval(cfg.gw_warm_interval);
    gw_warm_tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    kill_tick.tick().await;
    rec_tick.tick().await;
    exit_tick.tick().await;
    gw_warm_tick.tick().await;
    let has_max_run = cfg.max_run.is_some();
    let max_run_sleep = tokio::time::sleep(cfg.max_run.unwrap_or(Duration::from_secs(86_400 * 365)));
    tokio::pin!(max_run_sleep);
    let term = termination();
    tokio::pin!(term);

    loop {
        let action = tokio::select! {
            _ = &mut term => {
                drop(rec_fut);
                drop(gw_warm_fut);
                return graceful_shutdown(&cfg, transport, core.has_resting(), "signal_unconfirmed_cancel").await;
            }
            _ = &mut max_run_sleep, if has_max_run => {
                drop(rec_fut);
                drop(gw_warm_fut);
                return graceful_shutdown(&cfg, transport, core.has_resting(), "max_run_unconfirmed_cancel").await;
            }
            _ = kill_tick.tick() => {
                if cfg.kill_file.exists() {
                    drop(rec_fut);
                    drop(gw_warm_fut);
                    return halt(&cfg, transport, RiskLatch::KilledOperator, "kill_file").await;
                }
                continue;
            }
            _ = exit_tick.tick(), if cfg.core.taker_exit_after_ns > 0 => {
                core.on_event(MarketEvent::TimerTick { ts_ns: wall_ns() })
            }
            _ = rec_tick.tick(), if rec_fut.is_none() => {
                fast_retried_this_tick = false;
                rec_fut = Some((order_epoch, fetch_reconcile_events(venue_targets(&cfg), transport, kalshi_reconcile_spacing(&cfg))));
                continue;
            }
            (started_epoch, batch) = async {
                let (ep, f) = rec_fut.as_mut().expect("guarded by is_some");
                let ep_val = *ep;
                (ep_val, f.await)
            }, if rec_fut.is_some() => {
                rec_fut = None;
                let now = wall_ns();
                if started_epoch == order_epoch {
                    let had_failure = batch.snaps.iter().any(Option::is_none);
                    let mut act = CoreAction::None;
                    for ev in batch.snaps.into_iter().flatten() {
                        act = core.on_event(ev);
                        if matches!(act, CoreAction::EmergencyKill { .. }) {
                            break;
                        }
                    }
                    if act == CoreAction::None {
                        act = core.check_reconcile_heartbeat(now);
                    }
                    if had_failure && act == CoreAction::None && !batch.rate_limited && !fast_retried_this_tick {
                        // Non-429 transient HTTP/gateway hiccup: allow at most ONE fast retry per tick.
                        // On HTTP 429 / Cloudflare 1015, yield until the next scheduled rec_tick so the sliding window drains.
                        fast_retried_this_tick = true;
                        let retry_delay = Duration::from_millis(500).min(cfg.reconcile_interval);
                        rec_fut = Some((
                            order_epoch,
                            fetch_reconcile_events_after(retry_delay, venue_targets(&cfg), transport, kalshi_reconcile_spacing(&cfg)),
                        ));
                    }
                    act
                } else {
                    // Snapshot straddled an in-flight order/fill: discard stale view and resample immediately.
                    rec_fut = Some((order_epoch, fetch_reconcile_events(venue_targets(&cfg), transport, kalshi_reconcile_spacing(&cfg))));
                    let act = core.check_reconcile_heartbeat(now);
                    if act == CoreAction::None {
                        continue;
                    }
                    act
                }
            }
            _ = gw_warm_tick.tick(), if keep_orders_gw_hot && gw_warm_fut.is_none() => {
                let req = open_orders_request(cfg.ctx.primary_venue, &cfg.ctx);
                gw_warm_fut = Some(Box::pin(async move {
                    let _ = transport.send_request(&req).await;
                }));
                continue;
            }
            () = async {
                gw_warm_fut.as_mut().expect("guarded by is_some").await;
            }, if gw_warm_fut.is_some() => {
                gw_warm_fut = None;
                continue;
            }
            ev = rx.recv() => match ev {
                None => {
                    drop(rec_fut);
                    drop(gw_warm_fut);
                    if core.has_resting() {
                        return halt(&cfg, transport, RiskLatch::KilledOperator, "market_data_closed_with_orders_resting").await;
                    }
                    return HaltReason::ChannelClosed;
                }
                Some(ev) => core.on_event(ev),
            },
        };
        if let CoreAction::EmergencyKill { latch } = action {
            drop(rec_fut);
            drop(gw_warm_fut);
            return halt(&cfg, transport, latch, "risk_latch").await;
        }
        let is_opening_taker = matches!(action, CoreAction::PlaceTaker(_)) && core.internal_pos.abs() < 1e-6;
        cfg.ctx.inv_up = core.internal_pos;
        let batch = translate_action(action, &mut ids, &cfg.ctx);
        for cmd in batch.iter() {
            let Some(req) = encode_wire_request(cmd, &cfg.ctx, wall_ns()) else { continue };
            order_epoch = order_epoch.wrapping_add(1);
            let res = transport.send_request(&req).await;
            order_epoch = order_epoch.wrapping_add(1);
            match res {
                Ok(resp) => {
                    failures = 0;
                    match cmd {
                        VenueWireCommand::PmusOrder { intent, limit_c, .. } => {
                            if let Some(fill_ev) = parse_pmus_order_fill(intent, limit_c, wall_ns(), &resp) {
                                let _ = core.on_event(fill_ev);
                                cfg.ctx.inv_up = core.internal_pos;
                            } else if is_opening_taker {
                                core.on_taker_ioc_unfilled();
                            }
                        }
                        VenueWireCommand::KalshiOrder { buy, limit_c, .. } => {
                            if let Some(fill_ev) = parse_kalshi_order_fill(buy, limit_c, wall_ns(), &resp) {
                                let _ = core.on_event(fill_ev);
                                cfg.ctx.inv_up = core.internal_pos;
                            } else if is_opening_taker {
                                core.on_taker_ioc_unfilled();
                            }
                        }
                        VenueWireCommand::CancelAll { .. } => {}
                    }
                }
                Err(e) => {
                    if is_opening_taker {
                        core.on_taker_ioc_unfilled();
                    }
                    failures += 1;
                    eprintln!("request failed ({failures}/{}): {} {}: {e}", cfg.max_send_failures, req.method, req.path);
                    if failures >= cfg.max_send_failures {
                        core.kill(RiskLatch::KilledTransport);
                        drop(rec_fut);
                        drop(gw_warm_fut);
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

    struct StraddleReconcileMock {
        slug: String,
        get_delay: Duration,
        venue_pos: Mutex<f64>,
        venue_cash: Mutex<f64>,
        order_sent_at: Mutex<Option<std::time::Instant>>,
        orders_sent: AtomicUsize,
        reconcile_gets: AtomicUsize,
    }

    impl WireTransport for StraddleReconcileMock {
        fn send_request<'a>(&'a self, req: &'a HttpWireRequest) -> BoxFuture<'a, Result<Value, String>> {
            let r = req.clone();
            Box::pin(async move {
                if r.method == "POST" && r.path == "/v1/orders" {
                    *self.order_sent_at.lock().unwrap() = Some(std::time::Instant::now());
                    self.orders_sent.fetch_add(1, Ordering::SeqCst);
                    *self.venue_pos.lock().unwrap() += 10.0;
                    *self.venue_cash.lock().unwrap() -= 5.05;
                    return Ok(json!({
                        "executions": [{
                            "cumQuantity": "10",
                            "lastShares": "10",
                            "lastPx": {"value": "0.50"}
                        }]
                    }));
                }
                if r.path == "/v1/orders/open/cancel" {
                    return Ok(json!({"canceledOrderIds": []}));
                }
                if r.method == "GET" && r.path == "/v1/portfolio/positions" {
                    let pos_at_start = *self.venue_pos.lock().unwrap();
                    self.reconcile_gets.fetch_add(1, Ordering::SeqCst);
                    tokio::time::sleep(self.get_delay).await;
                    if pos_at_start.abs() < 1e-9 {
                        return Ok(json!({"positions": {}, "eof": true}));
                    }
                    return Ok(json!({
                        "positions": { self.slug.clone(): { "netPositionDecimal": pos_at_start.to_string() } },
                        "eof": true
                    }));
                }
                if r.method == "GET" && r.path == "/v1/account/balances" {
                    let cash_at_start = *self.venue_cash.lock().unwrap();
                    tokio::time::sleep(self.get_delay).await;
                    return Ok(json!({"balances": [{"buyingPower": format!("{cash_at_start:.4}")}]}));
                }
                Ok(json!({}))
            })
        }
    }

    #[tokio::test]
    async fn slow_reconcile_does_not_stall_taker_or_false_kill_on_straddle() {
        let d = tmp("straddle");
        let mut c = cfg(&d);
        c.core.enable_taker = true;
        c.core.taker.max_qty = 10.0;
        c.core.taker.max_inventory = 10.0;
        c.reconcile_interval = Duration::from_millis(10);
        c.max_run = Some(Duration::from_millis(320));
        let t = StraddleReconcileMock {
            slug: c.ctx.pmus_slug.clone(),
            get_delay: Duration::from_millis(120),
            venue_pos: Mutex::new(0.0),
            venue_cash: Mutex::new(100.0),
            order_sent_at: Mutex::new(None),
            orders_sent: AtomicUsize::new(0),
            reconcile_gets: AtomicUsize::new(0),
        };
        let (tx, rx) = mpsc::channel::<MarketEvent>(16);
        let now = wall_ns();
        let fair_sent_at = std::sync::Arc::new(Mutex::new(None));
        let fair_sent_bg = std::sync::Arc::clone(&fair_sent_at);
        let slug_tx = tx.clone();
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(25)).await;
            let _ = slug_tx
                .send(MarketEvent::PmusBook {
                    ts_ns: wall_ns(),
                    seq: 1,
                    book: BookTop { best_bid_c: 48.0, best_ask_c: 50.0, bid_size: 100.0, ask_size: 100.0 },
                })
                .await;
            *fair_sent_bg.lock().unwrap() = Some(std::time::Instant::now());
            let _ = slug_tx
                .send(MarketEvent::FairTick {
                    ts_ns: wall_ns(),
                    spine: SpineInput {
                        brti_fair_up: 0.58,
                        delta_meta_logit: 0.0,
                        delta_kalshi_logit: 0.0,
                        delta_perp_logit: 0.0,
                        tte_s: 200.0,
                        oracle_basis_abs_c: 0.0,
                    },
                })
                .await;
            tokio::time::sleep(Duration::from_millis(350)).await;
        });

        let res = run_event_loop(c.clone(), &t, rx, now).await;
        assert_eq!(res, HaltReason::ChannelClosed, "straddling reconcile must not false-kill");
        assert!(!c.kill_file.exists());
        assert_eq!(t.orders_sent.load(Ordering::SeqCst), 1);
        assert!(t.reconcile_gets.load(Ordering::SeqCst) >= 2, "must resample after discarding straddled snapshot");
        let t_fair = fair_sent_at.lock().unwrap().expect("fair sent");
        let t_order = t.order_sent_at.lock().unwrap().expect("order sent");
        let dispatch_ms = t_order.saturating_duration_since(t_fair).as_millis();
        assert!(dispatch_ms < 45, "order dispatch stalled during slow reconcile: {dispatch_ms}ms");
        let _ = std::fs::remove_dir_all(&d);
    }

    #[tokio::test]
    async fn idle_position_drift_still_latches_kill() {
        let d = tmp("idle-drift");
        let mut c = cfg(&d);
        c.reconcile_interval = Duration::from_millis(15);
        c.max_run = Some(Duration::from_millis(250));
        let t = StraddleReconcileMock {
            slug: c.ctx.pmus_slug.clone(),
            get_delay: Duration::from_millis(5),
            venue_pos: Mutex::new(5.0),
            venue_cash: Mutex::new(100.0),
            order_sent_at: Mutex::new(None),
            orders_sent: AtomicUsize::new(0),
            reconcile_gets: AtomicUsize::new(0),
        };
        let (_tx, rx) = mpsc::channel::<MarketEvent>(4);
        assert!(matches!(run_event_loop(c, &t, rx, wall_ns()).await, HaltReason::Killed { latch: RiskLatch::KilledPositionDrift, .. }));
        let _ = std::fs::remove_dir_all(&d);
    }

    struct FlakyReconcileMock {
        calls: AtomicUsize,
    }

    impl WireTransport for FlakyReconcileMock {
        fn send_request<'a>(&'a self, r: &'a HttpWireRequest) -> BoxFuture<'a, Result<Value, String>> {
            Box::pin(async move {
                if r.method == "GET" && r.path.contains("positions") {
                    let n = self.calls.fetch_add(1, Ordering::SeqCst);
                    // Fail first startup GET and first in-loop GET, then succeed.
                    if n == 0 || n == 2 {
                        return Err("transient 502".into());
                    }
                    return Ok(json!({"positions": {}, "eof": true}));
                }
                if r.method == "GET" {
                    return Ok(json!({"balances": [{"buyingPower": "75.00"}]}));
                }
                Ok(json!({"canceledOrderIds": []}))
            })
        }
    }

    #[tokio::test]
    async fn transient_reconcile_hiccup_retries_fast_without_false_kill() {
        let d = tmp("flaky-rec");
        let mut c = cfg(&d);
        c.mode = RunMode::Live;
        c.reconcile_interval = Duration::from_millis(40);
        c.max_run = Some(Duration::from_millis(420));
        let t = FlakyReconcileMock { calls: AtomicUsize::new(0) };
        let (_tx, rx) = mpsc::channel::<MarketEvent>(4);
        let res = run_event_loop(c.clone(), &t, rx, wall_ns()).await;
        assert_eq!(res, HaltReason::ChannelClosed, "transient reconcile GET error must retry cleanly");
        assert!(!c.kill_file.exists());
        assert!(t.calls.load(Ordering::SeqCst) >= 4, "expected startup retry + fast in-loop retry");
        let _ = std::fs::remove_dir_all(&d);
    }

    struct RateLimitedReconcileMock {
        calls: AtomicUsize,
    }

    impl WireTransport for RateLimitedReconcileMock {
        fn send_request<'a>(&'a self, r: &'a HttpWireRequest) -> BoxFuture<'a, Result<Value, String>> {
            Box::pin(async move {
                if r.method == "GET" && r.path.contains("positions") {
                    let n = self.calls.fetch_add(1, Ordering::SeqCst);
                    // Succeed on startup (n == 0), return Cloudflare 429/1015 on first in-loop tick (n == 1), then succeed.
                    if n == 1 {
                        return Err("http 429 Too Many Requests: error code: 1015".into());
                    }
                    return Ok(json!({"positions": {}, "eof": true}));
                }
                if r.method == "GET" {
                    return Ok(json!({"balances": [{"buyingPower": "75.00"}]}));
                }
                Ok(json!({"canceledOrderIds": []}))
            })
        }
    }

    #[tokio::test]
    async fn rate_limited_reconcile_backs_off_without_retry_storm() {
        let d = tmp("rl-rec");
        let mut c = cfg(&d);
        c.mode = RunMode::Live;
        c.reconcile_interval = Duration::from_millis(80);
        c.max_run = Some(Duration::from_millis(210));
        let t = RateLimitedReconcileMock { calls: AtomicUsize::new(0) };
        let (_tx, rx) = mpsc::channel::<MarketEvent>(4);
        let res = run_event_loop(c.clone(), &t, rx, wall_ns()).await;
        assert_eq!(res, HaltReason::ChannelClosed);
        assert!(!c.kill_file.exists());
        // Startup (1) + tick@80ms (429, no fast retry!) + tick@160ms (ok) => strictly 3 calls, never a spin storm.
        let total = t.calls.load(Ordering::SeqCst);
        assert!((3..=4).contains(&total), "429 must not trigger a fast-retry storm, got {total} calls");
        let _ = std::fs::remove_dir_all(&d);
    }

    struct KalshiLiveLoopMock {
        cash_cents: Mutex<i64>,
        pos_fp: Mutex<f64>,
        orders: Mutex<Vec<HttpWireRequest>>,
    }

    impl WireTransport for KalshiLiveLoopMock {
        fn send_request<'a>(&'a self, r: &'a HttpWireRequest) -> BoxFuture<'a, Result<Value, String>> {
            let req = r.clone();
            Box::pin(async move {
                if req.venue != Venue::Kalshi {
                    return Err("unexpected non-Kalshi request".into());
                }
                if req.method == "POST" && req.path == "/trade-api/v2/portfolio/events/orders" {
                    self.orders.lock().unwrap().push(req);
                    // Fill 25 YES @ $0.70, fee = ceil(0.07 * 25 * 0.70 * 0.30 * 100)/100 = $0.37 ($17.87 total debit).
                    *self.pos_fp.lock().unwrap() = 25.0;
                    *self.cash_cents.lock().unwrap() = 48_213;
                    return Ok(json!({
                        "order_id": "k-ord-1",
                        "fill_count": "25.00",
                        "remaining_count": "0.00",
                        "average_fill_price": "0.7000",
                        "average_fee_paid": "0.0148"
                    }));
                }
                if req.method == "DELETE" && req.path == "/trade-api/v2/portfolio/events/orders" {
                    return Ok(json!({}));
                }
                if req.path.starts_with("/trade-api/v2/portfolio/orders") {
                    return Ok(json!({"orders": []}));
                }
                if req.path.starts_with("/trade-api/v2/portfolio/positions") {
                    let p = *self.pos_fp.lock().unwrap();
                    return Ok(json!({"market_positions": [{"ticker": "KXBTC15M-MOCK", "position_fp": format!("{p:.2}")}]}));
                }
                if req.path.starts_with("/trade-api/v2/portfolio/balance") {
                    return Ok(json!({"balance": *self.cash_cents.lock().unwrap()}));
                }
                Ok(json!({}))
            })
        }
    }

    #[tokio::test]
    async fn kalshi_event_loop_executes_and_reconciles_cleanly() {
        let d = tmp("kalshi-loop");
        let mut c = cfg(&d);
        c.mode = RunMode::Live;
        c.ctx.primary_venue = Venue::Kalshi;
        c.ctx.kalshi_ticker = Some("KXBTC15M-MOCK".into());
        c.core.primary_venue = Venue::Kalshi;
        c.core.enable_taker = true;
        c.core.taker.use_kalshi_fees = true;
        c.core.taker.adverse_buffer_c = 4.0;
        c.core.taker.max_qty = 25.0;
        c.core.taker.max_inventory = 25.0;
        c.core.taker.min_entry_c = 52.0;
        c.core.taker.max_entry_c = 88.0;
        c.reconcile_interval = Duration::from_millis(30);
        c.max_run = Some(Duration::from_millis(180));

        let t = std::sync::Arc::new(KalshiLiveLoopMock {
            cash_cents: Mutex::new(50_000),
            pos_fp: Mutex::new(0.0),
            orders: Mutex::new(Vec::new()),
        });
        let (tx, rx) = mpsc::channel::<MarketEvent>(8);
        let c_run = c.clone();
        let t_run = t.clone();
        let h = tokio::spawn(async move { run_event_loop(c_run, t_run.as_ref(), rx, wall_ns()).await });
        tokio::time::sleep(Duration::from_millis(20)).await;
        let now = wall_ns();
        tx.send(MarketEvent::KalshiPrimaryBook {
            ts_ns: now,
            seq: 1,
            book: BookTop { best_bid_c: 68.0, best_ask_c: 70.0, bid_size: 40.0, ask_size: 40.0 },
        })
        .await
        .unwrap();
        tx.send(MarketEvent::DirectedFairTick {
            ts_ns: now + 1000,
            spine: SpineInput {
                brti_fair_up: 0.78,
                delta_meta_logit: 0.0,
                delta_kalshi_logit: 0.0,
                delta_perp_logit: 0.0,
                tte_s: 200.0,
                oracle_basis_abs_c: 0.0,
            },
            allowed_side: crate::engines::Side::BuyUp,
            impulse_delta_c: 8.0,
        })
        .await
        .unwrap();
        let res = h.await.unwrap();
        assert_eq!(res, HaltReason::ChannelClosed);
        assert_eq!(t.orders.lock().unwrap().len(), 1);
        assert!(!c.kill_file.exists());
        let _ = std::fs::remove_dir_all(&d);
    }

    struct KalshiRateLimitShortCircuitMock {
        pos_calls: AtomicUsize,
        bal_calls: AtomicUsize,
        orders_calls: AtomicUsize,
        paths: Mutex<Vec<String>>,
    }

    impl WireTransport for KalshiRateLimitShortCircuitMock {
        fn send_request<'a>(&'a self, r: &'a HttpWireRequest) -> BoxFuture<'a, Result<Value, String>> {
            let path = r.path.clone();
            Box::pin(async move {
                self.paths.lock().unwrap().push(path.clone());
                if path.starts_with("/trade-api/v2/portfolio/orders") {
                    self.orders_calls.fetch_add(1, Ordering::SeqCst);
                    return Ok(json!({"orders": []}));
                }
                if path.starts_with("/trade-api/v2/portfolio/positions") {
                    let n = self.pos_calls.fetch_add(1, Ordering::SeqCst);
                    if n == 1 {
                        return Err("http 429 Too Many Requests".into());
                    }
                    return Ok(json!({"market_positions": []}));
                }
                if path.starts_with("/trade-api/v2/portfolio/balance") {
                    self.bal_calls.fetch_add(1, Ordering::SeqCst);
                    return Ok(json!({"balance": 5902}));
                }
                Ok(json!({}))
            })
        }
    }

    #[tokio::test]
    async fn kalshi_reconcile_short_circuits_on_429_and_skips_gw_warm() {
        let d = tmp("kalshi-rl-short");
        let mut c = cfg(&d);
        c.mode = RunMode::Live;
        c.ctx.primary_venue = Venue::Kalshi;
        c.ctx.kalshi_ticker = Some("KXBTC15M-MOCK".into());
        c.core.primary_venue = Venue::Kalshi;
        c.reconcile_interval = Duration::from_millis(45);
        c.gw_warm_interval = Duration::from_millis(20);
        c.core.reconcile_timeout_ns = 1_000_000_000;
        c.max_run = Some(Duration::from_millis(140));
        let t = KalshiRateLimitShortCircuitMock {
            pos_calls: AtomicUsize::new(0),
            bal_calls: AtomicUsize::new(0),
            orders_calls: AtomicUsize::new(0),
            paths: Mutex::new(Vec::new()),
        };
        let (_tx, rx) = mpsc::channel::<MarketEvent>(4);
        let res = run_event_loop(c.clone(), &t, rx, wall_ns()).await;
        assert_eq!(res, HaltReason::ChannelClosed);
        assert!(!c.kill_file.exists());
        assert_eq!(t.orders_calls.load(Ordering::SeqCst), 0, "Kalshi must not spam gw_warm open-orders GET");
        let pos_n = t.pos_calls.load(Ordering::SeqCst);
        let bal_n = t.bal_calls.load(Ordering::SeqCst);
        assert!(pos_n >= 2, "expected >=2 position polls, got {pos_n}");
        assert_eq!(bal_n, pos_n - 1, "429 on positions must skip immediate balance GET");
        let _ = std::fs::remove_dir_all(&d);
    }

    #[tokio::test]
    async fn graceful_shutdown_cancels_resting_without_writing_kill_latch() {
        let d = tmp("graceful-sig");
        let c = cfg(&d);
        let ok_t = Mock { resting_until_attempt: 1, ..Mock::new() };
        assert_eq!(graceful_shutdown(&c, &ok_t, false, "signal_unconfirmed_cancel").await, HaltReason::ChannelClosed);
        assert_eq!(ok_t.cancels_seen.load(Ordering::SeqCst), 0);
        assert!(!c.kill_file.exists());

        assert_eq!(graceful_shutdown(&c, &ok_t, true, "signal_unconfirmed_cancel").await, HaltReason::ChannelClosed);
        assert!(ok_t.cancels_seen.load(Ordering::SeqCst) >= 1);
        assert!(!c.kill_file.exists(), "confirmed signal shutdown must not write permanent KILL latch");

        let bad_t = Mock { fail_cancels: 100, ..Mock::new() };
        assert!(matches!(
            graceful_shutdown(&c, &bad_t, true, "signal_unconfirmed_cancel").await,
            HaltReason::Killed { why: "signal_unconfirmed_cancel", .. }
        ));
        assert!(c.kill_file.exists(), "unconfirmed cancel on shutdown must write KILL latch");
        let _ = std::fs::remove_dir_all(&d);
    }

    struct KalshiBalanceBurst429Mock {
        bal_calls: AtomicUsize,
    }

    impl WireTransport for KalshiBalanceBurst429Mock {
        fn send_request<'a>(&'a self, r: &'a HttpWireRequest) -> BoxFuture<'a, Result<Value, String>> {
            let path = r.path.clone();
            Box::pin(async move {
                if path.starts_with("/trade-api/v2/portfolio/positions") {
                    return Ok(json!({"market_positions": []}));
                }
                if path.starts_with("/trade-api/v2/portfolio/balance") {
                    let n = self.bal_calls.fetch_add(1, Ordering::SeqCst);
                    if n == 0 {
                        return Err("http 429 Too Many Requests".into());
                    }
                    return Ok(json!({"balance": 5902}));
                }
                Ok(json!({}))
            })
        }
    }

    #[tokio::test]
    async fn kalshi_spaced_reconcile_absorbs_single_429_burst_cleanly() {
        let t = KalshiBalanceBurst429Mock { bal_calls: AtomicUsize::new(0) };
        let batch = fetch_reconcile_events_after(
            Duration::ZERO,
            vec![(Venue::Kalshi, "KXBTC15M-MOCK".into())],
            &t,
            Some((Duration::from_millis(5), Duration::from_millis(5))),
        )
        .await;
        assert!(!batch.rate_limited);
        assert_eq!(batch.snaps.len(), 1);
        assert_eq!(t.bal_calls.load(Ordering::SeqCst), 2);
        match batch.snaps[0] {
            Some(MarketEvent::ReconcileSnapshot { venue_cash_usd, .. }) => {
                assert!((venue_cash_usd - 59.02).abs() < 1e-6);
            }
            ref other => panic!("expected parsed ReconcileSnapshot, got {other:?}"),
        }
    }
}
