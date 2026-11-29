//! Streaming fingerprint candidate selection and follow-forward in tape order.

use std::collections::{HashMap, HashSet};

type Token = u32;
type Wallet = usize;
type Key = (Token, u64);
type Placement = (Key, i64);
const NO_END: usize = usize::MAX;

#[derive(Clone, Copy)]
struct Size {
    quantity: f64,
    tolerance: f64,
}

impl Size {
    fn matches(self, quantity: f64) -> bool {
        (quantity - self.quantity).abs() <= self.tolerance
    }
}

#[derive(Clone, Copy)]
struct Depth {
    offset: usize,
    token: Token,
    price: f64,
    venue_ms: i64,
    old_size: f64,
    new_size: f64,
    buy: bool,
}

impl Depth {
    fn key(self) -> Key {
        // The Python dictionary treats signed zeros as the same price.
        (self.token, if self.price == 0.0 { 0 } else { self.price.to_bits() })
    }

    fn delta(self) -> f64 {
        self.new_size - self.old_size
    }
}

#[repr(u8)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Reason {
    Censored,
    VenueTimeInversion,
    LevelBelow,
    LevelZero,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Resolved {
    reason: Reason,
    end: usize,
}

impl Resolved {
    fn unknown(reason: Reason) -> Self {
        Self { reason, end: NO_END }
    }
}

struct Follow {
    offset: usize,
    level_index: usize,
    start_ms: i64,
    previous_ms: i64,
    span_end: i64,
    min_size: f64,
    below: bool,
    waiting: Vec<(Wallet, usize)>,
}

impl Follow {
    fn end(&self) -> Resolved {
        Resolved::unknown(if self.below { Reason::LevelBelow } else { Reason::Censored })
    }

    fn step(&mut self, depth: Depth, spans: &[[i64; 2]]) -> Option<Resolved> {
        if depth.venue_ms > self.span_end {
            return Some(self.end());
        }
        if depth.venue_ms < self.previous_ms {
            return Some(Resolved::unknown(Reason::VenueTimeInversion));
        }
        self.previous_ms = depth.venue_ms;
        if depth.venue_ms < self.start_ms {
            return None;
        }
        if depth.new_size == 0.0 {
            let mut overlap = spans.iter().filter(|&&[a, b]| a <= depth.venue_ms && b >= self.start_ms);
            let known = overlap.next().is_some_and(|&[a, b]| a <= self.start_ms && depth.venue_ms <= b) && overlap.next().is_none();
            return Some(if known {
                Resolved { reason: Reason::LevelZero, end: depth.offset }
            } else {
                Resolved::unknown(Reason::Censored)
            });
        }
        self.below |= depth.new_size < self.min_size;
        None
    }
}

#[derive(Default)]
struct Ledger {
    active: HashSet<Token>,
    sizes: Vec<Size>,
    own: HashMap<Placement, u64>,
    other: HashMap<Placement, u64>,
    counts: Vec<Counts>,
}

#[repr(C)]
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub struct Counts {
    own: u64,
    other: u64,
    candidates: u64,
    control: u64,
}

#[repr(C)]
#[derive(Debug)]
pub struct Candidate {
    offset: usize,
    level_index: usize,
    end: usize,
    wallet: Wallet,
    size_index: usize,
    reason: u8,
}

#[derive(Default)]
struct Live {
    ordinal: u64,
    pending: Vec<Follow>,
}

pub struct Attribution {
    spans: HashMap<Token, Vec<[i64; 2]>>,
    abs_tol: f64,
    rel_tol: f64,
    wallets: Vec<Ledger>,
    index: HashMap<Key, usize>,
    live: HashMap<Key, Live>,
    ordinal: u64,
    emitted: Vec<Candidate>,
}

fn emit(output: &mut Vec<Candidate>, offset: usize, level_index: usize, waiting: Vec<(Wallet, usize)>, result: Resolved) {
    output.extend(waiting.into_iter().map(|(wallet, size_index)| Candidate {
        offset,
        level_index,
        end: result.end,
        wallet,
        size_index,
        reason: result.reason as u8,
    }));
}

fn use_one(known: &mut HashMap<Placement, u64>, placement: Placement) -> bool {
    if let Some(count) = known.get_mut(&placement) {
        if *count > 0 {
            *count -= 1;
            return true;
        }
    }
    false
}

