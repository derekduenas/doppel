//! Streaming adapter for strict, record-grouped International CLOB replay.
mod intlbook_decision;
mod intlbook_packed;

use doppel_tape::segment::segment_path;
use serde::de::{self, value::MapAccessDeserializer, MapAccess, Visitor};
use serde::{Deserialize, Deserializer, Serialize};
use serde_json::{Map, Value};
use std::borrow::Cow;
use std::collections::{BTreeMap, HashMap};
use std::fmt;
use std::fs::File;
use std::io::{self, BufRead, BufReader, BufWriter, Write};
use std::marker::PhantomData;
use std::path::Path;

const NS: i64 = 1_000_000_000;
const HOUR: i64 = 3600 * NS;
type Level = (i32, bool);
type Levels = BTreeMap<Level, f64>;
type Invalid = ();

#[derive(Serialize)]
#[serde(untagged)]
enum Event<'a> {
    Depth((u8, i64, i64, &'a str, f64, &'a str, f64, f64, &'a str, &'a str)),
    Trade((u8, i64, i64, &'a str, f64, f64, &'a str, &'a str, &'a str)),
    Reset((u8, i64, &'a str)),
}

#[derive(Default)]
struct Book {
    levels: HashMap<String, Levels>,
    spans: HashMap<String, Vec<Span>>,
    market_of: Map<String, Value>,
    counts: Map<String, Value>,
    dropped: u64,
    skip_depth_events: bool,
    reversed_depth: bool,
}

// Retain the public pair shape for native JSON and packed replay metadata.
struct Span {
    opening: i64,
    closing: i64,
    receipt: i64,
}

impl Serialize for Span {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        [self.opening, self.closing].serialize(serializer)
    }
}

/// Serde structs also accept positional sequences. The venue schema admits objects only.
struct Object<T>(T);

impl<'de, T: Deserialize<'de>> Deserialize<'de> for Object<T> {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct ObjectVisitor<T>(PhantomData<T>);
        impl<'de, T: Deserialize<'de>> Visitor<'de> for ObjectVisitor<T> {
            type Value = Object<T>;
            fn expecting(&self, output: &mut fmt::Formatter<'_>) -> fmt::Result {
                output.write_str("a JSON object")
            }
            fn visit_map<A: MapAccess<'de>>(self, map: A) -> Result<Self::Value, A::Error> {
                T::deserialize(MapAccessDeserializer::new(map)).map(Object)
            }
        }
        deserializer.deserialize_map(ObjectVisitor(PhantomData))
    }
}

#[derive(Deserialize)]
struct TapeRecord<'a> {
    #[serde(borrow)]
    stream: Cow<'a, str>,
    seq: u64,
    tw: i64,
    crc: u64,
    #[serde(borrow)]
    raw: Cow<'a, str>,
    #[serde(skip)]
    invalid_raw: bool,
    #[serde(borrow)]
    meta: Option<Object<TapeMeta<'a>>>,
}

#[derive(Deserialize)]
struct TapeMeta<'a> {
    #[serde(borrow)]
    ctl: Option<Cow<'a, str>>,
}

#[derive(Default)]
enum WireNumber<'a> {
    #[default]
    Missing,
    Integer(i64),
    Real(f64),
    Text(Cow<'a, str>),
}

impl<'de: 'a, 'a> Deserialize<'de> for WireNumber<'a> {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct Scalar;
        impl<'de> Visitor<'de> for Scalar {
            type Value = WireNumber<'de>;
            fn expecting(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
                out.write_str("a number or numeric string")
            }
            fn visit_borrowed_str<E: de::Error>(self, value: &'de str) -> Result<Self::Value, E> {
                Ok(WireNumber::Text(Cow::Borrowed(value)))
            }
            fn visit_str<E: de::Error>(self, value: &str) -> Result<Self::Value, E> {
                Ok(WireNumber::Text(Cow::Owned(value.to_owned())))
            }
            fn visit_i64<E: de::Error>(self, value: i64) -> Result<Self::Value, E> {
                Ok(WireNumber::Integer(value))
            }
            fn visit_u64<E: de::Error>(self, value: u64) -> Result<Self::Value, E> {
                Ok(i64::try_from(value).map(WireNumber::Integer).unwrap_or(WireNumber::Real(value as f64)))
            }
            fn visit_f64<E: de::Error>(self, value: f64) -> Result<Self::Value, E> {
                Ok(WireNumber::Real(value))
            }
        }
        deserializer.deserialize_any(Scalar)
    }
}

impl WireNumber<'_> {
    fn float(&self) -> Result<f64, Invalid> {
        match self {
            Self::Missing => Err(()),
            Self::Integer(value) => Ok(*value as f64),
            Self::Real(value) => Ok(*value),
            Self::Text(value) => value.trim().parse().map_err(|_| ()),
        }
    }

    fn timestamp(&self) -> Option<i64> {
        let ms = match self {
            Self::Integer(ms) => *ms,
            Self::Text(text) if !text.is_empty() && text.bytes().all(|b| b.is_ascii_digit()) => text.parse().ok()?,
            _ => return None,
        };
        (ms > 0).then_some(ms)
    }
}

