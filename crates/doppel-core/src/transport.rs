//! Authenticated Live Order-Entry & Reconciliation Wire Serialization (PM US & Kalshi).
//!
//! Converts [`VenueWireCommand`] into exact HTTP method, path, and JSON request payloads
//! for Polymarket US (`api.polymarket.us`) and Kalshi (`api.elections.kalshi.com`), and
//! parses live venue `/portfolio/positions` & `/balance` responses directly into
//! [`crate::runner::MarketEvent::ReconcileSnapshot`].

use serde_json::{json, Value};

use crate::engines::Side;
use crate::runner::MarketEvent;
use crate::venue_oms::{TimeInForce, Venue, VenueWireCommand};

pub const PMUS_REST_BASE: &str = "https://api.polymarket.us";
pub const KALSHI_REST_BASE: &str = "https://api.elections.kalshi.com";

#[derive(Clone, Debug, PartialEq)]
pub struct HttpWireRequest {
    pub venue: Venue,
    pub method: &'static str,
    pub path: String,
    pub body: Value,
}

/// Serialize a [`VenueWireCommand`] into an authenticated-ready HTTP/JSON request.
pub fn encode_wire_request(market_ticker: &str, cmd: VenueWireCommand) -> HttpWireRequest {
    match cmd {
        VenueWireCommand::PlaceOrder { venue: Venue::Pmus, client_order_id, side, limit_c, qty, tif, post_only } => {
            let intent = match side {
                Side::BuyUp => "ORDER_INTENT_BUY_LONG",
                Side::SellUp => "ORDER_INTENT_SELL_LONG",
            };
            let tif_str = match tif {
                TimeInForce::Ioc => "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL",
                TimeInForce::PostOnlyGtc => "TIME_IN_FORCE_GOOD_TILL_CANCEL",
            };
            HttpWireRequest {
                venue: Venue::Pmus,
                method: "POST",
                path: "/v1/orders".to_string(),
                body: json!({
                    "marketSlug": market_ticker,
                    "clientOrderId": client_order_id.to_wire_string(),
                    "intent": intent,
                    "type": "ORDER_TYPE_LIMIT",
                    "price": { "value": format!("{:.4}", limit_c / 100.0), "currency": "USD" },
                    "quantity": qty,
                    "tif": tif_str,
                    "participateDontInitiate": post_only,
                }),
            }
        }
        VenueWireCommand::PlaceOrder { venue: Venue::Kalshi, client_order_id, side, limit_c, qty, tif, post_only } => {
            let (action, k_side) = match side {
                Side::BuyUp => ("buy", "yes"),
                Side::SellUp => ("buy", "no"),
            };
            let price_cents = (limit_c.round() as i64).clamp(1, 99);
            let count = (qty.floor() as i64).max(1);
            let tif_str = match tif {
                TimeInForce::Ioc => "immediate_or_cancel",
                TimeInForce::PostOnlyGtc => "good_till_canceled",
            };
            HttpWireRequest {
                venue: Venue::Kalshi,
                method: "POST",
                path: "/trade-api/v2/portfolio/orders".to_string(),
                body: json!({
                    "ticker": market_ticker,
                    "client_order_id": client_order_id.to_wire_string(),
                    "action": action,
                    "side": k_side,
                    "type": "limit",
                    "count": count,
                    "yes_price": if k_side == "yes" { price_cents } else { 100 - price_cents },
                    "time_in_force": tif_str,
                    "post_only": post_only,
                }),
            }
        }
        VenueWireCommand::CancelAll { venue: Venue::Pmus, reason } => HttpWireRequest {
            venue: Venue::Pmus,
            method: "POST",
            path: "/v1/orders/open/cancel".to_string(),
            body: json!({ "slugs": [market_ticker], "reason": reason }),
        },
        VenueWireCommand::CancelAll { venue: Venue::Kalshi, reason } => HttpWireRequest {
            venue: Venue::Kalshi,
            method: "DELETE",
            path: "/trade-api/v2/portfolio/events/orders".to_string(),
            body: json!({ "ticker": market_ticker, "reason": reason }),
        },
        VenueWireCommand::DeadMansSwitchHeartbeat { venue: Venue::Pmus, ttl_ms } => {
            HttpWireRequest { venue: Venue::Pmus, method: "POST", path: "/v1/heartbeat".to_string(), body: json!({ "ttlMs": ttl_ms }) }
        }
        VenueWireCommand::DeadMansSwitchHeartbeat { venue: Venue::Kalshi, ttl_ms } => HttpWireRequest {
            venue: Venue::Kalshi,
            method: "POST",
            path: "/trade-api/v2/portfolio/heartbeat".to_string(),
            body: json!({ "ttl_ms": ttl_ms }),
        },
    }
}

fn val_f64(v: &Value) -> Option<f64> {
    v.as_f64().or_else(|| v.as_str().and_then(|s| s.parse::<f64>().ok())).filter(|x| x.is_finite())
}