impl Attribution {
    fn depth(&mut self, depth: Depth) {
        if !depth.buy {
            return;
        }
        let delta = depth.delta();
        let key = depth.key();
        let counter = self.index.entry(key).or_default();
        let level_index = *counter;
        *counter += 1;
        let spans = self.spans.get(&depth.token).map(Vec::as_slice).unwrap_or_default();
        if let Some(live) = self.live.get_mut(&key) {
            let emitted = &mut self.emitted;
            // retain_mut visits the vector in placement order, even on terminal events.
            live.pending.retain_mut(|follow| {
                if let Some(result) = follow.step(depth, spans) {
                    emit(emitted, follow.offset, follow.level_index, std::mem::take(&mut follow.waiting), result);
                    false
                } else {
                    true
                }
            });
            if live.pending.is_empty() {
                self.live.remove(&key);
            }
        }

        let mut waiting = Vec::new();
        let placement = (key, depth.venue_ms);
        for (wallet_index, wallet) in self.wallets.iter_mut().enumerate() {
            let Some(i) = wallet.sizes.iter().position(|size| size.matches(delta)) else {
                continue;
            };
            let counts = &mut wallet.counts[i];
            if !wallet.active.contains(&depth.token) {
                counts.control += 1;
            } else if use_one(&mut wallet.own, placement) {
                counts.own += 1;
            } else if use_one(&mut wallet.other, placement) {
                counts.other += 1;
            } else {
                counts.candidates += 1;
                waiting.push((wallet_index, i));
            }
        }
        if waiting.is_empty() {
            return;
        }
        let mut containing = spans.iter().filter(|&&[a, b]| a <= depth.venue_ms && depth.venue_ms <= b);
        if let (Some(&[_, span_end]), None) = (containing.next(), containing.next()) {
            let live = self.live.entry(key).or_insert_with(|| {
                self.ordinal += 1;
                Live { ordinal: self.ordinal, pending: Vec::new() }
            });
            let tolerance = self.abs_tol.max(self.rel_tol * delta);
            live.pending.push(Follow {
                offset: depth.offset,
                level_index,
                start_ms: depth.venue_ms,
                previous_ms: depth.venue_ms,
                span_end,
                min_size: delta - tolerance,
                below: false,
                waiting,
            });
        } else {
            emit(&mut self.emitted, depth.offset, level_index, waiting, Resolved::unknown(Reason::Censored));
        }
    }

    fn finish(&mut self) {
        self.emitted.clear();
        // Python dict order is insertion order, with a new ordinal when a key
        // drains and a later placement inserts it again.
        let mut live: Vec<_> = self.live.drain().map(|(_, live)| live).collect();
        live.sort_unstable_by_key(|entry| entry.ordinal);
        for entry in live {
            for follow in entry.pending {
                let result = follow.end();
                emit(&mut self.emitted, follow.offset, follow.level_index, follow.waiting, result);
            }
        }
    }
}

#[repr(C)]
pub struct WalletSize {
    wallet: Wallet,
    quantity: f64,
    tolerance: f64,
}

#[repr(C)]
pub struct ActiveToken {
    wallet: Wallet,
    token: Token,
}

#[repr(C)]
pub struct KnownPlacement {
    wallet: Wallet,
    price: f64,
    venue_ms: i64,
    count: u64,
    token: Token,
    own: u8,
}

#[repr(C)]
pub struct TokenSpan {
    start: i64,
    end: i64,
    token: Token,
}

#[repr(C)]
pub struct Configuration {
    wallet_count: usize,
    sizes: *const WalletSize,
    size_count: usize,
    active: *const ActiveToken,
    active_count: usize,
    known: *const KnownPlacement,
    known_count: usize,
    spans: *const TokenSpan,
    span_count: usize,
    abs_tol: f64,
    rel_tol: f64,
}

/// # Safety
/// config and its arrays must be initialized and readable for their declared lengths.
/// Nonempty arrays must be aligned and nonnull. Wallet indexes must be in range.
#[no_mangle]
pub unsafe extern "C" fn om_attribute_new(config: *const Configuration) -> *mut Attribution {
    let config = unsafe { &*config };
    let mut state = Attribution {
        spans: HashMap::new(),
        abs_tol: config.abs_tol,
        rel_tol: config.rel_tol,
        wallets: (0..config.wallet_count).map(|_| Ledger::default()).collect(),
        index: HashMap::new(),
        live: HashMap::new(),
        ordinal: 0,
        emitted: Vec::new(),
    };
    for row in unsafe { input(config.sizes, config.size_count) } {
        let wallet = &mut state.wallets[row.wallet];
        wallet.sizes.push(Size { quantity: row.quantity, tolerance: row.tolerance });
        wallet.counts.push(Counts::default());
    }
    for row in unsafe { input(config.active, config.active_count) } {
        state.wallets[row.wallet].active.insert(row.token);
    }
    for row in unsafe { input(config.known, config.known_count) } {
        let wallet = &mut state.wallets[row.wallet];
        let known = if row.own != 0 { &mut wallet.own } else { &mut wallet.other };
        let bits = if row.price == 0.0 { 0 } else { row.price.to_bits() };
        known.insert(((row.token, bits), row.venue_ms), row.count);
    }
    for row in unsafe { input(config.spans, config.span_count) } {
        state.spans.entry(row.token).or_default().push([row.start, row.end]);
    }
    Box::into_raw(Box::new(state))
}