#[derive(Deserialize)]
struct WireLevel<'a> {
    #[serde(borrow, default)]
    asset_id: Cow<'a, str>,
    #[serde(borrow, default)]
    side: Cow<'a, str>,
    #[serde(borrow, default)]
    price: WireNumber<'a>,
    #[serde(borrow, default)]
    size: WireNumber<'a>,
}

impl WireLevel<'_> {
    fn level(&self, side: &str) -> Result<(Level, f64), Invalid> {
        checked_level(self.price.float()?, self.size.float()?, side)
    }
}

#[derive(Deserialize)]
struct WireMessage<'a> {
    #[serde(borrow)]
    event_type: Cow<'a, str>,
    #[serde(borrow, default)]
    asset_id: Cow<'a, str>,
    #[serde(borrow, default)]
    market: Cow<'a, str>,
    #[serde(borrow, default)]
    timestamp: WireNumber<'a>,
    #[serde(borrow, default)]
    transaction_hash: Cow<'a, str>,
    #[serde(borrow, default)]
    side: Cow<'a, str>,
    #[serde(borrow, default)]
    price: WireNumber<'a>,
    #[serde(borrow, default)]
    size: WireNumber<'a>,
    #[serde(borrow)]
    bids: Option<Vec<Object<WireLevel<'a>>>>,
    #[serde(borrow)]
    asks: Option<Vec<Object<WireLevel<'a>>>>,
    #[serde(borrow)]
    price_changes: Option<Vec<Object<WireLevel<'a>>>>,
}

fn number(value: &Value) -> Result<f64, Invalid> {
    value.as_f64().or_else(|| value.as_str()?.trim().parse().ok()).ok_or(())
}

fn level(row: &Value, side: &str) -> Result<(Level, f64), Invalid> {
    checked_level(number(&row["price"])?, number(&row["size"])?, side)
}

fn checked_level(price: f64, size: f64, side: &str) -> Result<(Level, f64), Invalid> {
    // Formatting rounds the actual IEEE-754 input before conversion to the discrete key,
    // so an exact half between ticks does not get moved by an intermediate multiplication.
    if !price.is_finite() || !size.is_finite() || size < 0.0 {
        return Err(());
    }
    let scaled = (price * 10_000.0).round();
    let rounded = if scaled / 10_000.0 == price { price } else { format!("{price:.4}").parse().map_err(|_| ())? };
    if !(0.0..=1.0).contains(&rounded) {
        return Err(());
    }
    let sell = match side {
        "BUY" => false,
        "SELL" => true,
        _ => return Err(()),
    };
    Ok((((rounded * 10_000.0).round() as i32, sell), size))
}

fn depth<'a>(ms: i64, tw: i64, a: &'a str, k: Level, old: f64, new: f64, src: &'a str, market: &'a str) -> Event<'a> {
    Event::Depth((0, ms, tw, a, f64::from(k.0) / 10_000.0, if k.1 { "SELL" } else { "BUY" }, old, new, src, market))
}

fn timestamp(value: &Value) -> Option<i64> {
    value
        .as_i64()
        .or_else(|| {
            let text = value.as_str()?;
            (!text.is_empty() && text.bytes().all(|b| b.is_ascii_digit())).then(|| text.parse().ok()).flatten()
        })
        .filter(|&ms| ms > 0)
}

fn optional_str(value: &Value) -> Result<&str, Invalid> {
    match value {
        Value::Null | Value::Bool(false) => Ok(""),
        _ => value.as_str().ok_or(()),
    }
}

impl Book {
    fn count(&mut self, name: &str) {
        let count = self.counts.get(name).and_then(Value::as_u64).unwrap_or(0);
        self.counts.insert(name.into(), (count + 1).into());
    }

    fn check_time(&mut self, asset: &str, ms: i64) {
        if self.levels.contains_key(asset) && ms < self.spans[asset].last().unwrap().closing {
            self.levels.remove(asset);
            self.count("reset:asset_venue_time_reversal");
            self.reversed_depth = true;
        }
    }