/// Parse a live PM US or Kalshi `/portfolio/positions` + `/balance` JSON snapshot into
/// a `MarketEvent::ReconcileSnapshot` for the 5-second `ReconcileGuard` loop.
pub fn parse_reconcile_snapshot(
    venue: Venue,
    market_ticker: &str,
    ts_ns: i64,
    positions_json: &Value,
    balance_json: &Value,
) -> Result<MarketEvent, &'static str> {
    let venue_cash_usd = match venue {
        Venue::Pmus => balance_json
            .get("availableUsd")
            .and_then(val_f64)
            .or_else(|| {
                balance_json
                    .get("balances")
                    .and_then(|b| b.as_array())
                    .and_then(|arr| arr.first())
                    .and_then(|row| row.get("availableBalance").or_else(|| row.get("buyingPower")))
                    .and_then(val_f64)
            })
            .ok_or("missing or non-finite pmus availableUsd / balances")?,
        Venue::Kalshi => {
            balance_json.get("balance").and_then(val_f64).map(|cents| cents / 100.0).ok_or("missing or non-finite kalshi balance")?
        }
    };

    let mut venue_pos = 0.0f64;
    match venue {
        Venue::Pmus => {
            if let Some(arr) = positions_json.get("positions").and_then(|v| v.as_array()) {
                for row in arr {
                    if row.get("marketSlug").and_then(|v| v.as_str()) == Some(market_ticker) {
                        let qty = row
                            .get("netQuantity")
                            .or_else(|| row.get("netPosition"))
                            .and_then(val_f64)
                            .ok_or("malformed pmus netQuantity")?;
                        venue_pos += qty;
                    }
                }
            } else if let Some(map) = positions_json.get("positions").and_then(|v| v.as_object()) {
                if let Some(row) = map.get(market_ticker) {
                    let qty =
                        row.get("netPosition").or_else(|| row.get("netQuantity")).and_then(val_f64).ok_or("malformed pmus netPosition")?;
                    venue_pos += qty;
                }
            } else {
                return Err("missing pmus positions");
            }
        }
        Venue::Kalshi => {
            let arr = positions_json.get("market_positions").and_then(|v| v.as_array()).ok_or("missing kalshi market_positions array")?;
            for row in arr {
                if row.get("ticker").and_then(|v| v.as_str()) == Some(market_ticker) {
                    let qty =
                        row.get("position_fp").or_else(|| row.get("position")).and_then(val_f64).ok_or("malformed kalshi position")?;
                    venue_pos += qty;
                }
            }
        }
    }

    Ok(MarketEvent::ReconcileSnapshot { ts_ns, venue_pos, venue_cash_usd })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::venue_oms::ClientOrderIdGen;

    #[test]
    fn encodes_pmus_and_kalshi_wire_requests_and_parses_reconcile_snapshots() {
        let mut gen = ClientOrderIdGen::new(1);
        let pmus_req = encode_wire_request(
            "btc-updown-5m-1795974400",
            VenueWireCommand::PlaceOrder {
                venue: Venue::Pmus,
                client_order_id: gen.next_id(),
                side: Side::BuyUp,
                limit_c: 48.0,
                qty: 25.0,
                tif: TimeInForce::PostOnlyGtc,
                post_only: true,
            },
        );
        assert_eq!(pmus_req.method, "POST");
        assert_eq!(pmus_req.path, "/v1/orders");
        assert_eq!(pmus_req.body["participateDontInitiate"], true);
        assert_eq!(pmus_req.body["price"]["value"], "0.4800");

        let pmus_cancel =
            encode_wire_request("btc-updown-5m-1795974400", VenueWireCommand::CancelAll { venue: Venue::Pmus, reason: "kill" });
        assert_eq!(pmus_cancel.method, "POST");
        assert_eq!(pmus_cancel.path, "/v1/orders/open/cancel");
        assert_eq!(pmus_cancel.body["slugs"][0], "btc-updown-5m-1795974400");

        let kalshi_req = encode_wire_request(
            "KXBTC5M-26NOV29",
            VenueWireCommand::PlaceOrder {
                venue: Venue::Kalshi,
                client_order_id: gen.next_id(),
                side: Side::SellUp,
                limit_c: 48.0,
                qty: 25.0,
                tif: TimeInForce::Ioc,
                post_only: false,
            },
        );
        assert_eq!(kalshi_req.path, "/trade-api/v2/portfolio/orders");
        assert_eq!(kalshi_req.body["side"], "no");
        assert_eq!(kalshi_req.body["post_only"], false);

        let snap = parse_reconcile_snapshot(
            Venue::Pmus,
            "btc-updown-5m-1795974400",
            5_000,
            &json!({"positions": [{"marketSlug": "btc-updown-5m-1795974400", "netQuantity": 25.0}]}),
            &json!({"availableUsd": 1250.50}),
        )
        .expect("reconcile parse ok");
        match snap {
            MarketEvent::ReconcileSnapshot { venue_pos, venue_cash_usd, .. } => {
                assert!((venue_pos - 25.0).abs() < 1e-9);
                assert!((venue_cash_usd - 1250.50).abs() < 1e-9);
            }
            other => panic!("unexpected event: {other:?}"),
        }
    }
}
