//! Receipt-clock decision observations from the strict native Intl decoder.

use super::{Book, Event, Frame, Level, Levels, Sink};
use serde::ser::{SerializeMap, Serializer};
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::io::{self, Write};

#[derive(Deserialize)]
pub(super) struct Config {
    queries: Vec<(i64, String, usize)>,
    cancels: Vec<(String, f64, String, i64, Vec<(usize, f64)>)>,
    txs: HashSet<String>,
    depth_age_ns: i64,
    stall_ns: i64,
}

#[derive(Clone, Copy)]
struct Depth {
    tw: i64,
    span: usize,
}

struct CancelPrior {
    fresh: bool,
    levels: Levels,
}

type Top = (Option<f64>, Option<f64>, Option<f64>, Option<f64>);
type State = (usize, Option<Top>, &'static str, i64);
type Cancellation = (usize, i64, Option<Top>);
type Print = (u8, i64, i64, String, f64, f64, String, String, String);

fn price(ticks: i32) -> f64 {
    f64::from(ticks) / 10_000.0
}

fn level(p: f64, side: &str) -> Option<Level> {
    let ticks = (p * 10_000.0).round() as i32;
    let sell = match side {
        "BUY" => false,
        "SELL" => true,
        _ => return None,
    };
    (p == price(ticks)).then_some((ticks, sell))
}

fn top(levels: &Levels, prior: Option<&Levels>) -> Top {
    let best = |sell| {
        let eligible = |((_, entry_side), size): &(&Level, &f64)| *entry_side == sell && **size > 0.0;
        let mut current = levels.iter().filter(|(k, _)| !prior.is_some_and(|before| before.contains_key(k))).filter(eligible);
        let live = if sell { current.next() } else { current.next_back() };
        let earlier = prior.and_then(|before| {
            let mut entries = before.iter().filter(eligible);
            if sell {
                entries.next()
            } else {
                entries.next_back()
            }
        });
        match (live, earlier) {
            (Some(a), Some(b)) => Some(if (a.0 < b.0) == sell { a } else { b }),
            (a, b) => a.or(b),
        }
    };
    let (bid, bsize) = best(false).map_or((None, None), |(&(p, _), &q)| (Some(price(p)), Some(q)));
    let (ask, asize) = best(true).map_or((None, None), |(&(p, _), &q)| (Some(price(p)), Some(q)));
    (bid, bsize, ask, asize)
}

// Write the pair ordering produced by Python's market grouping.
struct OrderedPairs<K, V>(Vec<(K, V)>);

impl<K: Serialize, V: Serialize> Serialize for OrderedPairs<K, V> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut map = serializer.serialize_map(Some(self.0.len()))?;
        for (key, value) in &self.0 {
            map.serialize_entry(key, value)?;
        }
        map.end()
    }
}

#[derive(Serialize)]
struct Report<'a> {
    states: &'a [State],
    cancels: &'a [Cancellation],
    prints: &'a [Print],
    mates: OrderedPairs<&'a str, &'a str>,
    mate_known_tw: OrderedPairs<&'a str, i64>,
}

pub(super) struct Decision<W> {
    writer: W,
    stream: String,
    end: i64,
    config: Config,
    query: usize,
    prev_tw: Option<i64>,
    emitted_start: usize,
    depth: HashMap<String, Depth>,
    first_market: HashMap<String, (String, i64)>,
    cancel_requests: HashMap<String, HashMap<(Level, i64), Vec<(usize, f64)>>>,
    cancel_prior: HashMap<String, CancelPrior>,
    cancel_diff: HashMap<usize, f64>,
    states: Vec<State>,
    cancels: Vec<Cancellation>,
    prints: Vec<Print>,
}

impl<W: Write> Decision<W> {
    pub(super) fn new(writer: W, mut config: Config, _lo_ns: i64, hi_ns: i64, stream: &str) -> Self {
        let mut cancel_requests: HashMap<String, HashMap<(Level, i64), Vec<(usize, f64)>>> = HashMap::new();
        for (asset, p, side, ms, requests) in config.cancels.drain(..) {
            if let Some(key) = level(p, &side) {
                cancel_requests.entry(asset).or_default().insert((key, ms), requests);
            }
        }
        let query_count = config.queries.len();
        Self {
            writer,
            stream: stream.into(),
            end: hi_ns,
            config,
            query: 0,
            prev_tw: None,
            emitted_start: 0,
            depth: HashMap::new(),
            first_market: HashMap::new(),
            cancel_requests,
            cancel_prior: HashMap::new(),
            cancel_diff: HashMap::new(),
            states: Vec::with_capacity(query_count),
            cancels: Vec::new(),
            prints: Vec::new(),
        }
    }

