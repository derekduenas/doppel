use super::{Book, Event};
use serde::Deserialize;
use std::collections::{HashMap, HashSet};
use std::io::{self, Write};

const RECORD_BYTES: usize = 56;
const BLOCK_BYTES: usize = 65_536 * RECORD_BYTES;

#[derive(Deserialize)]
pub(super) struct Filter {
    tokens: HashSet<String>,
    sizes: Vec<f64>,
    abs_tol: f64,
    rel_tol: f64,
}

pub(super) struct Packed<W> {
    writer: W,
    filter: Filter,
    markets: HashSet<String>,
    labels: HashMap<String, u32>,
    names: Vec<String>,
    block: Vec<u8>,
    compressor: zstd::bulk::Compressor<'static>,
    records: u64,
}

impl<W: Write> Packed<W> {
    pub(super) fn new(writer: W, filter: Filter) -> io::Result<Self> {
        Ok(Self {
            writer,
            filter,
            markets: HashSet::new(),
            labels: HashMap::new(),
            names: Vec::new(),
            block: Vec::with_capacity(BLOCK_BYTES),
            compressor: zstd::bulk::Compressor::new(1)?,
            records: 0,
        })
    }

    fn flush_block(&mut self) -> io::Result<()> {
        if !self.block.is_empty() {
            let compressed = self.compressor.compress(&self.block)?;
            let length = u32::try_from(compressed.len()).expect("compressed block fits u32");
            self.writer.write_all(&length.to_le_bytes())?;
            self.writer.write_all(&compressed)?;
            self.block.clear();
        }
        Ok(())
    }

    fn label(&mut self, name: &str) -> u32 {
        if let Some(&id) = self.labels.get(name) {
            return id;
        }
        let id = self.names.len().try_into().expect("book label count fits u32");
        self.names.push(name.to_owned());
        self.labels.insert(name.to_owned(), id);
        id
    }

    pub(super) fn batch(&mut self, events: &[Event<'_>]) -> io::Result<()> {
        for event in events {
            let (asset, market) = match event {
                Event::Depth((_, _, _, asset, _, _, _, _, _, market)) | Event::Trade((_, _, _, asset, _, _, _, _, market)) => {
                    (asset, market)
                }
                Event::Reset(_) => continue,
            };
            if self.filter.tokens.contains(*asset) && !self.markets.contains(*market) {
                self.markets.insert((*market).to_owned());
            }
        }
        for event in events {
            let (flags, asset, market, aux, venue, receipt, price, old, new) = match *event {
                Event::Depth((_, venue, receipt, asset, price, side, old, new, src, market)) => {
                    if !(self.markets.contains(market)
                        || self.filter.tokens.contains(asset)
                        || (side == "BUY"
                            && self
                                .filter
                                .sizes
                                .iter()
                                .any(|&size| ((new - old) - size).abs() <= self.filter.abs_tol.max(self.filter.rel_tol * size))))
                    {
                        continue;
                    }
                    (
                        [0, u8::from(side == "SELL"), u8::from(src == "book"), 0],
                        self.label(asset),
                        self.label(market),
                        0,
                        venue,
                        receipt,
                        price,
                        old,
                        new,
                    )
                }
                Event::Trade((_, venue, receipt, asset, price, size, side, tx, market)) => (
                    [1, u8::from(side == "SELL"), 0, 0],
                    self.label(asset),
                    self.label(market),
                    self.label(tx),
                    venue,
                    receipt,
                    price,
                    0.0,
                    size,
                ),
                Event::Reset((_, receipt, reason)) => ([2, 0, 0, 0], 0, 0, self.label(reason), 0, receipt, 0.0, 0.0, 0.0),
            };
            let mut row = [0_u8; RECORD_BYTES];
            row[..4].copy_from_slice(&flags);
            row[4..8].copy_from_slice(&asset.to_le_bytes());
            row[8..12].copy_from_slice(&market.to_le_bytes());
            row[12..16].copy_from_slice(&aux.to_le_bytes());
            row[16..24].copy_from_slice(&venue.to_le_bytes());
            row[24..32].copy_from_slice(&receipt.to_le_bytes());
            row[32..40].copy_from_slice(&price.to_le_bytes());
            row[40..48].copy_from_slice(&old.to_le_bytes());
            row[48..56].copy_from_slice(&new.to_le_bytes());
            self.block.extend_from_slice(&row);
            self.records += 1;
            if self.block.len() == BLOCK_BYTES {
                self.flush_block()?;
            }
        }
        Ok(())
    }

    pub(super) fn finish(&mut self, book: Book) -> io::Result<()> {
        self.flush_block()?;
        let metadata = serde_json::to_vec(&(book.dropped, book.counts, book.spans, book.market_of, &self.names, self.records))?;
        self.writer.write_all(&metadata)?;
        self.writer.write_all(&(metadata.len() as u64).to_le_bytes())?;
        self.writer.write_all(b"DPL3BOOK")?;
        self.writer.flush()
    }
}
