# Speed review of the Ohio Rust code (atlas-omega at 9d007a9)

Date: 2026-12-16. Read-only review; no change made to atlas-omega. Files read in full or on the
hot path: `src/bin/binance_trigger_engine.rs` (all), `src/bin/s1_shadow_engine.rs` (readers,
event loop, log writer), `src/kalshi_fix_demo.rs` (order rendering), `Cargo.toml`, `Makefile`.
Not reviewed: `omega_leadlag_recorder.rs` (a measurement tool, not on the order path).

Micro-benchmark: `bench_main.rs`, output in `bench-output.txt`. It ran on an x86 container, not on
the ARM box, so the figures show the order of size only.

## Where the time is

| Leg | Measured by Ohio | Left to gain |
|---|---|---|
| Binance to the box | 66.6 ms typical, 71 ms at p99 | 1 to 2 ms at most |
| Inside the box, new engine | 0.1 to 0.2 ms typical, 2 to 4 ms at p99 | nearly all of it |
| Inside the box, S1 | 0.13 ms typical, 4 ms at p90, 11 ms at p99 | nearly all of it (S1 is frozen) |
| Box to Kalshi | 0.5 to 1 ms connect | none |
| Kalshi handling an order | not measured; send path not built | unknown |

## Findings, new trigger engine

1. Two-thread hand-off. Readers pass every tick through a channel to a second thread that spins
   512 times and then calls `yield_now`. On a 2-processor box with eight other services the yield
   hands the processor away. Ohio's own figures show it: 56 us typical from user-space receipt to
   ready, where the work itself is about 1 us. Fix: decide in the reader thread that received the
   tick, with one shared atomic per symbol so only the first copy fires. No channel, no spinner.
2. Scheduling. Reader threads run at normal priority on processor 0 with everything else. Fix,
   free: real-time priority (SCHED_FIFO) for the reader threads, and blocking reads.
3. Trigger window. Every new tick rescans the whole 500 ms window for its low and high. Benchmark:
   0.9 us at 600 ticks, 9.8 us at 5,000 ticks, against 0.01 us with two monotonic queues. The scan
   is slowest in a burst, which is when a trigger fires.
4. Software encryption. The build passes no `aes_armv8` or `polyval_armv8` flag, so on ARM the
   RustCrypto provider decrypts in software. Benchmark: 3.3 us a record in software against 0.4 us
   with hardware AES (0.16 us with ring). About 3 us a message, and 5 to 10% of a processor at 6 to
   12 connections.
5. Two coins share each connection, so an ETH burst sits in front of a BTC tick in the same
   stream. One coin per connection for the coin being traded.
6. Parser: five separate scans a message, 0.7 us. A single pass would be under 0.1 us. Small.
7. Measurement: delay is taken against event time E, not transaction time T. "Kernel timestamps
   active" is set when the socket option is accepted, not when a kernel stamp is actually read; a
   missing stamp falls back to the user clock without a count. A full channel drops ticks without
   a count.
8. Build profile: no link-time optimisation, default code units, no target processor. Worth a
   few percent.
9. The order is rendered but there is no send path yet, so "ready to send" stops before the
   encryption and write of the order.

## Findings, S1 engine (frozen for its 14-day test; for the next engine only)

1. One queue for everything. Binance ticks, every PM US book message and every Kalshi ticker
   message (about 1,900 a second, used only for counting) go through one channel to one task. A
   Binance tick waits its turn behind them. This is the "receive to decision" tail.
2. File work on the event loop. Each finished trigger is serialised with seven seconds of PM US
   book messages, gzip-compressed and written with a fresh file open, on the same task that takes
   the next tick.
3. Every message is parsed into a full JSON tree: 1.8 us against 0.7 us for the byte parser.
4. The order signature is made on the hot path (37 us, twice when both windows fire). It covers
   the time stamp, method and path only, so it can be made ahead of time off the hot path.
5. Receive time is stamped in user space after decryption and decoding, not by the kernel.

## What this is worth

All the in-box fixes together are about 0.1 to 0.2 ms on a typical trigger and 2 to 10 ms on the
slowest one in ten to one in a hundred. The wire leg is at its limit. The unmeasured leg is
Kalshi's handling of an order.