    fn reset(&mut self) {
        self.depth.clear();
        self.cancel_prior.clear();
    }

    fn mark_gap(&mut self) {
        for row in &mut self.states[self.emitted_start..] {
            row.2 = "unbracketed_gap";
        }
    }

    fn before(&mut self, book: &Book, tw: i64, integrity: &'static str) {
        self.emitted_start = self.states.len();
        while let Some((cutoff, token, id)) = self.config.queries.get(self.query) {
            if *cutoff > tw {
                break;
            }
            let observed = book.levels.get(token.as_str()).and_then(|levels| {
                let stamp = book.spans[token].last().expect("known book has a span").receipt;
                (cutoff.saturating_sub(stamp) <= self.config.depth_age_ns).then(|| top(levels, None))
            });
            self.states.push((*id, observed, integrity, tw));
            self.query += 1;
        }
    }

    fn remember_market(&mut self, asset: &str, market: &str, tw: i64) {
        if !market.is_empty() && !self.first_market.contains_key(asset) {
            self.first_market.insert(asset.into(), (market.into(), tw));
        }
    }

    fn record_depth(&mut self, book: &Book, assets: &[&str], tw: i64, snapshot: bool) {
        let mut reversed = false;
        for &asset in assets {
            if !book.levels.contains_key(asset) {
                reversed |= self.depth.remove(asset).is_some();
                self.cancel_prior.remove(asset);
                continue;
            }
            let span = book.spans[asset].len();
            let old = if let Some(mark) = self.depth.get_mut(asset) {
                let old = *mark;
                *mark = Depth { tw, span };
                Some(old)
            } else {
                self.depth.insert(asset.into(), Depth { tw, span });
                None
            };
            let same_span = old.is_some_and(|mark| mark.span == span);
            reversed |= old.is_some() && !same_span;
            if !self.cancel_requests.is_empty()
                && self.cancel_requests.contains_key(asset)
                && (!self.cancel_prior.contains_key(asset) || (old.is_some() && !same_span))
            {
                let fresh = old.is_some_and(|mark| same_span && tw.saturating_sub(mark.tw) <= self.config.depth_age_ns);
                self.cancel_prior.insert(asset.into(), CancelPrior { fresh, levels: Levels::new() });
            }
            // Deltas never modify the token's market identity.
            if snapshot && !self.first_market.contains_key(asset) {
                if let Some(market) = book.market_of.get(asset).and_then(serde_json::Value::as_str) {
                    self.remember_market(asset, market, tw);
                }
            }
        }
        if reversed {
            self.mark_gap();
        }
    }

    fn record_cancel(&mut self, book: &Book, items: &[Event<'_>], tw: i64) {
        if self.cancel_requests.is_empty() {
            return;
        }
        // A message applies all changes before it exposes each cancellation.
        for item in items {
            if let Event::Depth((_, _, _, asset, p, side, old, _, _, _)) = *item {
                if let Some(prior) = self.cancel_prior.get_mut(asset) {
                    if let Some(key) = level(p, side) {
                        prior.levels.entry(key).or_insert(old);
                    }
                }
            }
        }
        for item in items {
            let Event::Depth((_, ms, _, asset, p, side, old, new, _, _)) = *item else { continue };
            if old <= new {
                continue;
            }
            let Some(key) = level(p, side) else { continue };
            let Some(requests) = self.cancel_requests.get(asset).and_then(|rows| rows.get(&(key, ms))) else { continue };
            let near = requests
                .iter()
                .filter_map(|&(id, remaining)| {
                    let diff = (old - new - remaining).abs();
                    (diff <= 0.02_f64.max(0.02 * remaining) && diff < self.cancel_diff.get(&id).copied().unwrap_or(f64::INFINITY))
                        .then_some((id, diff))
                })
                .collect::<Vec<_>>();
            if near.is_empty() {
                continue;
            }
            let before = self
                .cancel_prior
                .get(asset)
                .filter(|prior| prior.fresh)
                .and_then(|prior| book.levels.get(asset).map(|levels| top(levels, Some(&prior.levels))));
            for (id, diff) in near {
                self.cancel_diff.insert(id, diff);
                self.cancels.push((id, tw, before));
            }
        }
    }
}

impl<W: Write> Sink for Decision<W> {
    const DECISION: bool = true;