    fn apply<'a>(&mut self, m: &'a Value, tw: i64, kind: &str, out: &mut Vec<Event<'a>>) -> Result<(), Invalid> {
        let Some(ms) = timestamp(&m["timestamp"]) else {
            if kind == "last_trade_price" {
                self.count("unclocked_prints");
            } else {
                self.levels.clear();
                self.count("reset:invalid_venue_time");
            }
            return Ok(());
        };
        let market = optional_str(&m["market"])?;
        match kind {
            "book" => {
                let a = m["asset_id"].as_str().ok_or(())?;
                self.check_time(a, ms);
                let bids = m["bids"].as_array().ok_or(())?;
                let asks = m["asks"].as_array().ok_or(())?;
                let rows = bids.iter().map(|row| level(row, "BUY")).chain(asks.iter().map(|row| level(row, "SELL")));
                self.snapshot(a, ms, tw, market, rows, out)?;
            }
            "price_change" => {
                for change in m["price_changes"].as_array().ok_or(())? {
                    let a = change["asset_id"].as_str().ok_or(())?;
                    self.change(a, ms, tw, market, || level(change, change["side"].as_str().ok_or(())?), out)?;
                }
            }
            "last_trade_price" => {
                let a = optional_str(&m["asset_id"])?;
                if !a.is_empty() {
                    let side = m["side"].as_str().ok_or(())?;
                    let tx = optional_str(&m["transaction_hash"])?;
                    self.trade(a, ms, tw, market, side, tx, level(m, side)?, out)?;
                }
            }
            _ => unreachable!(),
        }
        Ok(())
    }

    fn snapshot<'a>(
        &mut self,
        asset: &'a str,
        ms: i64,
        tw: i64,
        market: &'a str,
        rows: impl Iterator<Item = Result<(Level, f64), Invalid>>,
        out: &mut Vec<Event<'a>>,
    ) -> Result<(), Invalid> {
        if asset.is_empty() {
            return Err(());
        }
        let mut next = Levels::new();
        for row in rows {
            let (key, size) = row?;
            if next.insert(key, size).is_some() {
                return Err(());
            }
        }
        next.retain(|_, size| *size > 0.0);
        if let Some(old) = self.levels.get(asset).filter(|_| !self.skip_depth_events) {
            // Both books already sort by price and then side, exactly like Python's
            // sorted union of keys. Diff directly without sorting and looking up again.
            let mut before = old.iter().peekable();
            let mut after = next.iter().peekable();
            loop {
                let (key, old_size, new_size) = match (before.peek(), after.peek()) {
                    (Some((k, _)), Some((l, _))) if k == l => {
                        let (&key, &o) = before.next().unwrap();
                        let (_, &n) = after.next().unwrap();
                        (key, o, n)
                    }
                    (Some((k, _)), Some((l, _))) if k < l => {
                        let (&key, &size) = before.next().unwrap();
                        (key, size, 0.0)
                    }
                    (_, Some(_)) => {
                        let (&key, &size) = after.next().unwrap();
                        (key, 0.0, size)
                    }
                    (Some(_), None) => {
                        let (&key, &size) = before.next().unwrap();
                        (key, size, 0.0)
                    }
                    (None, None) => break,
                };
                if old_size != new_size {
                    out.push(depth(ms, tw, asset, key, old_size, new_size, "book", market));
                }
            }
        } else if !self.levels.contains_key(asset) {
            self.spans.entry(asset.to_owned()).or_default().push(Span { opening: ms, closing: ms, receipt: tw });
        }
        self.levels.insert(asset.to_owned(), next);
        self.market_of.insert(asset.to_owned(), market.into());
        let span = self.spans.get_mut(asset).unwrap().last_mut().unwrap();
        span.closing = ms;
        span.receipt = tw;
        Ok(())
    }

    fn change<'a>(
        &mut self,
        asset: &'a str,
        ms: i64,
        tw: i64,
        market: &'a str,
        row: impl FnOnce() -> Result<(Level, f64), Invalid>,
        out: &mut Vec<Event<'a>>,
    ) -> Result<(), Invalid> {
        if asset.is_empty() {
            return Err(());
        }
        let Some(levels) = self.levels.get_mut(asset) else {
            self.dropped += 1;
            return Ok(());
        };
        let span = self.spans.get_mut(asset).unwrap().last_mut().unwrap();
        if ms < span.closing {
            self.levels.remove(asset);
            self.count("reset:asset_venue_time_reversal");
            self.reversed_depth = true;
            self.dropped += 1;
            return Ok(());
        }
        let (key, new_size) = row()?;
        let old_size = if new_size == 0.0 { levels.remove(&key) } else { levels.insert(key, new_size) }.unwrap_or(0.0);
        span.closing = ms;
        span.receipt = tw;
        if !self.skip_depth_events && old_size != new_size {
            out.push(depth(ms, tw, asset, key, old_size, new_size, "price_change", market));
        }
        Ok(())
    }

    fn trade<'a>(
        &mut self,
        asset: &'a str,
        ms: i64,
        tw: i64,
        market: &'a str,
        side: &'a str,
        tx: &'a str,
        (key, size): (Level, f64),
        out: &mut Vec<Event<'a>>,
    ) -> Result<(), Invalid> {
        if size == 0.0 {
            return Err(());
        }
        if !market.is_empty() && !self.market_of.contains_key(asset) {
            self.market_of.insert(asset.to_owned(), market.into());
        }
        out.push(Event::Trade((1, ms, tw, asset, f64::from(key.0) / 10_000.0, size, side, tx, market)));
        Ok(())
    }

    fn apply_typed<'a>(&mut self, m: &'a WireMessage<'_>, ms: Option<i64>, tw: i64, out: &mut Vec<Event<'a>>) -> Result<(), Invalid> {
        let kind = m.event_type.as_ref();
        let Some(ms) = ms else {
            if kind == "last_trade_price" {
                self.count("unclocked_prints");
            } else {
                self.levels.clear();
                self.count("reset:invalid_venue_time");
            }
            return Ok(());
        };
        match kind {
            "book" => {
                self.check_time(&m.asset_id, ms);
                let rows = m
                    .bids
                    .as_ref()
                    .ok_or(())?
                    .iter()
                    .map(|row| row.0.level("BUY"))
                    .chain(m.asks.as_ref().ok_or(())?.iter().map(|row| row.0.level("SELL")));
                self.snapshot(&m.asset_id, ms, tw, &m.market, rows, out)?;
            }
            "price_change" => {
                for Object(change) in m.price_changes.as_ref().ok_or(())? {
                    self.change(&change.asset_id, ms, tw, &m.market, || change.level(&change.side), out)?;
                }
            }
            "last_trade_price" => {
                if !m.asset_id.is_empty() {
                    let level = checked_level(m.price.float()?, m.size.float()?, &m.side)?;
                    self.trade(&m.asset_id, ms, tw, &m.market, &m.side, &m.transaction_hash, level, out)?;
                }
            }
            _ => unreachable!(),
        }
        Ok(())
    }

    fn apply_frame<'a>(
        &mut self,
        kind: Option<&str>,
        tw: i64,
        events: &mut Vec<Event<'a>>,
        apply: impl FnOnce(&mut Self, &mut Vec<Event<'a>>) -> Result<(), Invalid>,
    ) {
        self.reversed_depth = false;
        match kind {
            Some(kind @ ("book" | "price_change" | "last_trade_price")) => {
                let before = events.len();
                if apply(self, events).is_err() {
                    events.truncate(before);
                    if kind == "last_trade_price" {
                        self.count("malformed_prints");
                    } else {
                        self.levels.clear();
                        events.push(Event::Reset((2, tw, "malformed_message")));
                    }
                }
            }
            Some("tick_size_change" | "best_bid_ask" | "new_market" | "market_resolved") => (),
            _ => {
                self.levels.clear();
                events.push(Event::Reset((2, tw, "unknown_message")));
            }
        }
    }
}

