//! Venue order adapter: [`CoreAction`] -> venue wire commands (PM US and Kalshi).
//!
//! - Each venue gets its own market id (audit P6): a PM US market slug and, for the pair, the Kalshi
//!   ticker of the market that closes at the same instant ([`WireCtx`]).
//! - PM US orders are position-aware (audit H2, `docs.polymarket.us` create-order): Up is the YES leg.
//!   Buying Up while short (holding No) first closes No (`SELL_SHORT`); selling Up while long closes Up
//!   (`SELL_LONG`), and any remainder opens No (`BUY_SHORT`). Per `docs.polymarket.us`, `price.value` is
//!   ALWAYS the YES (Up) side price even for `BUY_SHORT` and `SELL_SHORT`.
//! - Neither venue offers a REST dead-man's switch, so every resting order is sent with a time-to-live
//!   (`PostOnlyTtl`): if this process dies, its quotes expire on their own within `ttl_s`.
//! - Every Kalshi order carries self-trade prevention; the core never rests a bid and an ask that cross
//!   because a changed quote is a cancel-and-replace (audit M10).

use crate::engines::Side;
use crate::runner::CoreAction;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Venue {
    Pmus,
    Kalshi,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TimeInForce {
    Ioc,
    /// Post-only, expiring `ttl_s` seconds after it is sent.
    PostOnlyTtl {
        ttl_s: u32,
    },
}

/// PM US order intent (YES = Up).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PmusIntent {
    BuyLong,
    SellLong,
    BuyShort,
    SellShort,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ClientOrderId {
    pub session_id: u64,
    pub seq: u64,
}

impl ClientOrderId {
    pub fn to_wire_string(&self) -> String {
        format!("dpl-{:016x}-{}", self.session_id, self.seq)
    }
}

#[derive(Clone, Copy, Debug)]
pub struct ClientOrderIdGen {
    session_id: u64,
    next_seq: u64,
}

impl ClientOrderIdGen {
    pub fn new(session_id: u64) -> Self {
        Self { session_id, next_seq: 1 }
    }

    pub fn next_id(&mut self) -> ClientOrderId {
        let id = ClientOrderId { session_id: self.session_id, seq: self.next_seq };
        self.next_seq = self.next_seq.saturating_add(1);
        id
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum VenueWireCommand {
    /// PM US: `limit_c` is ALWAYS the YES (Up) contract price for all intents (including `*_SHORT`).
    PmusOrder {
        client_order_id: ClientOrderId,
        intent: PmusIntent,
        limit_c: f64,
        qty: f64,
        tif: TimeInForce,
    },
    /// Kalshi: YES leg; `buy` = bid for YES, else ask (sell YES = buy NO). `limit_c` is the YES price.
    KalshiOrder {
        client_order_id: ClientOrderId,
        buy: bool,
        limit_c: f64,
        qty: f64,
        tif: TimeInForce,
    },
    CancelAll {
        venue: Venue,
    },
}

/// What the adapter needs to know besides the action.
#[derive(Clone, Debug)]
pub struct WireCtx {
    pub primary_venue: Venue,
    pub pmus_slug: String,
    pub kalshi_ticker: Option<String>,
    /// Filled primary-venue Up inventory before this action (negative = holding No).
    pub inv_up: f64,
    pub quote_ttl_s: u32,
}

pub const MAX_BATCH: usize = 8;

#[derive(Clone, Copy, Debug)]
pub struct WireBatch {
    items: [Option<VenueWireCommand>; MAX_BATCH],
    len: usize,
}

impl WireBatch {
    pub const fn empty() -> Self {
        Self { items: [None; MAX_BATCH], len: 0 }
    }

    pub fn push(&mut self, cmd: VenueWireCommand) {
        assert!(self.len < MAX_BATCH, "wire batch overflow");
        self.items[self.len] = Some(cmd);
        self.len += 1;
    }

    pub fn len(&self) -> usize {
        self.len
    }

    pub fn is_empty(&self) -> bool {
        self.len == 0
    }

    pub fn get(&self, idx: usize) -> Option<VenueWireCommand> {
        if idx < self.len {
            self.items[idx]
        } else {
            None
        }
    }

    pub fn iter(&self) -> impl Iterator<Item = VenueWireCommand> + '_ {
        self.items[..self.len].iter().flatten().copied()
    }
}

/// PM US orders for "trade `qty` Up on `side` at Up price `up_c`", given Up inventory `inv`.
/// Returns the closing part first and the opening part second (either may be absent).
/// Per `docs.polymarket.us`, PM US `price.value` is ALWAYS the YES (Up) price for both long and short intents.
pub fn pmus_orders(side: Side, up_c: f64, qty: f64, inv: f64) -> [Option<(PmusIntent, f64, f64)>; 2] {
    match side {
        Side::BuyUp => {
            let close = if inv < 0.0 { qty.min(-inv) } else { 0.0 };
            let open = qty - close;
            [(close >= 0.01).then_some((PmusIntent::SellShort, up_c, close)), (open >= 0.01).then_some((PmusIntent::BuyLong, up_c, open))]
        }
        Side::SellUp => {
            let close = if inv > 0.0 { qty.min(inv) } else { 0.0 };
            let open = qty - close;
            [(close >= 0.01).then_some((PmusIntent::SellLong, up_c, close)), (open >= 0.01).then_some((PmusIntent::BuyShort, up_c, open))]
        }
    }
}

fn push_pmus(batch: &mut WireBatch, ids: &mut ClientOrderIdGen, side: Side, up_c: f64, qty: f64, inv: f64, tif: TimeInForce) {
    for (intent, limit_c, q) in pmus_orders(side, up_c, qty, inv).into_iter().flatten() {
        batch.push(VenueWireCommand::PmusOrder { client_order_id: ids.next_id(), intent, limit_c, qty: q, tif });
    }
}

fn push_primary(batch: &mut WireBatch, ids: &mut ClientOrderIdGen, ctx: &WireCtx, leg: (Side, f64, f64), inv: f64, tif: TimeInForce) {
    let (side, up_c, qty) = leg;
    match ctx.primary_venue {
        Venue::Pmus => push_pmus(batch, ids, side, up_c, qty, inv, tif),
        Venue::Kalshi if ctx.kalshi_ticker.is_some() => {
            batch.push(VenueWireCommand::KalshiOrder { client_order_id: ids.next_id(), buy: side == Side::BuyUp, limit_c: up_c, qty, tif })
        }
        Venue::Kalshi => {}
    }
}

/// Translate one core action into wire commands.
pub fn translate_action(action: CoreAction, ids: &mut ClientOrderIdGen, ctx: &WireCtx) -> WireBatch {
    let mut b = WireBatch::empty();
    let rest = TimeInForce::PostOnlyTtl { ttl_s: ctx.quote_ttl_s };
    match action {
        CoreAction::None => {}
        CoreAction::CancelAll { .. } => b.push(VenueWireCommand::CancelAll { venue: ctx.primary_venue }),
        CoreAction::EmergencyKill { .. } => {
            b.push(VenueWireCommand::CancelAll { venue: ctx.primary_venue });
            if ctx.primary_venue == Venue::Pmus && ctx.kalshi_ticker.is_some() {
                b.push(VenueWireCommand::CancelAll { venue: Venue::Kalshi });
            }
        }
        CoreAction::PlaceTaker(t) | CoreAction::PlaceRatchetLock(t) | CoreAction::FlattenPmus(t) => {
            push_primary(&mut b, ids, ctx, (t.side, t.limit_c, t.qty), ctx.inv_up, TimeInForce::Ioc);
        }
        CoreAction::PlaceSweepReload(sr) => {
            b.push(VenueWireCommand::CancelAll { venue: ctx.primary_venue });
            push_primary(&mut b, ids, ctx, (sr.sweep.side, sr.sweep.limit_c, sr.sweep.qty), ctx.inv_up, TimeInForce::Ioc);
            if sr.reload_qty >= 1.0 {
                let after = ctx.inv_up + if sr.sweep.side == Side::BuyUp { sr.sweep.qty } else { -sr.sweep.qty };
                push_primary(&mut b, ids, ctx, (sr.reload_side, sr.reload_limit_c, sr.reload_qty), after, rest);
            }
        }
        CoreAction::PlaceMaker { quote, replace } => {
            if replace {
                b.push(VenueWireCommand::CancelAll { venue: ctx.primary_venue });
            }
            if let Some(px) = quote.bid_c {
                push_primary(&mut b, ids, ctx, (Side::BuyUp, px, quote.bid_size), ctx.inv_up, rest);
            }
            if let Some(px) = quote.ask_c {
                push_primary(&mut b, ids, ctx, (Side::SellUp, px, quote.ask_size), ctx.inv_up, rest);
            }
        }
        CoreAction::PlacePairLeg(arb) => {
            push_pmus(&mut b, ids, arb.pmus_maker_side, arb.pmus_limit_c, arb.qty, ctx.inv_up, rest);
        }
        CoreAction::PlacePairHedge { pmus_filled_side, limit_c, qty } => {
            // PM US bought Up -> buy Down on Kalshi at `limit_c` = sell YES at 100 - limit_c, and vice versa.
            let (buy, yes_c) = match pmus_filled_side {
                Side::BuyUp => (false, 100.0 - limit_c),
                Side::SellUp => (true, limit_c),
            };
            if ctx.kalshi_ticker.is_some() {
                b.push(VenueWireCommand::KalshiOrder { client_order_id: ids.next_id(), buy, limit_c: yes_c, qty, tif: TimeInForce::Ioc });
            }
        }
    }
    b
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::engines::{MakerQuoteIntent, TakerOrderIntent};
    use crate::oms::RiskLatch;

    fn ctx(inv: f64) -> WireCtx {
        WireCtx {
            primary_venue: Venue::Pmus,
            pmus_slug: "btc-updown-15m-x".into(),
            kalshi_ticker: Some("KXBTC15M-26NOV292015-15".into()),
            inv_up: inv,
            quote_ttl_s: 20,
        }
    }

    #[test]
    fn selling_up_without_a_long_buys_no() {
        let mut ids = ClientOrderIdGen::new(1);
        let t = TakerOrderIntent { side: Side::SellUp, limit_c: 48.0, qty: 25.0, net_edge_c: 1.0 };
        let b = translate_action(CoreAction::PlaceTaker(t), &mut ids, &ctx(10.0));
        let got: Vec<_> = b.iter().collect();
        assert!(
            matches!(got[0], VenueWireCommand::PmusOrder { intent: PmusIntent::SellLong, qty, limit_c, .. } if qty == 10.0 && limit_c == 48.0)
        );
        assert!(
            matches!(got[1], VenueWireCommand::PmusOrder { intent: PmusIntent::BuyShort, qty, limit_c, .. } if qty == 15.0 && limit_c == 48.0)
        );
    }

    #[test]
    fn replace_cancels_first_and_quotes_expire() {
        let mut ids = ClientOrderIdGen::new(1);
        let q =
            MakerQuoteIntent { bid_c: Some(48.0), ask_c: Some(52.0), bid_size: 25.0, ask_size: 25.0, lr_score_bid: 0.0, lr_score_ask: 0.0 };
        let b = translate_action(CoreAction::PlaceMaker { quote: q, replace: true }, &mut ids, &ctx(0.0));
        let got: Vec<_> = b.iter().collect();
        assert_eq!(got[0], VenueWireCommand::CancelAll { venue: Venue::Pmus });
        assert_eq!(got.len(), 3);
        assert!(got[1..].iter().all(|c| matches!(c, VenueWireCommand::PmusOrder { tif: TimeInForce::PostOnlyTtl { ttl_s: 20 }, .. })));
    }

    #[test]
    fn hedge_after_buying_up_sells_yes_on_kalshi() {
        let mut ids = ClientOrderIdGen::new(1);
        let b =
            translate_action(CoreAction::PlacePairHedge { pmus_filled_side: Side::BuyUp, limit_c: 51.0, qty: 25.0 }, &mut ids, &ctx(25.0));
        assert!(matches!(b.get(0), Some(VenueWireCommand::KalshiOrder { buy: false, limit_c, .. }) if limit_c == 49.0));
    }

    #[test]
    fn kill_cancels_both_venues() {
        let mut ids = ClientOrderIdGen::new(1);
        let b = translate_action(CoreAction::EmergencyKill { latch: RiskLatch::KilledPositionDrift }, &mut ids, &ctx(0.0));
        assert_eq!(b.len(), 2);
    }

    #[test]
    fn kalshi_primary_venue_routes_taker_and_cancel_exclusively_to_kalshi() {
        let mut ids = ClientOrderIdGen::new(9);
        let kctx = WireCtx {
            primary_venue: Venue::Kalshi,
            pmus_slug: "KXBTC15M-26DEC012130-30".into(),
            kalshi_ticker: Some("KXBTC15M-26DEC012130-30".into()),
            inv_up: 0.0,
            quote_ttl_s: 20,
        };
        let t = TakerOrderIntent { side: Side::SellUp, limit_c: 32.0, qty: 25.0, net_edge_c: 5.1 };
        let b = translate_action(CoreAction::PlaceTaker(t), &mut ids, &kctx);
        assert_eq!(b.len(), 1);
        assert!(matches!(
            b.get(0),
            Some(VenueWireCommand::KalshiOrder { buy: false, limit_c, qty, tif: TimeInForce::Ioc, .. })
                if (limit_c - 32.0).abs() < 1e-9 && (qty - 25.0).abs() < 1e-9
        ));
        let k = translate_action(CoreAction::EmergencyKill { latch: RiskLatch::KilledOperator }, &mut ids, &kctx);
        assert_eq!(k.len(), 1);
        assert_eq!(k.get(0), Some(VenueWireCommand::CancelAll { venue: Venue::Kalshi }));
    }
}
