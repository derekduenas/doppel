use aes_gcm::{aead::{AeadInPlace, KeyInit}, Aes128Gcm, Nonce};
use std::collections::VecDeque;
use std::hint::black_box;
use std::time::Instant;

fn find_subslice(h: &[u8], n: &[u8]) -> Option<usize> { h.windows(n.len()).position(|w| w == n) }
fn extract_u64_field(raw: &[u8], key: &[u8]) -> Option<u64> {
    let pos = find_subslice(raw, key)? + key.len(); let mut v = 0u64; let mut any = false;
    for &b in &raw[pos..] { if b.is_ascii_digit() { v = v.wrapping_mul(10).wrapping_add((b - b'0') as u64); any = true } else { break } }
    any.then_some(v)
}
fn extract_quoted_f64_field(raw: &[u8], key: &[u8]) -> Option<f64> {
    let pos = find_subslice(raw, key)? + key.len(); let end = raw[pos..].iter().position(|&b| b == b'"')?;
    std::str::from_utf8(&raw[pos..pos + end]).ok()?.parse::<f64>().ok()
}
fn parse_bookticker_fast(raw: &[u8]) -> Option<(u8, u64, u64, f64)> {
    let sym = if find_subslice(raw, b"\"BTCUSDT\"").is_some() { 0u8 } else if find_subslice(raw, b"\"ETHUSDT\"").is_some() { 1u8 } else { return None };
    let u = extract_u64_field(raw, b"\"u\":")?; let e = extract_u64_field(raw, b"\"E\":")?;
    let b = extract_quoted_f64_field(raw, b"\"b\":\"")?; let a = extract_quoted_f64_field(raw, b"\"a\":\"")?;
    Some((sym, u, e, 0.5 * (b + a)))
}
fn per<F: FnMut()>(name: &str, n: u64, mut f: F) { let t = Instant::now(); for _ in 0..n { f() } println!("{name:<58}{:>9.1} ns", t.elapsed().as_nanos() as f64 / n as f64); }

fn main() {
    let msg = br#"{"stream":"ethusdt@bookTicker","data":{"e":"bookTicker","u":9876543210123,"s":"ETHUSDT","b":"1339.59","B":"12.345","a":"1339.60","A":"8.221","T":1797431182985,"E":1797431182987}}"#;
    println!("message bytes: {}", msg.len());
    per("byte parser as written (ETH: scans for BTCUSDT first)", 2_000_000, || { black_box(parse_bookticker_fast(black_box(msg))); });
    per("serde_json::Value parse (what S1 does per message)", 500_000, || { black_box(serde_json::from_slice::<serde_json::Value>(black_box(msg)).unwrap()); });
    per("String alloc + UTF-8 check (tungstenite Text)", 2_000_000, || { black_box(String::from_utf8(black_box(msg).to_vec()).unwrap()); });
    // AES-128-GCM open of one TLS record this size
    let key = [7u8; 16]; let c = Aes128Gcm::new_from_slice(&key).unwrap(); let nonce = Nonce::from_slice(&[1u8; 12]);
    let mut ct = msg.to_vec(); let tag = c.encrypt_in_place_detached(nonce, b"hdr5b", &mut ct).unwrap();
    let mut buf = ct.clone();
    per("RustCrypto AES-128-GCM open, one record", 300_000, || { buf.copy_from_slice(&ct); c.decrypt_in_place_detached(nonce, b"hdr5b", &mut buf, &tag).unwrap(); black_box(&buf); });
    let rk = ring::aead::LessSafeKey::new(ring::aead::UnboundKey::new(&ring::aead::AES_128_GCM, &key).unwrap());
    let mut rb = Vec::with_capacity(512);
    per("ring AES-128-GCM open, one record", 300_000, || { rb.clear(); rb.extend_from_slice(&ct); rb.extend_from_slice(&tag);
        let n = ring::aead::Nonce::assume_unique_for_key([1u8; 12]); black_box(rk.open_in_place(n, ring::aead::Aad::from(b"hdr5b"), &mut rb).unwrap().len()); });
    // sliding 500 ms window: full scan per tick (as written) vs monotonic deques
    for n in [600usize, 5000] {
        let mut w: VecDeque<(u64, f64)> = (0..n).map(|i| (i as u64, 1339.0 + ((i * 7919) % 100) as f64 * 0.01)).collect();
        per(&format!("window min/max full scan, {n} ticks in window"), 200_000, || {
            let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
            for &(_, m) in w.iter() { if m < lo { lo = m } if m > hi { hi = m } } black_box((lo, hi)); w.rotate_left(1); });
        let (mut mn, mut mx): (VecDeque<(u64, f64)>, VecDeque<(u64, f64)>) = (VecDeque::new(), VecDeque::new()); let mut t = 0u64;
        per(&format!("window min/max monotonic deques, {n} ticks in window"), 2_000_000, || {
            t += 1; let m = 1339.0 + ((t * 7919) % 100) as f64 * 0.01;
            while mn.back().map_or(false, |b| b.1 >= m) { mn.pop_back(); } mn.push_back((t, m));
            while mx.back().map_or(false, |b| b.1 <= m) { mx.pop_back(); } mx.push_back((t, m));
            let cut = t.saturating_sub(n as u64);
            while mn.front().map_or(false, |f| f.0 < cut) { mn.pop_front(); } while mx.front().map_or(false, |f| f.0 < cut) { mx.pop_front(); }
            black_box((mn.front().unwrap().1, mx.front().unwrap().1)); });
    }
}