fn emit(writer: &mut impl Write, row: &impl Serialize) -> io::Result<()> {
    serde_json::to_writer(&mut *writer, row)?;
    writer.write_all(b"\n")
}

trait Sink {
    const DECISION: bool = false;
    fn wants_depth_events(&self) -> bool {
        true
    }
    fn before_record(&mut self, _book: &mut Book, _tw: i64, _seq: u64, _ctl: Option<&str>) -> io::Result<()> {
        Ok(())
    }
    fn message(&mut self, _book: &Book, _frame: Frame<'_>, _items: &[Event<'_>]) -> io::Result<()> {
        Ok(())
    }
    fn batch(&mut self, events: &[Event<'_>]) -> io::Result<()>;
    fn finish(&mut self, book: Book) -> io::Result<()>;
}

struct Frame<'a> {
    pub kind: &'a str,
    pub tw: i64,
    pub assets: &'a [&'a str],
}

impl Frame<'_> {
    fn reset(tw: i64) -> Self {
        Self { kind: "", tw, assets: &[] }
    }
}

struct JsonSink<W>(W);

impl<W: Write> Sink for JsonSink<W> {
    fn batch(&mut self, events: &[Event<'_>]) -> io::Result<()> {
        if events.is_empty() {
            Ok(())
        } else {
            emit(&mut self.0, &events)
        }
    }

    fn finish(&mut self, book: Book) -> io::Result<()> {
        let levels: HashMap<_, Vec<_>> = book
            .levels
            .into_iter()
            .map(|(asset, levels)| {
                let rows = levels
                    .into_iter()
                    .map(|((ticks, sell), size)| (f64::from(ticks) / 10_000.0, if sell { "SELL" } else { "BUY" }, size))
                    .collect();
                (asset, rows)
            })
            .collect();
        emit(&mut self.0, &(book.dropped, book.counts, book.spans, book.market_of, levels))
    }
}

fn inert(kind: Option<&str>) -> bool {
    matches!(kind, Some("tick_size_change" | "best_bid_ask" | "new_market" | "market_resolved"))
}

// The reference calls int(timestamp) for non-depth messages, even though the
// resulting number is unused. Accept decimal digits, not other Unicode numerals.
fn python_int_text(text: &str) -> bool {
    if text.is_empty() {
        return true;
    }
    let text = text.trim();
    let text = text.strip_prefix(['+', '-']).unwrap_or(text);
    let mut digits = 0;
    let mut previous_digit = false;
    for ch in text.chars() {
        if ch == '_' && previous_digit {
            previous_digit = false;
            continue;
        }
        if !decimal_digit(ch) {
            return false;
        }
        previous_digit = true;
        digits += 1;
    }
    previous_digit && digits <= 4300
}

fn decimal_digit(ch: char) -> bool {
    if ch.is_ascii() {
        return ch.is_ascii_digit();
    }
    // Non-ASCII General_Category=Decimal_Number ranges, Unicode 15.
    matches!(ch as u32,
          0x660..=0x669 | 0x6f0..=0x6f9 | 0x7c0..=0x7c9 | 0x966..=0x96f | 0x9e6..=0x9ef
        | 0xa66..=0xa6f | 0xae6..=0xaef | 0xb66..=0xb6f | 0xbe6..=0xbef | 0xc66..=0xc6f
        | 0xce6..=0xcef | 0xd66..=0xd6f | 0xde6..=0xdef | 0xe50..=0xe59 | 0xed0..=0xed9
        | 0xf20..=0xf29 | 0x1040..=0x1049 | 0x1090..=0x1099 | 0x17e0..=0x17e9 | 0x1810..=0x1819
        | 0x1946..=0x194f | 0x19d0..=0x19d9 | 0x1a80..=0x1a89 | 0x1a90..=0x1a99 | 0x1b50..=0x1b59
        | 0x1bb0..=0x1bb9 | 0x1c40..=0x1c49 | 0x1c50..=0x1c59 | 0xa620..=0xa629 | 0xa8d0..=0xa8d9
        | 0xa900..=0xa909 | 0xa9d0..=0xa9d9 | 0xa9f0..=0xa9f9 | 0xaa50..=0xaa59 | 0xabf0..=0xabf9
        | 0xff10..=0xff19 | 0x104a0..=0x104a9 | 0x10d30..=0x10d39 | 0x11066..=0x1106f | 0x110f0..=0x110f9
        | 0x11136..=0x1113f | 0x111d0..=0x111d9 | 0x112f0..=0x112f9 | 0x11450..=0x11459 | 0x114d0..=0x114d9
        | 0x11650..=0x11659 | 0x116c0..=0x116c9 | 0x11730..=0x11739 | 0x118e0..=0x118e9 | 0x11950..=0x11959
        | 0x11c50..=0x11c59 | 0x11d50..=0x11d59 | 0x11da0..=0x11da9 | 0x11f50..=0x11f59 | 0x16a60..=0x16a69
        | 0x16ac0..=0x16ac9 | 0x16b50..=0x16b59 | 0x1d7ce..=0x1d7ff | 0x1e140..=0x1e149 | 0x1e2f0..=0x1e2f9
        | 0x1e4f0..=0x1e4f9 | 0x1e950..=0x1e959 | 0x1fbf0..=0x1fbf9
    )
}

fn reset<S: Sink>(book: &mut Book, out: &mut S, tw: i64, why: &str) -> io::Result<()> {
    book.levels.clear();
    let events = [Event::Reset((2, tw, why))];
    if S::DECISION {
        out.message(book, Frame::reset(tw), &events)
    } else {
        out.batch(&events)
    }
}

fn control<S: Sink>(book: &mut Book, out: &mut S, tw: i64, within: bool, why: &str) -> io::Result<()> {
    if S::DECISION {
        if !within {
            return Ok(());
        }
        out.before_record(book, tw, 0, Some(why))?;
    }
    reset(book, out, tw, why)
}

fn read_unusual_record(line: &[u8], path: &Path) -> io::Result<TapeRecord<'static>> {
    let value: Value = serde_json::from_slice(line)?;
    let invalid = || io::Error::new(io::ErrorKind::InvalidData, format!("invalid record scope in {}", path.display()));
    let raw = value["raw"].as_str();
    let crc = value["crc"].as_u64();
    if Some(u64::from(crc32fast::hash(raw.unwrap_or("").as_bytes()))) != crc {
        return Err(io::Error::new(io::ErrorKind::InvalidData, format!("CRC mismatch in {}", path.display())));
    }
    Ok(TapeRecord {
        seq: value["seq"].as_u64().ok_or_else(invalid)?,
        stream: Cow::Owned(value["stream"].as_str().ok_or_else(invalid)?.to_owned()),
        tw: value["tw"].as_i64().ok_or_else(invalid)?,
        crc: crc.unwrap(),
        raw: Cow::Owned(raw.unwrap_or("").to_owned()),
        invalid_raw: raw.is_none(),
        meta: value["meta"]["ctl"].as_str().map(|ctl| Object(TapeMeta { ctl: Some(Cow::Owned(ctl.to_owned())) })),
    })
}

