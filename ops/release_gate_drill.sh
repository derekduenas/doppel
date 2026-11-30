#!/usr/bin/env bash
set -euo pipefail

# Automated Release-Gate Drill for doppel-core-exec.
# Verifies:
#   1. --self-test passes (engines off by default, post-only quote, kill cancels)
#   2. --mode live without --arming is refused (exit 2)
#   3. --mode shadow with --feed-jsonl + --enable-maker + --replay-once journals post-only quotes
#      and halts cleanly with confirmed cancel-all when resting orders exist (exit 10)
#   4. --mode shadow with pre-existing KILL file halts immediately without placing any order (exit 10)

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN="${1:-$REPO_ROOT/target/debug/doppel-core-exec}"
if [[ ! -x "$BIN" ]]; then
  echo "error: binary not found or not executable at $BIN" >&2
  exit 2
fi

TMP="$(mktemp -d "${TMPDIR:-/tmp}/doppel-drill.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

echo "[1/4] Binary checksum & --self-test"
shasum -a 256 "$BIN"
"$BIN" --self-test

echo "[2/4] Refuse --mode live without --arming (expect exit 2)"
set +e
"$BIN" --mode live --slug cpc-btc-updown-5m-drill >/dev/null 2>&1
rc=$?
set -e
if [[ "$rc" -ne 2 ]]; then
  echo "FAIL: expected exit 2 for un-armed live mode, got $rc" >&2
  exit 1
fi

echo "[3/4] Shadow feed replay with --enable-maker -> post-only quote + confirmed halt on EOF (expect exit 10)"
FEED="$TMP/feed.jsonl"
JOURNAL="$TMP/shadow.jsonl"
KILL_FILE="$TMP/KILL"
NOW_NS="$(python3 -c 'import time; print(time.time_ns())')"
cat >"$FEED" <<EOF
{"ts_ns":$((NOW_NS + 1000)),"marketSlug":"cpc-btc-updown-5m-drill","marketData":{"bids":[{"px":{"value":"0.48"},"qty":"100"}],"offers":[{"px":{"value":"0.52"},"qty":"100"}]}}
{"ts_ns":$((NOW_NS + 2000)),"kind":"fair_tick","brti_fair_up":0.50,"tte_s":150.0}
EOF

set +e
"$BIN" --mode shadow \
  --slug cpc-btc-updown-5m-drill \
  --feed-jsonl "$FEED" \
  --replay-once \
  --enable-maker \
  --maker-min-edge-c 3.0 \
  --maker-size 10 \
  --maker-skew-c 0.05 \
  --max-inventory 40 \
  --journal "$JOURNAL" \
  --kill-file "$KILL_FILE" >/dev/null 2>&1
rc=$?
set -e
if [[ "$rc" -ne 10 ]]; then
  echo "FAIL: expected exit 10 (confirmed cancel-all on EOF with resting maker quote), got $rc" >&2
  exit 1
fi
grep -q '"/v1/orders"' "$JOURNAL" || { echo "FAIL: no maker order recorded in shadow journal" >&2; exit 1; }
grep -q '"/v1/orders/open/cancel"' "$JOURNAL" || { echo "FAIL: no cancel-all recorded in shadow journal" >&2; exit 1; }
[[ -f "$KILL_FILE" ]] || { echo "FAIL: kill latch file was not written" >&2; exit 1; }

echo "[4/4] Shadow start with pre-existing KILL file -> zero orders placed, confirmed halt (expect exit 10)"
JOURNAL2="$TMP/shadow2.jsonl"
set +e
"$BIN" --mode shadow \
  --slug cpc-btc-updown-5m-drill \
  --feed-jsonl "$FEED" \
  --replay-once \
  --enable-maker \
  --journal "$JOURNAL2" \
  --kill-file "$KILL_FILE" >/dev/null 2>&1
rc=$?
set -e
if [[ "$rc" -ne 10 ]]; then
  echo "FAIL: expected exit 10 with existing KILL file, got $rc" >&2
  exit 1
fi
if grep -q '"/v1/orders"' "$JOURNAL2"; then
  echo "FAIL: order placed despite pre-existing KILL file!" >&2
  exit 1
fi

echo "RELEASE GATE DRILL PASS (4/4)"