unsafe fn input<'a, T>(base: *const T, count: usize) -> &'a [T] {
    if count == 0 {
        &[]
    } else {
        unsafe { std::slice::from_raw_parts(base, count) }
    }
}

const PACKED_SIZE: usize = 56;

fn decode_depth(offset: usize, record: &[u8]) -> Option<Depth> {
    if record[0] != 0 || record[1] != 0 {
        return None;
    }
    Some(Depth {
        offset,
        token: u32::from_le_bytes(record[4..8].try_into().unwrap()),
        venue_ms: i64::from_le_bytes(record[16..24].try_into().unwrap()),
        price: f64::from_le_bytes(record[32..40].try_into().unwrap()),
        old_size: f64::from_le_bytes(record[40..48].try_into().unwrap()),
        new_size: f64::from_le_bytes(record[48..56].try_into().unwrap()),
        buy: true,
    })
}

/// # Safety
/// state must be a uniquely borrowed live instance. Records must designate count
/// packed 56-byte events in receive order. offset is the first record's global index.
#[no_mangle]
pub unsafe extern "C" fn om_attribute_feed(state: *mut Attribution, records: *const u8, count: usize, offset: usize) -> usize {
    let state = unsafe { &mut *state };
    let records = unsafe { input(records, count * PACKED_SIZE) };
    state.emitted.clear();
    for (index, record) in records.chunks_exact(PACKED_SIZE).enumerate() {
        if let Some(depth) = decode_depth(offset + index, record) {
            state.depth(depth);
        }
    }
    state.emitted.len()
}

/// # Safety
/// state must be a uniquely borrowed live instance. Drain pending candidates once
/// after the last block, then read the emitted rows before destroying the instance.
#[no_mangle]
pub unsafe extern "C" fn om_attribute_finish(state: *mut Attribution) -> usize {
    let state = unsafe { &mut *state };
    state.finish();
    state.emitted.len()
}

/// # Safety
/// state must designate a live instance. The returned pointer remains valid until
/// the next feed/finish or destruction. Its length is the last feed/finish return.
#[no_mangle]
pub unsafe extern "C" fn om_attribute_candidates(state: *const Attribution) -> *const Candidate {
    unsafe { &*state }.emitted.as_ptr()
}

/// # Safety
/// state must designate a live instance and index must be a configured wallet.
/// The array contains one row per supplied fingerprint size of that wallet.
#[no_mangle]
pub unsafe extern "C" fn om_attribute_counts(state: *const Attribution, index: Wallet) -> *const Counts {
    let state = unsafe { &*state };
    state.wallets[index].counts.as_ptr()
}

/// # Safety
/// Pass a pointer received from om_attribute_new exactly once after all reads finish.
#[no_mangle]
pub unsafe extern "C" fn om_attribute_free(state: *mut Attribution) {
    drop(unsafe { Box::from_raw(state) });
}

#[cfg(test)]
mod tests {
    use super::*;

    fn level(offset: usize, ms: i64, size: f64) -> Depth {
        Depth { offset, token: 1, price: 0.4, venue_ms: ms, old_size: 0.0, new_size: size, buy: true }
    }

    fn follow() -> Follow {
        Follow {
            offset: 10,
            level_index: 3,
            start_ms: 20,
            previous_ms: 20,
            span_end: 50,
            min_size: 9.9,
            below: false,
            waiting: vec![(0, 0)],
        }
    }

    #[test]
    fn overlapping_coverage_censors_an_otherwise_known_removal() {
        assert_eq!(follow().step(level(12, 30, 0.0), &[[10, 50], [25, 29]]), Some(Resolved::unknown(Reason::Censored)));
        assert_eq!(follow().step(level(12, 30, 0.0), &[[10, 50]]), Some(Resolved { reason: Reason::LevelZero, end: 12 }));
    }

    #[test]
    fn inversion_beats_the_below_size_fallback() {
        let mut follow = follow();
        assert_eq!(follow.step(level(11, 30, 4.0), &[[10, 50]]), None);
        assert_eq!(follow.end(), Resolved::unknown(Reason::LevelBelow));
        assert_eq!(follow.step(level(12, 29, 0.0), &[[10, 50]]), Some(Resolved::unknown(Reason::VenueTimeInversion)));
    }
}