fn typed_frame<'a, S: Sink>(book: &mut Book, m: &'a WireMessage<'_>, tw: i64, events: &mut Vec<Event<'a>>, out: &mut S) -> io::Result<()> {
    if inert(Some(&m.event_type)) && matches!(&m.timestamp, WireNumber::Text(text) if !python_int_text(text)) {
        if S::DECISION {
            return reset(book, out, tw, "malformed_message");
        }
        book.levels.clear();
        events.push(Event::Reset((2, tw, "malformed_message")));
        return Ok(());
    }
    let ms = m.timestamp.timestamp();
    book.apply_frame(Some(&m.event_type), tw, events, |book, events| book.apply_typed(m, ms, tw, events));
    if S::DECISION {
        let kind = m.event_type.as_ref();
        let mut small = [""; 4];
        let many;
        let assets: &[&str] = match kind {
            "book" => {
                small[0] = &m.asset_id;
                &small[..1]
            }
            "price_change" if out.wants_depth_events() => {
                let changes = m.price_changes.as_deref().unwrap_or_default();
                if changes.len() <= small.len() {
                    for (slot, ch) in small.iter_mut().zip(changes) {
                        *slot = &ch.0.asset_id;
                    }
                    &small[..changes.len()]
                } else {
                    many = changes.iter().map(|ch| ch.0.asset_id.as_ref()).collect::<Vec<_>>();
                    &many
                }
            }
            _ => &[],
        };
        observe_frame(book, Frame { kind, tw, assets }, ms.is_some(), events, out)?;
    }
    Ok(())
}

