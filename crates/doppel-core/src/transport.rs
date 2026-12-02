//! Venue wire formats: [`VenueWireCommand`] -> HTTP request, venue JSON -> reconciliation numbers.
//!
//! Written against the public docs read 2026-11-30 (audit H2; `evidence/2026-11-30-v4-audit/README.md`):
//! - PM US `docs.polymarket.us`: `POST /v1/orders` (intent, tif, `participateDontInitiate`, an
//!   `Idempotency-Key` header; `clientOrderId` is not a request field), `POST /v1/orders/open/cancel`
//!   with `slugs`, `GET /v1/account/balances` (`balances[].buyingPower`), `GET /v1/portfolio/positions`
//!   (a map of slug -> position, `netPositionDecimal`, paginated by `nextCursor`/`eof`).
//! - Kalshi `docs.kalshi.com`: `POST /trade-api/v2/portfolio/events/orders` (the legacy
//!   `/portfolio/orders` writes return 410), with `side` bid/ask on the YES leg, `count` and `price` as
//!   fixed-point strings and a required `self_trade_prevention_type`; `DELETE
//!   /trade-api/v2/portfolio/events/orders` cancels every resting order; positions in
//!   `market_positions[].position_fp`, balance in cents.
//! - Neither venue documents a REST heartbeat or cancel-on-disconnect, so there is none here; resting
//!   orders carry an expiry instead (`TimeInForce::PostOnlyTtl`).
//!
//! UNVERIFIED (documented field, format not shown in the docs; must be checked against the venue before
//! any live maker use): the PM US `goodTillTime` string format and Kalshi `expiration_time` on a
//! `good_till_canceled` order. (`GET /trade-api/v2/portfolio/orders?status=resting` verified live
//! 2026-12-02 returning `200 {"cursor":"","orders":[]}`.)

use serde_json::{json, Value};

use crate::engines::Side;
use crate::fair_spine::{kalshi_taker_fee_usd, round_cent_half_even, PMUS_BASE_TAKER_COEF};
use crate::runner::MarketEvent;
use crate::venue_oms::{PmusIntent, TimeInForce, Venue, VenueWireCommand, WireCtx};

pub const PMUS_REST_BASE: &str = "https://api.polymarket.us";
pub const KALSHI_REST_BASE: &str = "https://api.elections.kalshi.com";
pub const KALSHI_TRADE_REST_BASE: &str = "https://external-api.kalshi.com";