    fn wants_depth_events(&self) -> bool {
        !self.cancel_requests.is_empty()
    }

    fn before_record(&mut self, book: &mut Book, tw: i64, _seq: u64, ctl: Option<&str>) -> io::Result<()> {
        if ctl == Some("receive_time_reversal") || self.prev_tw.is_some_and(|prev| tw < prev) {
            return Err(io::Error::new(io::ErrorKind::InvalidData, format!("non-monotonic receive clock in {}, at {tw}", self.stream)));
        }
        let stalled = self.prev_tw.is_some_and(|prev| tw.saturating_sub(prev) > self.config.stall_ns);
        let gap = stalled || ctl.is_some_and(|control| control != "subscribe_add");
        if self.prev_tw != Some(tw) {
            self.cancel_prior.clear();
            let integrity = if gap || self.prev_tw.is_none() { "unbracketed_gap" } else { "covered" };
            self.before(book, tw, integrity);
        } else if gap {
            self.mark_gap();
        }
        if stalled {
            book.levels.clear();
            self.reset();
        }
        self.prev_tw = Some(tw);
        Ok(())
    }

    fn message(&mut self, book: &Book, frame: Frame<'_>, items: &[Event<'_>]) -> io::Result<()> {
        if items.iter().any(|event| matches!(event, Event::Reset(_))) {
            self.reset();
            self.mark_gap();
            return Ok(());
        }
        if matches!(frame.kind, "book" | "price_change") {
            if self.cancel_requests.is_empty() {
                if book.reversed_depth {
                    self.mark_gap();
                }
                if frame.kind == "book" {
                    for &asset in frame.assets {
                        if let Some(market) = book.market_of.get(asset).and_then(serde_json::Value::as_str) {
                            self.remember_market(asset, market, frame.tw);
                        }
                    }
                }
            } else {
                self.record_depth(book, frame.assets, frame.tw, frame.kind == "book");
                self.record_cancel(book, items, frame.tw);
            }
        }
        if frame.kind == "last_trade_price" {
            for item in items {
                if let Event::Trade((n, ms, tw, asset, p, qty, side, tx, market)) = *item {
                    self.remember_market(asset, market, frame.tw);
                    if self.config.txs.contains(tx) {
                        self.prints.push((n, ms, tw, asset.into(), p, qty, side.into(), tx.into(), market.into()));
                    }
                }
            }
        }
        Ok(())
    }

    fn batch(&mut self, _events: &[Event<'_>]) -> io::Result<()> {
        Ok(())
    }

    fn finish(&mut self, book: Book) -> io::Result<()> {
        self.before(&book, self.end - 1, "right_censored");
        let mut market_groups = Vec::<Vec<&str>>::new();
        let mut market_ids = HashMap::new();
        // serde_json's preserve_order feature keeps the original token insertion order.
        for (token, market) in &book.market_of {
            if let Some(market) = market.as_str().filter(|m| !m.is_empty()) {
                let id = *market_ids.entry(market).or_insert_with(|| {
                    market_groups.push(Vec::new());
                    market_groups.len() - 1
                });
                market_groups[id].push(token);
            }
        }
        let mut mates = Vec::new();
        let mut witnesses = Vec::new();
        for pair in market_groups {
            if let [a, b] = pair.as_slice() {
                mates.extend([(*a, *b), (*b, *a)]);
                if let (Some((am, at)), Some((bm, bt))) = (self.first_market.get(*a), self.first_market.get(*b)) {
                    if am == bm && book.market_of[*a].as_str() == Some(am) {
                        witnesses.extend([(*a, *at.max(bt)), (*b, *at.max(bt))]);
                    }
                }
            }
        }
        let report = Report {
            states: &self.states,
            cancels: &self.cancels,
            prints: &self.prints,
            mates: OrderedPairs(mates),
            mate_known_tw: OrderedPairs(witnesses),
        };
        super::emit(&mut self.writer, &report)?;
        self.writer.flush()
    }
}