fn observe_frame<S: Sink>(book: &mut Book, frame: Frame<'_>, clock: bool, events: &mut Vec<Event<'_>>, out: &mut S) -> io::Result<()> {
    if !clock && matches!(frame.kind, "book" | "price_change") {
        reset(book, out, frame.tw, "invalid_depth_timestamp")?;
    } else {
        out.message(book, frame, events)?;
    }
    events.clear();
    Ok(())
}

fn apply_raw<S: Sink>(book: &mut Book, raw: &str, tw: i64, out: &mut S) -> io::Result<()> {
    if matches!(raw, "" | "PING" | "PONG") {
        return Ok(());
    }
    let mut events = Vec::new();
    if raw.trim_start().starts_with('[') {
        if let Ok(messages) = serde_json::from_str::<Vec<Object<WireMessage<'_>>>>(raw) {
            for Object(m) in &messages {
                typed_frame(book, m, tw, &mut events, out)?;
            }
            return out.batch(&events);
        }
    } else if let Ok(Object(m)) = serde_json::from_str::<Object<WireMessage<'_>>>(raw) {
        typed_frame(book, &m, tw, &mut events, out)?;
        return out.batch(&events);
    }
    // Shapes the typed adapter cannot express keep the existing strict Value semantics.
    let Ok(decoded) = serde_json::from_str::<Value>(raw) else {
        return reset(book, out, tw, "malformed_message");
    };
    for m in decoded.as_array().map(Vec::as_slice).unwrap_or(std::slice::from_ref(&decoded)) {
        let kind = m["event_type"].as_str();
        if inert(kind)
            && match &m["timestamp"] {
                Value::Null | Value::Number(_) | Value::Bool(_) => false,
                Value::String(text) => !python_int_text(text),
                _ => true,
            }
        {
            if S::DECISION {
                reset(book, out, tw, "malformed_message")?;
            } else {
                book.levels.clear();
                events.push(Event::Reset((2, tw, "malformed_message")));
            }
            continue;
        }
        book.apply_frame(kind, tw, &mut events, |book, events| book.apply(m, tw, kind.unwrap(), events));
        if S::DECISION {
            let assets: Vec<&str> = match kind {
                Some("book") => m["asset_id"].as_str().into_iter().collect(),
                Some("price_change") => {
                    m["price_changes"].as_array().into_iter().flatten().filter_map(|ch| ch["asset_id"].as_str()).collect()
                }
                _ => Vec::new(),
            };
            observe_frame(
                book,
                Frame { kind: kind.unwrap_or(""), tw, assets: &assets },
                timestamp(&m["timestamp"]).is_some(),
                &mut events,
                out,
            )?;
        }
    }
    out.batch(&events)
}

fn read_record<'a>(
    reader: &mut impl BufRead,
    line: &'a mut Vec<u8>,
    path: &Path,
    stream: &str,
    hour: i64,
) -> io::Result<Option<TapeRecord<'a>>> {
    line.clear();
    if reader.read_until(b'\n', line)? == 0 {
        return Ok(None);
    }
    if !line.ends_with(b"\n") {
        return Err(io::Error::new(io::ErrorKind::UnexpectedEof, format!("unterminated record in {}", path.display())));
    }
    let rec = match serde_json::from_slice::<Object<TapeRecord<'_>>>(line) {
        Ok(Object(rec)) => rec,
        Err(_) => read_unusual_record(line, path)?,
    };
    if u64::from(crc32fast::hash(rec.raw.as_bytes())) != rec.crc {
        return Err(io::Error::new(io::ErrorKind::InvalidData, format!("CRC mismatch in {}", path.display())));
    }
    if !(hour..hour + HOUR).contains(&rec.tw) || rec.seq == 0 || rec.stream != stream {
        return Err(io::Error::new(io::ErrorKind::InvalidData, format!("invalid record scope in {}", path.display())));
    }
    Ok(Some(rec))
}