#[derive(Clone, Debug, PartialEq)]
pub struct HttpWireRequest {
    pub venue: Venue,
    pub method: &'static str,
    pub path: String,
    pub body: Value,
    pub headers: Vec<(&'static str, String)>,
}

fn dollars(c: f64) -> String {
    format!("{:.4}", (c / 100.0).clamp(0.0001, 0.9999))
}

fn pmus_dollars(c: f64) -> String {
    let cents = c.round().clamp(1.0, 99.0);
    format!("{:.2}", cents / 100.0)
}

fn rfc3339_utc(ns: i64) -> String {
    let secs = ns.div_euclid(1_000_000_000);
    let ms = ns.rem_euclid(1_000_000_000) / 1_000_000;
    let days = secs.div_euclid(86_400);
    let sod = secs.rem_euclid(86_400);
    // civil-from-days (Howard Hinnant)
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = yoe + era * 400 + i64::from(m <= 2);
    format!("{y:04}-{m:02}-{d:02}T{:02}:{:02}:{:02}.{ms:03}Z", sod / 3600, sod % 3600 / 60, sod % 60)
}

/// One wire command -> one HTTP request. `None` when the command needs a market id `ctx` does not have.
pub fn encode_wire_request(cmd: VenueWireCommand, ctx: &WireCtx, now_ns: i64) -> Option<HttpWireRequest> {
    Some(match cmd {
        VenueWireCommand::PmusOrder { client_order_id, intent, limit_c, qty, tif } => {
            let intent_s = match intent {
                PmusIntent::BuyLong => "ORDER_INTENT_BUY_LONG",
                PmusIntent::SellLong => "ORDER_INTENT_SELL_LONG",
                PmusIntent::BuyShort => "ORDER_INTENT_BUY_SHORT",
                PmusIntent::SellShort => "ORDER_INTENT_SELL_SHORT",
            };
            let mut body = json!({
                "marketSlug": ctx.pmus_slug,
                "intent": intent_s,
                "type": "ORDER_TYPE_LIMIT",
                "price": { "value": pmus_dollars(limit_c), "currency": "USD" },
                "quantity": (qty * 100.0).floor() / 100.0,
            });
            match tif {
                TimeInForce::Ioc => {
                    body["tif"] = json!("TIME_IN_FORCE_IMMEDIATE_OR_CANCEL");
                    body["participateDontInitiate"] = json!(false);
                    body["synchronousExecution"] = json!(true);
                }
                TimeInForce::PostOnlyTtl { ttl_s } => {
                    body["tif"] = json!("TIME_IN_FORCE_GOOD_TILL_DATE");
                    body["goodTillTime"] = json!(rfc3339_utc(now_ns + i64::from(ttl_s) * 1_000_000_000));
                    body["participateDontInitiate"] = json!(true);
                }
            }
            HttpWireRequest {
                venue: Venue::Pmus,
                method: "POST",
                path: "/v1/orders".into(),
                body,
                headers: vec![("Idempotency-Key", client_order_id.to_wire_string())],
            }
        }
        VenueWireCommand::KalshiOrder { client_order_id, buy, limit_c, qty, tif } => {
            let ticker = ctx.kalshi_ticker.clone()?;
            let mut body = json!({
                "ticker": ticker,
                "side": if buy { "bid" } else { "ask" },
                // fixed-point, 2 decimals, minimum 0.01: never rounded up to a whole contract (audit P13)
                "count": format!("{:.2}", (qty * 100.0).floor() / 100.0),
                "price": dollars(limit_c),
                "self_trade_prevention_type": "taker_at_cross",
                "client_order_id": client_order_id.to_wire_string(),
            });
            match tif {
                TimeInForce::Ioc => {
                    body["time_in_force"] = json!("immediate_or_cancel");
                    body["post_only"] = json!(false);
                }
                TimeInForce::PostOnlyTtl { ttl_s } => {
                    body["time_in_force"] = json!("good_till_canceled");
                    body["post_only"] = json!(true);
                    body["expiration_time"] = json!(now_ns / 1_000_000_000 + i64::from(ttl_s));
                }
            }
            HttpWireRequest {
                venue: Venue::Kalshi,
                method: "POST",
                path: "/trade-api/v2/portfolio/events/orders".into(),
                body,
                headers: vec![],
            }
        }
        VenueWireCommand::CancelAll { venue: Venue::Pmus } => HttpWireRequest {
            venue: Venue::Pmus,
            method: "POST",
            path: "/v1/orders/open/cancel".into(),
            body: json!({ "slugs": [ctx.pmus_slug] }),
            headers: vec![],
        },
        VenueWireCommand::CancelAll { venue: Venue::Kalshi } => HttpWireRequest {
            venue: Venue::Kalshi,
            method: "DELETE",
            path: "/trade-api/v2/portfolio/events/orders".into(),
            body: Value::Null,
            headers: vec![],
        },
    })
}

/// The two GETs a reconciliation needs: (positions, balance).
pub fn reconcile_requests(venue: Venue) -> (HttpWireRequest, HttpWireRequest) {
    let get = |path: &str| HttpWireRequest { venue, method: "GET", path: path.into(), body: Value::Null, headers: vec![] };
    match venue {
        Venue::Pmus => (get("/v1/portfolio/positions"), get("/v1/account/balances")),
        Venue::Kalshi => (get("/trade-api/v2/portfolio/positions"), get("/trade-api/v2/portfolio/balance")),
    }
}

/// The request whose answer says how many orders still rest, used to confirm a kill.
/// PM US: cancel again; an empty `canceledOrderIds` means nothing was left. Kalshi: list resting orders (verified live 2026-12-02).
pub fn open_orders_request(venue: Venue, ctx: &WireCtx) -> HttpWireRequest {
    match venue {
        Venue::Pmus => HttpWireRequest {
            venue,
            method: "POST",
            path: "/v1/orders/open/cancel".into(),
            body: json!({ "slugs": [ctx.pmus_slug] }),
            headers: vec![],
        },
        Venue::Kalshi => HttpWireRequest {
            venue,
            method: "GET",
            path: "/trade-api/v2/portfolio/orders?status=resting".into(),
            body: Value::Null,
            headers: vec![],
        },
    }
}

pub fn parse_open_orders(venue: Venue, v: &Value) -> Result<usize, &'static str> {
    match venue {
        Venue::Pmus => v.get("canceledOrderIds").and_then(|a| a.as_array()).map(|a| a.len()).ok_or("missing canceledOrderIds"),
        Venue::Kalshi => v.get("orders").and_then(|a| a.as_array()).map(|a| a.len()).ok_or("missing orders"),
    }
}

