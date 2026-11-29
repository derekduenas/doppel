//! Streaming adapter for strict, record-grouped International CLOB replay.
use doppel_tape::segment::{sealed_segment_records, segment_path};
use serde::Serialize;
use serde_json::{Map, Value};
use std::collections::{BTreeMap, HashMap};
use std::fs::File;
use std::io::{self, BufWriter, Write};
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
    spans: HashMap<String, Vec<[i64; 2]>>,
    market_of: Map<String, Value>,
    counts: Map<String, Value>,
    dropped: u64,
}

fn number(value: &Value) -> Result<f64, Invalid> {
    value.as_f64().or_else(|| value.as_str()?.trim().parse().ok()).ok_or(())
}

fn level(row: &Value, side: &str) -> Result<(Level, f64), Invalid> {
    let price = number(&row["price"])?;
    let size = number(&row["size"])?;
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
        if self.levels.contains_key(asset) && ms < self.spans[asset].last().unwrap()[1] {
            self.levels.remove(asset);
            self.count("reset:asset_venue_time_reversal");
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
                if a.is_empty() {
                    return Err(());
                }
                let mut next = Levels::new();
                for (side, key) in [("BUY", "bids"), ("SELL", "asks")] {
                    for row in m[key].as_array().ok_or(())? {
                        let (key, size) = level(row, side)?;
                        if next.insert(key, size).is_some() {
                            return Err(());
                        }
                    }
                }
                next.retain(|_, size| *size > 0.0);
                if let Some(old) = self.levels.get(a) {
                    let mut keys: Vec<_> = old.keys().chain(next.keys()).copied().collect();
                    keys.sort_unstable();
                    keys.dedup();
                    for k in keys {
                        let o = old.get(&k).copied().unwrap_or(0.0);
                        let n = next.get(&k).copied().unwrap_or(0.0);
                        if o != n {
                            out.push(depth(ms, tw, a, k, o, n, "book", market));
                        }
                    }
                } else {
                    self.spans.entry(a.to_owned()).or_default().push([ms, ms]);
                }
                self.levels.insert(a.to_owned(), next);
                self.market_of.insert(a.to_owned(), market.into());
                self.spans.get_mut(a).unwrap().last_mut().unwrap()[1] = ms;
            }
            "price_change" => {
                for change in m["price_changes"].as_array().ok_or(())? {
                    let a = change["asset_id"].as_str().filter(|s| !s.is_empty()).ok_or(())?;
                    self.check_time(a, ms);
                    let Some(levels) = self.levels.get_mut(a) else {
                        self.dropped += 1;
                        continue;
                    };
                    let (k, n) = level(change, change["side"].as_str().ok_or(())?)?;
                    let o = if n == 0.0 { levels.remove(&k) } else { levels.insert(k, n) }.unwrap_or(0.0);
                    self.spans.get_mut(a).unwrap().last_mut().unwrap()[1] = ms;
                    if o != n {
                        out.push(depth(ms, tw, a, k, o, n, "price_change", market));
                    }
                }
            }
            "last_trade_price" => {
                let a = optional_str(&m["asset_id"])?;
                if a.is_empty() {
                    return Ok(());
                }
                let side = m["side"].as_str().ok_or(())?;
                let (k, size) = level(m, side)?;
                if size == 0.0 {
                    return Err(());
                }
                let tx = optional_str(&m["transaction_hash"])?;
                if !market.is_empty() {
                    self.market_of.entry(a.to_owned()).or_insert_with(|| market.into());
                }
                out.push(Event::Trade((1, ms, tw, a, f64::from(k.0) / 10_000.0, size, side, tx, market)));
            }
            _ => unreachable!(),
        }
        Ok(())
    }

    fn frame<'a>(&mut self, m: &'a Value, tw: i64, events: &mut Vec<Event<'a>>) {
        match m["event_type"].as_str() {
            Some(kind @ ("book" | "price_change" | "last_trade_price")) => {
                let before = events.len();
                if self.apply(m, tw, kind, events).is_err() {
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

fn reset(book: &mut Book, out: &mut impl Write, tw: i64, why: &str) -> io::Result<()> {
    book.levels.clear();
    emit(out, &[Event::Reset((2, tw, why))])
}

fn run(root: &Path, stream: &str, lo: i64, hi: i64, out: &mut impl Write) -> io::Result<()> {
    let mut book = Book::default();
    let mut hour = lo.div_euclid(HOUR) * HOUR;
    let (mut prev_seq, mut prev_tw) = (None, None);
    while hour < hi {
        let path = segment_path(root, stream, hour);
        let file = match File::open(&path) {
            Ok(file) => file,
            Err(err) if err.kind() == io::ErrorKind::NotFound => {
                prev_seq = None;
                prev_tw = None;
                reset(&mut book, out, hour.max(lo), "missing_segment")?;
                hour += HOUR;
                continue;
            }
            Err(err) => return Err(err),
        };
        for rec in sealed_segment_records(file, &path)? {
            let rec = rec?;
            let invalid = || io::Error::new(io::ErrorKind::InvalidData, format!("invalid record scope in {}", path.display()));
            let tw = rec["tw"].as_i64().filter(|t| (hour..hour + HOUR).contains(t)).ok_or_else(invalid)?;
            let seq = rec["seq"].as_u64().filter(|s| *s > 0).ok_or_else(invalid)?;
            if rec["stream"].as_str() != Some(stream) {
                return Err(invalid());
            }
            if prev_seq.is_some_and(|s: u64| s.checked_add(1) != Some(seq)) {
                reset(&mut book, out, tw, "sequence_discontinuity")?;
            }
            if prev_tw.is_some_and(|t| t > tw) {
                reset(&mut book, out, tw, "receive_time_reversal")?;
            }
            (prev_seq, prev_tw) = (Some(seq), Some(tw));
            if !(lo..hi).contains(&tw) {
                continue;
            }
            if let Some(ctl) = rec["meta"]["ctl"].as_str() {
                if ctl != "subscribe_add" {
                    reset(&mut book, out, tw, ctl)?;
                }
                continue;
            }
            let raw = rec["raw"].as_str().ok_or_else(invalid)?;
            if matches!(raw, "" | "PING" | "PONG") {
                continue;
            }
            let Ok(decoded) = serde_json::from_str::<Value>(raw) else {
                reset(&mut book, out, tw, "malformed_message")?;
                continue;
            };
            let mut events = Vec::new();
            if let Some(messages) = decoded.as_array() {
                for m in messages {
                    book.frame(m, tw, &mut events);
                }
            } else {
                book.frame(&decoded, tw, &mut events);
            }
            if !events.is_empty() {
                emit(out, &events)?;
            }
        }
        hour += HOUR;
    }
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
    emit(out, &(book.dropped, book.counts, book.spans, book.market_of, levels))
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let [root, stream, from, to] = args.as_slice() else {
        return Err("usage: intlbook_native TAPE STREAM FROM_S TO_S".into());
    };
    let from = from.parse::<i64>()?.checked_mul(NS).ok_or("from outside timestamp range")?;
    let to = to.parse::<i64>()?.checked_mul(NS).ok_or("to outside timestamp range")?;
    let mut out = BufWriter::with_capacity(1 << 20, io::stdout().lock());
    run(Path::new(root), stream, from, to, &mut out)?;
    out.flush()?;
    Ok(())
}