#[derive(Default)]
struct Sequence {
    seq: Option<u64>,
    tw: Option<i64>,
}

impl Sequence {
    fn apply<S: Sink>(
        &mut self,
        book: &mut Book,
        out: &mut S,
        rec: TapeRecord<'_>,
        range: &std::ops::Range<i64>,
        path: &Path,
    ) -> io::Result<()> {
        let (tw, seq) = (rec.tw, rec.seq);
        let within = range.contains(&tw);
        if self.seq.is_some_and(|s| s.checked_add(1) != Some(seq)) {
            control(book, out, tw, within, "sequence_discontinuity")?;
        }
        if self.tw.is_some_and(|t| t > tw) {
            control(book, out, tw, within, "receive_time_reversal")?;
        }
        (self.seq, self.tw) = (Some(seq), Some(tw));
        if !within {
            return Ok(());
        }
        let ctl = rec.meta.and_then(|Object(meta)| meta.ctl);
        if S::DECISION {
            out.before_record(book, tw, seq, ctl.as_deref())?;
        }
        if let Some(ctl) = ctl {
            if ctl != "subscribe_add" {
                reset(book, out, tw, &ctl)?;
            }
            return Ok(());
        }
        if rec.invalid_raw {
            return Err(io::Error::new(io::ErrorKind::InvalidData, format!("invalid record scope in {}", path.display())));
        }
        apply_raw(book, &rec.raw, tw, out)
    }
}