fn num(v: &Value) -> Option<f64> {
    v.as_f64().or_else(|| v.as_str().and_then(|s| s.parse::<f64>().ok())).filter(|x| x.is_finite())
}

/// Venue positions + balance JSON -> a reconciliation event. Malformed or incomplete input is an
/// error, never a zero (a parse failure must not look like a flat book).
pub fn parse_reconcile_snapshot(
    venue: Venue,
    market_id: &str,
    ts_ns: i64,
    positions: &Value,
    balance: &Value,
) -> Result<MarketEvent, &'static str> {
    let (venue_pos, venue_cash_usd) = match venue {
        Venue::Pmus => {
            let cash = balance
                .get("balances")
                .and_then(|b| b.as_array())
                .and_then(|a| a.first())
                .and_then(|row| row.get("buyingPower"))
                .and_then(num)
                .ok_or("missing balances[0].buyingPower")?;
            if positions.get("eof").and_then(|e| e.as_bool()) == Some(false) {
                return Err("positions are paginated and only the first page was read");
            }
            let map = positions.get("positions").and_then(|p| p.as_object()).ok_or("missing positions map")?;
            let pos = match map.get(market_id) {
                None => 0.0,
                Some(row) => {
                    row.get("netPositionDecimal").or_else(|| row.get("netPosition")).and_then(num).ok_or("malformed netPositionDecimal")?
                }
            };
            (pos, cash)
        }
        Venue::Kalshi => {
            let cash = balance.get("balance").and_then(num).map(|c| c / 100.0).ok_or("missing balance")?;
            let arr = positions.get("market_positions").and_then(|p| p.as_array()).ok_or("missing market_positions")?;
            let mut pos = 0.0;
            for row in arr.iter().filter(|r| r.get("ticker").and_then(|t| t.as_str()) == Some(market_id)) {
                pos += row.get("position_fp").or_else(|| row.get("position")).and_then(num).ok_or("malformed position_fp")?;
            }
            (pos, cash)
        }
    };
    Ok(MarketEvent::ReconcileSnapshot { ts_ns, venue, venue_pos, venue_cash_usd })
}

