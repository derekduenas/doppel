//! DOPPEL v4 sub-millisecond Rust execution core.
//!
//! Zero-allocation, stack-only hot-path engine designed for `<50 us` in-process
//! tick-to-decision latency across Twin v2 replay, NPE simulation, Shadow, and Live OMS:
//!
//! - [`fair_spine`]: Live CF-BRTI fair-value spine (`logit(P*)`) + final-60s Chainlink/BRTI
//!   boundary quarantine + exact PM US / Kalshi cent-rounded fee models & Dec 31 rebate gate.
//! - [`toxicity`]: Stage-1 deterministic Rust Toxicity Shield (fixed-ring VPIN + `<5 ms`
//!   Kalshi/BRTI/Perp cancel-on-spike + Donor Radar behavioral-surplus regime).
//! - [`engines`]: All 3 orthogonal revenue engines (Engine B Lead-Lag/BRTI Taker Sniper,
//!   Engine A Selective `>= 2c` Maker + PM US Liquidity Rewards, Engine C `S6` Locked-Pair Arb).
//! - [`oms`]: Token-bucket rate-limit governor (with reserved cancel budget), WS sequence-gap
//!   auto-cancel-all, 5-second venue reconciliation `riskd` latch, and capital-velocity ranking.
#![forbid(unsafe_code)]

pub mod auth_feeds;
pub mod engines;
pub mod fair_spine;
pub mod feed_producer;
pub mod live_runtime;
pub mod markout_ssm;
pub mod oms;
pub mod runner;
pub mod tactics;
pub mod toxicity;
pub mod transport;
pub mod venue_oms;