fn decision_segment(
    file: File,
    path: &Path,
    stream: &str,
    hour: i64,
    mut apply: impl FnMut(TapeRecord<'static>) -> io::Result<()>,
) -> io::Result<()> {
    const BATCH: usize = 512;
    // Bound in-flight raw bytes even if a batch contains unusually large snapshots.
    const BYTES: usize = 2 * 1024 * 1024;
    std::thread::scope(|scope| {
        let (send, recv) = std::sync::mpsc::sync_channel(2);
        let worker = scope.spawn(move || -> io::Result<()> {
            let mut reader = BufReader::with_capacity(1 << 16, zstd::stream::read::Decoder::new(file)?);
            let mut line = Vec::new();
            let (mut batch, mut bytes) = (Vec::with_capacity(BATCH), 0);
            while let Some(rec) = read_record(&mut reader, &mut line, path, stream, hour)? {
                bytes += rec.raw.len();
                batch.push(TapeRecord {
                    stream: Cow::Borrowed(""),
                    seq: rec.seq,
                    tw: rec.tw,
                    crc: rec.crc,
                    raw: Cow::Owned(rec.raw.into_owned()),
                    invalid_raw: rec.invalid_raw,
                    meta: rec.meta.map(|Object(meta)| Object(TapeMeta { ctl: meta.ctl.map(|s| Cow::Owned(s.into_owned())) })),
                });
                if (batch.len() == BATCH || bytes >= BYTES) && send.send(std::mem::replace(&mut batch, Vec::with_capacity(BATCH))).is_err()
                {
                    return Ok(());
                }
                if batch.is_empty() {
                    bytes = 0;
                }
            }
            if !batch.is_empty() {
                let _ = send.send(batch);
            }
            Ok(())
        });
        let result = (|| {
            for batch in &recv {
                for record in batch {
                    apply(record)?;
                }
            }
            Ok(())
        })();
        drop(recv);
        let read = worker.join().map_err(|_| io::Error::other("decision tape reader panicked"))?;
        result.and(read)
    })
}

fn run<S: Sink>(root: &Path, stream: &str, lo: i64, hi: i64, out: &mut S) -> io::Result<()> {
    let mut book = Book { skip_depth_events: !out.wants_depth_events(), ..Book::default() };
    let mut hour = lo.div_euclid(HOUR) * HOUR;
    let mut sequence = Sequence::default();
    let range = lo..hi;
    while hour < hi {
        let path = segment_path(root, stream, hour);
        let file = match File::open(&path) {
            Ok(file) => file,
            Err(err) if err.kind() == io::ErrorKind::NotFound => {
                sequence = Sequence::default();
                control(&mut book, out, hour.max(lo), true, "missing_segment")?;
                hour += HOUR;
                continue;
            }
            Err(err) => return Err(err),
        };
        if S::DECISION {
            decision_segment(file, &path, stream, hour, |rec| sequence.apply(&mut book, out, rec, &range, &path))?;
        } else {
            let mut reader = BufReader::with_capacity(1 << 16, zstd::stream::read::Decoder::new(file)?);
            let mut line = Vec::new();
            while let Some(rec) = read_record(&mut reader, &mut line, &path, stream, hour)? {
                sequence.apply(&mut book, out, rec, &range, &path)?;
            }
        }
        hour += HOUR;
    }
    out.finish(book)
}

impl<W: Write> Sink for intlbook_packed::Packed<W> {
    fn batch(&mut self, events: &[Event<'_>]) -> io::Result<()> {
        self.batch(events)
    }
    fn finish(&mut self, book: Book) -> io::Result<()> {
        self.finish(book)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn apply_value(book: &mut Book, raw: &str, tw: i64, out: &mut JsonSink<Vec<u8>>) {
        let value: Value = serde_json::from_str(raw).unwrap();
        let mut events = Vec::new();
        for msg in value.as_array().map(Vec::as_slice).unwrap_or(std::slice::from_ref(&value)) {
            let kind = msg["event_type"].as_str();
            book.apply_frame(kind, tw, &mut events, |book, events| book.apply(msg, tw, kind.unwrap(), events));
        }
        out.batch(&events).unwrap();
    }

    #[test]
    fn typed_and_value_book_apply_match() {
        let mut typed = Book::default();
        let mut reference = Book::default();
        let mut typed_rows = JsonSink(Vec::new());
        let mut reference_rows = JsonSink(Vec::new());
        let frames = [
            r#"{"event_type":"book","timestamp":"100","asset_id":"up","market":"m","bids":[{"price":"0.5","size":"12"}],"asks":[{"price":"0.6","size":"4"}]}"#,
            r#"[{"event_type":"price_change","timestamp":110,"market":"m","price_changes":[{"asset_id":"up","price":0.5,"size":"18","side":"BUY"},{"asset_id":"down","price":"0.4","size":"1","side":"SELL"}]},{"event_type":"last_trade_price","timestamp":"112","asset_id":"up","market":"m","price":"0.5","size":2.125,"side":"SELL","transaction_hash":"receipt"}]"#,
            r#"{"event_type":"book","timestamp":120,"asset_id":"up","market":"m","bids":[{"price":"0.49","size":"9"},{"price":"0.5","size":"18"}],"asks":[{"price":"0.7","size":"4"}]}"#,
            r#"{"event_type":"last_trade_price","timestamp":"121","asset_id":"up","market":"m","price":"0.5","size":0,"side":"BUY"}"#,
            r#"[{"event_type":"price_change","timestamp":"119","market":"m","price_changes":[{"asset_id":"up","price":"0.5","size":"20","side":"BUY"}]},["book","not an object"]]"#,
            r#"{"event_type":"book","timestamp":130,"asset_id":"up","market":null,"bids":[{"price":"0.5","size":"21"}],"asks":[]}"#,
        ];
        for (i, frame) in frames.iter().enumerate() {
            let tw = i as i64 * 10;
            apply_raw(&mut typed, frame, tw, &mut typed_rows).unwrap();
            apply_value(&mut reference, frame, tw, &mut reference_rows);
        }
        assert_eq!(typed_rows.0, reference_rows.0);
        assert_eq!(typed.dropped, reference.dropped);
        assert_eq!(typed.counts, reference.counts);
        assert_eq!(typed.levels, reference.levels);
        assert_eq!(typed.spans, reference.spans);
        assert_eq!(typed.market_of, reference.market_of);
    }

    #[test]
    fn fast_path_borrows_unescaped_fields() {
        let raw = r#"{"event_type":"price_change","timestamp":"2","market":"m","price_changes":[{"asset_id":"a","price":"0.5","size":"3","side":"BUY"}]}"#;
        let Object(frame) = serde_json::from_str::<Object<WireMessage<'_>>>(raw).unwrap();
        assert!(matches!(frame.market, Cow::Borrowed("m")));
        let changes = frame.price_changes.unwrap();
        assert!(matches!(changes[0].0.asset_id, Cow::Borrowed("a")));
        assert!(matches!(changes[0].0.price, WireNumber::Text(Cow::Borrowed("0.5"))));
    }
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let [root, stream, from, to, options @ ..] = args.as_slice() else {
        return Err("usage: intlbook_native TAPE STREAM FROM_S TO_S [--packed|--decision]".into());
    };
    let from = from.parse::<i64>()?.checked_mul(NS).ok_or("from outside timestamp range")?;
    let to = to.parse::<i64>()?.checked_mul(NS).ok_or("to outside timestamp range")?;
    let writer = BufWriter::with_capacity(1 << 20, io::stdout().lock());
    match options {
        [] => {
            let mut out = JsonSink(writer);
            run(Path::new(root), stream, from, to, &mut out)?;
            out.0.flush()?;
        }
        [mode] if mode == "--packed" => {
            let filter = serde_json::from_reader(io::stdin().lock())?;
            let mut out = intlbook_packed::Packed::new(writer, filter)?;
            run(Path::new(root), stream, from, to, &mut out)?;
        }
        [mode] if mode == "--decision" => {
            let config = serde_json::from_reader(io::stdin().lock())?;
            let mut out = intlbook_decision::Decision::new(writer, config, from, to, stream);
            run(Path::new(root), stream, from, to, &mut out)?;
        }
        _ => return Err("unknown intlbook_native option".into()),
    }
    Ok(())
}
