//! Live Venue OMS Wire Protocol & Dead-Man's Switch Adapter (PM US & Kalshi).
//!
//! Translates sub-microsecond [`CoreAction`] outputs from [`crate::runner::ExecutionCore`]
//! into idempotent, venue-specific wire commands with strict `post_only` enforcement for
//! 0%-fee maker legs and exchange-side cancel-on-disconnect heartbeat scheduling.

use crate::engines::Side;
use crate::runner::CoreAction;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Venue {
    Pmus,
    Kalshi,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TimeInForce {
    /// Immediate-Or-Cancel (Engine B taker snipes & Engine C Kalshi hedge leg).
    Ioc,
    /// Good-Til-Cancelled with `post_only = true` (0%-fee Engine A & Engine C PM US maker legs).
    PostOnlyGtc,
}

/// Deterministic, zero-collision idempotent client order ID (`u64` session + `u64` monotonic seq).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ClientOrderId {
    pub session_id: u64,
    pub seq: u64,
}

impl ClientOrderId {
    /// Format as compact ASCII string `"dpl-<16-hex>-<seq>"` for exchange `client_order_id`.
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

    #[inline]
    pub fn next_id(&mut self) -> ClientOrderId {
        let id = ClientOrderId { session_id: self.session_id, seq: self.next_seq };
        self.next_seq = self.next_seq.saturating_add(1);
        id
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum VenueWireCommand {
    PlaceOrder { venue: Venue, client_order_id: ClientOrderId, side: Side, limit_c: f64, qty: f64, tif: TimeInForce, post_only: bool },
    CancelAll { venue: Venue, reason: &'static str },
    DeadMansSwitchHeartbeat { venue: Venue, ttl_ms: u64 },
}

/// Fixed-capacity stack batch of wire commands (max 4 per tick — zero heap allocation).
#[derive(Clone, Copy, Debug)]
pub struct WireBatch {
    items: [Option<VenueWireCommand>; 4],
    len: usize,
}

impl WireBatch {
    pub const fn empty() -> Self {
        Self { items: [None; 4], len: 0 }
    }

    #[inline]
    pub fn push(&mut self, cmd: VenueWireCommand) {
        if self.len < 4 {
            self.items[self.len] = Some(cmd);
            self.len += 1;
        }
    }

    #[inline]
    pub fn len(&self) -> usize {
        self.len
    }

    #[inline]
    pub fn is_empty(&self) -> bool {
        self.len == 0
    }

    #[inline]
    pub fn get(&self, idx: usize) -> Option<VenueWireCommand> {
        if idx < self.len {
            self.items[idx]
        } else {
            None
        }
    }
}

/// Translate a [`CoreAction`] into zero-allocation venue wire commands.
#[inline]
pub fn translate_action(action: CoreAction, id_gen: &mut ClientOrderIdGen) -> WireBatch {
    let mut batch = WireBatch::empty();
    match action {
        CoreAction::None => {}
        CoreAction::CancelAll { reason } => {
            batch.push(VenueWireCommand::CancelAll { venue: Venue::Pmus, reason });
        }
        CoreAction::EmergencyKill { .. } => {
            batch.push(VenueWireCommand::CancelAll { venue: Venue::Pmus, reason: "riskd_emergency_kill" });
            batch.push(VenueWireCommand::CancelAll { venue: Venue::Kalshi, reason: "riskd_emergency_kill" });
        }
        CoreAction::PlaceTaker(intent) | CoreAction::PlaceRatchetLock(intent) => {
            batch.push(VenueWireCommand::PlaceOrder {
                venue: Venue::Pmus,
                client_order_id: id_gen.next_id(),
                side: intent.side,
                limit_c: intent.limit_c,
                qty: intent.qty,
                tif: TimeInForce::Ioc,
                post_only: false,
            });
        }
        CoreAction::PlaceSweepReload(sr) => {
            // 1. Cancel opposite resting side to eliminate adverse pickoff.
            batch.push(VenueWireCommand::CancelAll { venue: Venue::Pmus, reason: "predatory_sweep_cancel_opposite" });
            // 2. Fire IOC taker sweep.
            batch.push(VenueWireCommand::PlaceOrder {
                venue: Venue::Pmus,
                client_order_id: id_gen.next_id(),
                side: sr.sweep.side,
                limit_c: sr.sweep.limit_c,
                qty: sr.sweep.qty,
                tif: TimeInForce::Ioc,
                post_only: false,
            });
            // 3. Reload 1-sided 0%-fee post-only maker quote behind sweep if inventory room allows.
            if sr.reload_qty >= 1.0 {
                batch.push(VenueWireCommand::PlaceOrder {
                    venue: Venue::Pmus,
                    client_order_id: id_gen.next_id(),
                    side: sr.reload_side,
                    limit_c: sr.reload_limit_c,
                    qty: sr.reload_qty,
                    tif: TimeInForce::PostOnlyGtc,
                    post_only: true,
                });
            }
        }
        CoreAction::PlaceMaker(quote) => {
            if let Some(bid_c) = quote.bid_c {
                batch.push(VenueWireCommand::PlaceOrder {
                    venue: Venue::Pmus,
                    client_order_id: id_gen.next_id(),
                    side: Side::BuyUp,
                    limit_c: bid_c,
                    qty: quote.bid_size,
                    tif: TimeInForce::PostOnlyGtc,
                    post_only: true,
                });
            }
            if let Some(ask_c) = quote.ask_c {
                batch.push(VenueWireCommand::PlaceOrder {
                    venue: Venue::Pmus,
                    client_order_id: id_gen.next_id(),
                    side: Side::SellUp,
                    limit_c: ask_c,
                    qty: quote.ask_size,
                    tif: TimeInForce::PostOnlyGtc,
                    post_only: true,
                });
            }
        }
        CoreAction::PlaceS6Arb(arb) => {
            // Rest 0%-fee post-only maker leg on lagging PM US; Kalshi hedge fires upon PM US fill receipt.
            batch.push(VenueWireCommand::PlaceOrder {
                venue: Venue::Pmus,
                client_order_id: id_gen.next_id(),
                side: arb.pmus_maker_side,
                limit_c: arb.pmus_limit_c,
                qty: arb.qty,
                tif: TimeInForce::PostOnlyGtc,
                post_only: true,
            });
        }
        CoreAction::PlaceS6KalshiHedge { pmus_filled_side, kalshi_hedge_ask_c, qty } => {
            batch.push(build_s6_kalshi_hedge(pmus_filled_side, kalshi_hedge_ask_c, qty, id_gen));
        }
    }
    batch
}

/// Build the immediate Kalshi WS IOC hedge leg upon receiving a PM US fill for an S6 arb.
#[inline]
pub fn build_s6_kalshi_hedge(
    pmus_filled_side: Side,
    kalshi_hedge_ask_c: f64,
    filled_qty: f64,
    id_gen: &mut ClientOrderIdGen,
) -> VenueWireCommand {
    // Opposite leg on Kalshi locks the $1.00 binary payout.
    let hedge_side = match pmus_filled_side {
        Side::BuyUp => Side::SellUp,
        Side::SellUp => Side::BuyUp,
    };
    VenueWireCommand::PlaceOrder {
        venue: Venue::Kalshi,
        client_order_id: id_gen.next_id(),
        side: hedge_side,
        limit_c: kalshi_hedge_ask_c,
        qty: filled_qty,
        tif: TimeInForce::Ioc,
        post_only: false,
    }
}

/// Exchange-side Cancel-on-Disconnect (Dead-Man's Switch) heartbeat scheduler.
#[derive(Clone, Copy, Debug)]
pub struct DeadMansSwitch {
    pub interval_ns: i64,
    pub ttl_ms: u64,
    last_sent_ns: i64,
}

impl DeadMansSwitch {
    pub fn new(interval_ns: i64, ttl_ms: u64, start_ns: i64) -> Self {
        Self { interval_ns, ttl_ms, last_sent_ns: start_ns }
    }

    #[inline]
    pub fn poll(&mut self, now_ns: i64, venue: Venue) -> Option<VenueWireCommand> {
        if now_ns - self.last_sent_ns >= self.interval_ns {
            self.last_sent_ns = now_ns;
            Some(VenueWireCommand::DeadMansSwitchHeartbeat { venue, ttl_ms: self.ttl_ms })
        } else {
            None
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::engines::{MakerQuoteIntent, S6ArbIntent};
    use crate::oms::RiskLatch;

    #[test]
    fn maker_and_s6_legs_strictly_enforce_post_only_and_kill_cancels_both_venues() {
        let mut gen = ClientOrderIdGen::new(0xdeadbeef);
        let maker_batch = translate_action(
            CoreAction::PlaceMaker(MakerQuoteIntent {
                bid_c: Some(48.0),
                ask_c: Some(52.0),
                bid_size: 25.0,
                ask_size: 25.0,
                lr_score_bid: 20.0,
                lr_score_ask: 20.0,
            }),
            &mut gen,
        );
        assert_eq!(maker_batch.len(), 2);
        for i in 0..2 {
            match maker_batch.get(i).unwrap() {
                VenueWireCommand::PlaceOrder { venue, tif, post_only, client_order_id, .. } => {
                    assert_eq!(venue, Venue::Pmus);
                    assert_eq!(tif, TimeInForce::PostOnlyGtc);
                    assert!(post_only);
                    assert!(client_order_id.to_wire_string().starts_with("dpl-00000000deadbeef-"));
                }
                other => panic!("unexpected cmd: {other:?}"),
            }
        }

        let s6_batch = translate_action(
            CoreAction::PlaceS6Arb(S6ArbIntent {
                pmus_maker_side: Side::BuyUp,
                pmus_limit_c: 48.0,
                kalshi_hedge_ask_c: 48.0,
                qty: 25.0,
                locked_profit_c: 2.2,
            }),
            &mut gen,
        );
        assert_eq!(s6_batch.len(), 1);
        let hedge = build_s6_kalshi_hedge(Side::BuyUp, 48.0, 25.0, &mut gen);
        match hedge {
            VenueWireCommand::PlaceOrder { venue, side, tif, post_only, .. } => {
                assert_eq!(venue, Venue::Kalshi);
                assert_eq!(side, Side::SellUp);
                assert_eq!(tif, TimeInForce::Ioc);
                assert!(!post_only);
            }
            other => panic!("unexpected hedge: {other:?}"),
        }

        let kill_batch = translate_action(CoreAction::EmergencyKill { latch: RiskLatch::KilledPositionDrift }, &mut gen);
        assert_eq!(kill_batch.len(), 2);

        let mut dms = DeadMansSwitch::new(2_000_000_000, 5_000, 0);
        assert!(dms.poll(1_000_000_000, Venue::Pmus).is_none());
        assert_eq!(
            dms.poll(2_000_000_000, Venue::Pmus),
            Some(VenueWireCommand::DeadMansSwitchHeartbeat { venue: Venue::Pmus, ttl_ms: 5_000 })
        );
    }
}