/// Parse an immediate fill from a PM US `POST /v1/orders` JSON response into [`MarketEvent::Fill`].
/// Returns `None` when the order rested or filled zero quantity (e.g. shadow mode or IOC miss).
pub fn parse_pmus_order_fill(intent: PmusIntent, limit_c: f64, ts_ns: i64, resp: &Value) -> Option<MarketEvent> {
    let root = resp.get("order").unwrap_or(resp);
    let mut qty =
        root.get("cumQuantity").or_else(|| root.get("filledQuantity")).or_else(|| root.get("filled_quantity")).and_then(num).unwrap_or(0.0);
    let mut avg_px_usd = root
        .get("avgPx")
        .and_then(|p| p.get("value").or(Some(p)))
        .or_else(|| root.get("avgPrice").and_then(|p| p.get("value").or(Some(p))))
        .and_then(num);
    let mut exec_fee_usd: Option<f64> = None;
    if qty <= 0.0 {
        if let Some(execs) = resp.get("executions").or_else(|| root.get("executions")).and_then(|e| e.as_array()) {
            let mut max_cum_q = 0.0f64;
            let mut sum_last_q = 0.0f64;
            let mut sum_pq = 0.0f64;
            let mut last_px = None;
            let mut order_avg_px = None;
            let mut max_comm_total = 0.0f64;
            let mut sum_comm = 0.0f64;
            for ex in execs {
                let ord = ex.get("order");
                if let Some(cq) = ex.get("cumQuantity").or_else(|| ord.and_then(|o| o.get("cumQuantity"))).and_then(num) {
                    if cq > max_cum_q {
                        max_cum_q = cq;
                    }
                }
                if let Some(ap) = ord
                    .and_then(|o| o.get("avgPx").or_else(|| o.get("avgPrice")))
                    .and_then(|v| v.get("value").or(Some(v)))
                    .and_then(num)
                    .filter(|&x| x > 0.0)
                {
                    order_avg_px = Some(ap);
                }
                if let Some(ct) = ord
                    .and_then(|o| o.get("commissionNotionalTotalCollected"))
                    .and_then(|v| v.get("value").or(Some(v)))
                    .and_then(num)
                    .filter(|&x| x > 0.0)
                {
                    if ct > max_comm_total {
                        max_comm_total = ct;
                    }
                }
                if let Some(c) =
                    ex.get("commissionNotionalCollected").and_then(|v| v.get("value").or(Some(v))).and_then(num).filter(|&x| x > 0.0)
                {
                    sum_comm += c;
                }
                let lq = ex.get("lastShares").or_else(|| ex.get("quantity")).and_then(num).unwrap_or(0.0);
                let p = ex.get("lastPx").and_then(|v| v.get("value").or(Some(v))).and_then(num).filter(|&x| x > 0.0);
                if let Some(px) = p {
                    last_px = Some(px);
                }
                if lq > 0.0 {
                    sum_last_q += lq;
                    if let Some(px) = p {
                        sum_pq += px * lq;
                    }
                }
            }
            qty = if max_cum_q > 0.0 { max_cum_q } else { sum_last_q };
            if order_avg_px.is_some() {
                avg_px_usd = order_avg_px;
            } else if sum_last_q > 0.0 && sum_pq > 0.0 {
                avg_px_usd = Some(sum_pq / sum_last_q);
            } else if avg_px_usd.is_none() {
                avg_px_usd = last_px;
            }
            if max_comm_total > 0.0 {
                exec_fee_usd = Some(max_comm_total);
            } else if sum_comm > 0.0 {
                exec_fee_usd = Some(sum_comm);
            }
        }
    }
    if !(qty.is_finite() && qty > 0.0) {
        return None;
    }
    let fill_up_c = avg_px_usd.map(|p| if p <= 1.0 { p * 100.0 } else { p }).unwrap_or(limit_c).clamp(0.01, 99.99);
    // Per `docs.polymarket.us`, `avgPx` and `lastPx` are ALWAYS expressed on the YES (Up) side baseline.
    let (side, price_up_c) = match intent {
        PmusIntent::BuyLong => (Side::BuyUp, fill_up_c),
        PmusIntent::SellLong => (Side::SellUp, fill_up_c),
        PmusIntent::BuyShort => (Side::SellUp, fill_up_c),
        PmusIntent::SellShort => (Side::BuyUp, fill_up_c),
    };
    // PM US deducts the upfront billed fee (0.0695, cent-half-even rounded) from buyingPower; the 70% API
    // rebate is credited separately. Booking the upfront billed fee keeps cash reconciliation exact.
    // Note `p * (1 - p)` is symmetric in YES vs NO price.
    let p_up = (fill_up_c / 100.0).clamp(0.0, 1.0);
    let fee_usd = root
        .get("fee")
        .or_else(|| root.get("feeUsd"))
        .and_then(num)
        .or(exec_fee_usd)
        .unwrap_or_else(|| round_cent_half_even(PMUS_BASE_TAKER_COEF * qty * p_up * (1.0 - p_up)));
    let _ = ts_ns;
    Some(MarketEvent::Fill { ts_ns, venue: Venue::Pmus, side, price_up_c, qty, fee_usd })
}

/// Parse an immediate fill from a Kalshi `POST /trade-api/v2/portfolio/events/orders` JSON response
/// into [`MarketEvent::Fill`]. Returns `None` when zero contracts filled (shadow mode or IOC miss).
pub fn parse_kalshi_order_fill(buy: bool, limit_c: f64, ts_ns: i64, resp: &Value) -> Option<MarketEvent> {
    let root = resp.get("order").unwrap_or(resp);
    let qty = root.get("fill_count").or_else(|| root.get("fill_count_fp")).and_then(num).unwrap_or(0.0);
    if !(qty.is_finite() && qty > 0.0) {
        return None;
    }
    let side = if buy { Side::BuyUp } else { Side::SellUp };
    let avg_px_c = root
        .get("average_fill_price")
        .or_else(|| root.get("avg_fill_price"))
        .and_then(num)
        .map(|p| if p <= 1.0 { p * 100.0 } else { p })
        .filter(|&px_c| px_c.is_finite() && ((buy && px_c <= limit_c + 1e-4) || (!buy && px_c >= limit_c - 1e-4)))
        .unwrap_or(limit_c)
        .clamp(0.01, 99.99);
    let contract_px = (if buy { avg_px_c } else { 100.0 - avg_px_c }) / 100.0;
    let fee_usd = root
        .get("average_fee_paid")
        .and_then(num)
        .map(|f| (f * qty).max(0.0))
        .or_else(|| root.get("taker_fees_dollars").and_then(num).map(|f| f.max(0.0)))
        .unwrap_or_else(|| kalshi_taker_fee_usd(contract_px, qty));
    Some(MarketEvent::Fill { ts_ns, venue: Venue::Kalshi, side, price_up_c: avg_px_c, qty, fee_usd })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::venue_oms::ClientOrderIdGen;

    fn ctx() -> WireCtx {
        WireCtx {
            primary_venue: Venue::Pmus,
            pmus_slug: "cpc-btc-updown-15m-2026-11-30-0100z".into(),
            kalshi_ticker: Some("KXBTC15M-26NOV292015-15".into()),
            inv_up: 0.0,
            quote_ttl_s: 20,
        }
    }

    #[test]
    fn pmus_resting_order_matches_the_documented_request() {
        let mut ids = ClientOrderIdGen::new(7);
        let cmd = VenueWireCommand::PmusOrder {
            client_order_id: ids.next_id(),
            intent: PmusIntent::BuyShort,
            limit_c: 52.0,
            qty: 25.0,
            tif: TimeInForce::PostOnlyTtl { ttl_s: 20 },
        };
        let r = encode_wire_request(cmd, &ctx(), 1_796_000_400_000_000_000).unwrap();
        assert_eq!((r.method, r.path.as_str()), ("POST", "/v1/orders"));
        assert_eq!(r.body["intent"], "ORDER_INTENT_BUY_SHORT");
        assert_eq!(r.body["price"]["value"], "0.52");
        assert_eq!(r.body["participateDontInitiate"], true);
        assert_eq!(r.body["goodTillTime"], "2026-11-30T01:00:20.000Z");
        assert!(r.body.get("clientOrderId").is_none());
        assert_eq!(r.headers, vec![("Idempotency-Key", "dpl-0000000000000007-1".to_string())]);
    }

    #[test]
    fn kalshi_order_uses_the_v2_endpoint_and_fixed_point_strings() {
        let mut ids = ClientOrderIdGen::new(7);
        let cmd =
            VenueWireCommand::KalshiOrder { client_order_id: ids.next_id(), buy: false, limit_c: 49.0, qty: 0.4, tif: TimeInForce::Ioc };
        let r = encode_wire_request(cmd, &ctx(), 0).unwrap();
        assert_eq!(r.path, "/trade-api/v2/portfolio/events/orders");
        assert_eq!(r.body["side"], "ask");
        assert_eq!(r.body["count"], "0.40");
        assert_eq!(r.body["price"], "0.4900");
        assert_eq!(r.body["self_trade_prevention_type"], "taker_at_cross");
        let no_ticker = WireCtx { kalshi_ticker: None, ..ctx() };
        assert!(encode_wire_request(cmd, &no_ticker, 0).is_none());
    }

    #[test]
    fn cancels_use_the_documented_paths() {
        let p = encode_wire_request(VenueWireCommand::CancelAll { venue: Venue::Pmus }, &ctx(), 0).unwrap();
        assert_eq!((p.method, p.path.as_str()), ("POST", "/v1/orders/open/cancel"));
        assert_eq!(p.body["slugs"][0], "cpc-btc-updown-15m-2026-11-30-0100z");
        let k = encode_wire_request(VenueWireCommand::CancelAll { venue: Venue::Kalshi }, &ctx(), 0).unwrap();
        assert_eq!((k.method, k.path.as_str()), ("DELETE", "/trade-api/v2/portfolio/events/orders"));
    }

    #[test]
    fn reconcile_parses_documented_shapes_and_refuses_partial_input() {
        let slug = "cpc-btc-updown-15m-2026-11-30-0100z";
        let pos = json!({"positions": {slug: {"netPositionDecimal": "25.00"}}, "eof": true});
        let bal = json!({"balances": [{"buyingPower": "1250.50"}]});
        match parse_reconcile_snapshot(Venue::Pmus, slug, 1, &pos, &bal).unwrap() {
            MarketEvent::ReconcileSnapshot { venue_pos, venue_cash_usd, .. } => assert_eq!((venue_pos, venue_cash_usd), (25.0, 1250.5)),
            other => panic!("{other:?}"),
        }
        assert!(parse_reconcile_snapshot(Venue::Pmus, slug, 1, &json!({"positions": {}, "eof": false}), &bal).is_err());
        assert!(parse_reconcile_snapshot(Venue::Pmus, slug, 1, &json!({}), &bal).is_err());
        let kp = json!({"market_positions": [{"ticker": "KXBTC15M-26NOV292015-15", "position_fp": "-25.00"}]});
        match parse_reconcile_snapshot(Venue::Kalshi, "KXBTC15M-26NOV292015-15", 1, &kp, &json!({"balance": 100050})).unwrap() {
            MarketEvent::ReconcileSnapshot { venue_pos, venue_cash_usd, .. } => assert_eq!((venue_pos, venue_cash_usd), (-25.0, 1000.5)),
            other => panic!("{other:?}"),
        }
    }

    #[test]
    fn parses_pmus_ioc_order_fills_and_ignores_shadow_or_zero_fills() {
        assert!(parse_pmus_order_fill(PmusIntent::BuyLong, 52.0, 1, &json!({"shadow_recorded": true})).is_none());
        let resp = json!({"order": {"cumQuantity": "25.0", "avgPx": {"value": "0.5200"}}});
        match parse_pmus_order_fill(PmusIntent::BuyLong, 52.0, 1, &resp).expect("fill parsed") {
            MarketEvent::Fill { side, price_up_c, qty, .. } => {
                assert_eq!(side, Side::BuyUp);
                assert!((price_up_c - 52.0).abs() < 1e-6);
                assert!((qty - 25.0).abs() < 1e-6);
            }
            other => panic!("{other:?}"),
        }
        let short_resp = json!({"executions": [{"lastShares": "10", "lastPx": {"value": "0.46"}}]});
        match parse_pmus_order_fill(PmusIntent::BuyShort, 46.0, 1, &short_resp).expect("short fill parsed") {
            MarketEvent::Fill { side, price_up_c, qty, .. } => {
                assert_eq!(side, Side::SellUp);
                assert!((price_up_c - 46.0).abs() < 1e-6);
                assert!((qty - 10.0).abs() < 1e-6);
            }
            other => panic!("{other:?}"),
        }
    }

    #[test]
    fn rfc3339_is_correct_across_a_month_end() {
        assert_eq!(rfc3339_utc(1_796_083_199_999_000_000), "2026-11-30T23:59:59.999Z");
        assert_eq!(rfc3339_utc(1_796_083_200_000_000_000), "2026-12-01T00:00:00.000Z");
    }

    #[test]
    fn pmus_ioc_sets_synchronous_execution_and_takes_max_cum_quantity() {
        let mut ids = ClientOrderIdGen::new(9);
        let ioc = VenueWireCommand::PmusOrder {
            client_order_id: ids.next_id(),
            intent: PmusIntent::BuyLong,
            limit_c: 52.0,
            qty: 25.0,
            tif: TimeInForce::Ioc,
        };
        let r = encode_wire_request(ioc, &ctx(), 1_796_000_400_000_000_000).unwrap();
        assert_eq!(r.body["synchronousExecution"], true);

        let rest = VenueWireCommand::PmusOrder {
            client_order_id: ids.next_id(),
            intent: PmusIntent::BuyLong,
            limit_c: 52.0,
            qty: 25.0,
            tif: TimeInForce::PostOnlyTtl { ttl_s: 20 },
        };
        let r_rest = encode_wire_request(rest, &ctx(), 1_796_000_400_000_000_000).unwrap();
        assert!(r_rest.body.get("synchronousExecution").is_none());

        // Multiple execution lifecycle events carrying cumulative `cumQuantity` must NOT be summed.
        let sync_resp = json!({
            "executions": [
                {"cumQuantity": "10", "lastPx": {"value": "0.51"}},
                {"cumQuantity": "25", "lastPx": {"value": "0.52"}}
            ]
        });
        match parse_pmus_order_fill(PmusIntent::BuyLong, 52.0, 1, &sync_resp).expect("sync fill") {
            MarketEvent::Fill { qty, price_up_c, .. } => {
                assert!((qty - 25.0).abs() < 1e-6, "expected max cumQuantity 25, got {qty}");
                assert!((price_up_c - 52.0).abs() < 1e-6);
            }
            other => panic!("{other:?}"),
        }

        // Real live PM US synchronousExecution schema: `cumQuantity`, `avgPx`, and `commissionNotionalTotalCollected`
        // live inside `executions[].order`!
        let live_nested_resp = json!({
            "id": "E1VYYZ0015PB",
            "executions": [
                {
                    "type": "EXECUTION_TYPE_NEW",
                    "lastShares": "0.0000",
                    "lastPx": {"value": "0.0000", "currency": "USD"},
                    "order": {
                        "cumQuantity": 0,
                        "avgPx": {"value": "0.0000", "currency": "USD"},
                        "commissionNotionalTotalCollected": {"value": "0.0000", "currency": "USD"}
                    }
                },
                {
                    "type": "EXECUTION_TYPE_FILL",
                    "lastShares": "15.0000",
                    "lastPx": {"value": "0.6600", "currency": "USD"},
                    "order": {
                        "cumQuantity": 15,
                        "avgPx": {"value": "0.6600", "currency": "USD"},
                        "commissionNotionalTotalCollected": {"value": "0.2300", "currency": "USD"}
                    }
                }
            ],
            "pending": false
        });
        match parse_pmus_order_fill(PmusIntent::BuyShort, 66.0, 1, &live_nested_resp).expect("nested fill") {
            MarketEvent::Fill { side, qty, price_up_c, fee_usd, .. } => {
                assert_eq!(side, Side::SellUp);
                assert!((qty - 15.0).abs() < 1e-6);
                assert!((price_up_c - 66.0).abs() < 1e-6);
                assert!((fee_usd - 0.23).abs() < 1e-6);
            }
            other => panic!("{other:?}"),
        }
    }

    #[test]
    fn parses_kalshi_ioc_order_fills_and_legacy_position_field() {
        assert!(parse_kalshi_order_fill(true, 62.0, 1, &json!({"shadow_recorded": true})).is_none());
        assert!(
            parse_kalshi_order_fill(true, 62.0, 1, &json!({"order_id": "abc", "fill_count": "0.00", "remaining_count": "0.00"})).is_none()
        );

        // YES bid fill with average_fill_price & average_fee_paid.
        let yes_resp = json!({
            "order_id": "k1",
            "fill_count": "25.00",
            "remaining_count": "0.00",
            "average_fill_price": "0.6100",
            "average_fee_paid": "0.0168",
            "ts_ms": 1796180000000i64
        });
        match parse_kalshi_order_fill(true, 62.0, 7, &yes_resp).expect("kalshi YES fill") {
            MarketEvent::Fill { venue, side, price_up_c, qty, fee_usd, .. } => {
                assert_eq!(venue, Venue::Kalshi);
                assert_eq!(side, Side::BuyUp);
                assert!((price_up_c - 61.0).abs() < 1e-6);
                assert!((qty - 25.0).abs() < 1e-6);
                assert!((fee_usd - 0.42).abs() < 1e-6);
            }
            other => panic!("{other:?}"),
        }

        // NO buy (YES ask at 30.0c -> buying NO at 70.0c) without explicit fee falls back to ceil(0.07*q*p*(1-p)).
        let no_resp = json!({
            "order": {
                "fill_count_fp": "10.00",
                "average_fill_price": "0.3000"
            }
        });
        match parse_kalshi_order_fill(false, 30.0, 8, &no_resp).expect("kalshi NO fill") {
            MarketEvent::Fill { venue, side, price_up_c, qty, fee_usd, .. } => {
                assert_eq!(venue, Venue::Kalshi);
                assert_eq!(side, Side::SellUp);
                assert!((price_up_c - 30.0).abs() < 1e-6);
                assert!((qty - 10.0).abs() < 1e-6);
                // ceil(0.07 * 10 * 0.30 * 0.70 * 100) / 100 = ceil(14.7) / 100 = $0.15
                assert!((fee_usd - 0.15).abs() < 1e-6);
            }
            other => panic!("{other:?}"),
        }

        let kp_legacy = json!({"market_positions": [{"ticker": "KXBTC15M-26NOV292015-15", "position": -12}]});
        match parse_reconcile_snapshot(Venue::Kalshi, "KXBTC15M-26NOV292015-15", 1, &kp_legacy, &json!({"balance": 50000})).unwrap() {
            MarketEvent::ReconcileSnapshot { venue_pos, venue_cash_usd, .. } => assert_eq!((venue_pos, venue_cash_usd), (-12.0, 500.0)),
            other => panic!("{other:?}"),
        }
    }
}
