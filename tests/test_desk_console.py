"""Desk console: live feed parsing, paper journal reading, request guards, kill switch, page script."""

from __future__ import annotations

import http.client
import json
import shutil
import subprocess
import threading
import time
from pathlib import Path

import orjson
import pytest

from doppel.desk.console import Desk, make_server
from doppel.desk.console_ui import page
from doppel.desk.live_feed import LiveFeed, kalshi_book, kalshi_close_s
from doppel.desk.paper_view import PaperDesk
from doppel.paper.journal import Journal
from doppel.tape.segment import SegmentWriter
from doppel.tape.universe import pmus_slug

NS = 1_000_000_000
REPO = Path(__file__).resolve().parents[1]
NOW = 1_796_000_520  # 2026-11-30 01:02:00 UTC: inside the 01:00-01:05 5m and 01:00-01:15 15m windows


def clock():
    return NOW * NS


# ------------------------------------------------------------------ live feed
def test_kalshi_ticker_close_time_is_parsed_from_eastern_time():
    assert kalshi_close_s("KXBTC15M-26NOV292015-15") == 1796000400 + 900  # 20:15 EST = 01:15 UTC
    assert kalshi_close_s("KXETH15M-26NOV292015-15") is None
    assert kalshi_close_s("garbage") is None


def test_kalshi_book_yes_ask_is_one_minus_best_no_bid():
    raw = json.dumps({"orderbook_fp": {"yes_dollars": [["0.3500", "10"], ["0.3600", "5"]], "no_dollars": [["0.6300", "7"]]}})
    b = kalshi_book(raw)
    assert b["best_bid"] == 0.36 and b["best_ask"] == 0.37 and b["asks"] == [[0.37, 7.0]]


def _ws_book(slug, bid, ask):
    return json.dumps({"marketData": {"marketSlug": slug, "state": "MARKET_STATE_OPEN",
                                      "bids": [{"px": {"value": str(bid)}, "qty": "100"}],
                                      "offers": [{"px": {"value": str(ask)}, "qty": "80"}]}})


def _tape(tmp_path: Path) -> Path:
    tape = tmp_path / "tape"
    s5, s15 = pmus_slug("btc", "5m", NOW // 300 * 300), pmus_slug("btc", "15m", NOW // 900 * 900)
    ws5, ws15 = SegmentWriter(tape, "pmus_ws_5m"), SegmentWriter(tape, "pmus_ws_15m")
    ws5.append(_ws_book(s5, "0.46", "0.47"), tw=(NOW - 5) * NS)
    ws5.append(_ws_book("cpcsol-sol-updown-5m-x", "0.10", "0.90"), tw=(NOW - 4) * NS)   # other assets are ignored
    ws15.append(_ws_book(s15, "0.35", "0.36"), tw=(NOW - 3) * NS)
    brti = SegmentWriter(tape, "ref_brti_live")
    start = NOW // 300 * 300
    for t in range(start - 60, NOW):
        brti.append("{}", tw=t * NS + NS // 2, meta={"status": 200, "new": [[t * 1000, "60000.00"]]})
    kal = SegmentWriter(tape, "kalshi_books")
    kal.append(json.dumps({"orderbook_fp": {"yes_dollars": [["0.3600", "9"]], "no_dollars": [["0.6300", "4"]]}}), tw=(NOW - 2) * NS,
               meta={"key": "KXBTC15M-26NOV292015-15", "status": 200})
    for w in (ws5, ws15, brti, kal):
        w.close()
    (tape / "status.json").write_text(json.dumps({"sources": {"pmus_ws_5m": {"connected": True, "msgs": 3},
                                                              "pmus_ws_15m": {"connected": False, "msgs": 0, "last_error": "SignerError"}}}))
    return tape


def test_live_feed_reads_books_strike_kalshi_and_status(tmp_path):
    feed = LiveFeed(_tape(tmp_path), clock=clock)
    for _ in range(3):
        feed.poll()
    s = feed.snapshot()
    w5, w15 = s["windows"]
    assert w5["book"]["best_bid"] == 0.46 and w5["book"]["best_ask"] == 0.47
    assert w5["strike_indicative"] == 60000.0 and w5["strike_seconds"] == 60
    assert w15["book"]["best_bid"] == 0.35
    assert w15["kalshi"]["ticker"] == "KXBTC15M-26NOV292015-15" and w15["kalshi"]["best_ask"] == 0.37
    assert s["recorder"]["sources"]["pmus_ws_15m"]["connected"] is False
    assert s["brti"]["last"] == 60000.0


def test_strike_is_withheld_until_all_sixty_seconds_are_received(tmp_path):
    feed = LiveFeed(_tape(tmp_path), clock=clock)
    feed.poll()
    feed.brti.pop(NOW // 300 * 300 - 30)
    assert feed.indicative_strike(NOW // 300 * 300) == (None, 59)


# ------------------------------------------------------------------ paper journals
def _journal(root: Path, name: str, genome: dict) -> Path:
    d = root / name
    j = Journal(d)
    j.open()
    t = NOW * NS
    j.append([{"k": "run", "t": t, "wall": t, "genome": genome, "cfg": {"opening": "received_raw", "latency_ms": 250.0},
               "code_sha256": "ab" * 32, "admission": {"state": "RESEARCH_OBSERVE"}}], t)
    slug = pmus_slug("btc", "5m", NOW // 300 * 300)
    j.append([{"k": "open", "t": t, "slug": slug, "start": NOW // 300 * 300, "end": NOW // 300 * 300 + 300, "horizon": "5m"},
              {"k": "intent", "t": t, "slug": slug, "kind": "post", "side": "bid", "ver": 1, "px": 0.45, "size": 10.0},
              {"k": "ack", "t": t + 1, "slug": slug, "side": "bid", "ver": 1, "status": "live"},
              {"k": "fill", "t": t + 2, "slug": slug, "role": "maker", "side": "buy", "px": 0.45, "qty": 4.0, "fee": 0.0, "inv": 4.0},
              {"k": "settle", "t": t + 3, "slug": slug, "end": NOW // 300 * 300 + 300, "net_usd": 2.2, "n_fills": 1, "outcome": 1},
              {"k": "cycle", "t": t + 3, "W": t + 3, "wall": t, "halted": None, "kill": False}], t)
    return d


def _registered_genome() -> dict:
    return orjson.loads((REPO / "genomes" / "h1" / "h1-maker-h1.json").read_bytes())


def test_paper_desk_reads_registered_runtime_and_sums_settles(tmp_path):
    _journal(tmp_path, "h1-maker-h1", _registered_genome())
    desk = PaperDesk(tmp_path, REPO, clock=clock)
    desk.poll()
    v = desk.snapshot()["runtimes"][0]
    assert v["registered"] and v["registry"]["family"] == "h1-maker-v1"
    assert v["state"] == "RUNNING" and v["chain_error"] is None
    assert v["n_fills"] == 1 and v["realized_usd"] == 2.2 and v["settled_windows"] == 1
    assert v["resting"] == []                      # the window settled, so its quote is gone


def test_unregistered_genome_is_flagged(tmp_path):
    g = _registered_genome()
    g["name"] = "hand-made"
    g["maker"]["size"] = 11.0                      # a different genome id
    _journal(tmp_path, "hand-made", g)
    desk = PaperDesk(tmp_path, REPO, clock=clock)
    desk.poll()
    snap = desk.snapshot()
    assert snap["runtimes"][0]["registered"] is False and snap["totals"]["unregistered"] == 1


def test_tampered_journal_line_stops_reading_and_is_shown(tmp_path):
    d = _journal(tmp_path, "h1-maker-h1", _registered_genome())
    f = next(d.glob("journal-*.jsonl"))
    lines = f.read_bytes().splitlines(keepends=True)
    lines[4] = lines[4].replace(b'"qty":4.0', b'"qty":40.0')
    f.write_bytes(b"".join(lines))
    desk = PaperDesk(tmp_path, REPO, clock=clock)
    desk.poll()
    v = desk.snapshot()["runtimes"][0]
    assert v["state"] == "JOURNAL_BROKEN" and "line 4" in v["chain_error"] and v["n_fills"] == 0


# ------------------------------------------------------------------ server guards and kill
@pytest.fixture
def served(tmp_path):
    _journal(tmp_path / "paper", "h1-maker-h1", _registered_genome())
    desk = Desk(_tape(tmp_path), tmp_path / "paper", tmp_path / "control", REPO, clock=clock)
    desk.tick()
    srv = make_server(desk, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield desk, srv.server_address[1], tmp_path
    srv.shutdown()
    srv.server_close()


def _req(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request(method, path, body=body, headers={"Host": f"127.0.0.1:{port}", **(headers or {})})
    r = c.getresponse()
    out = (r.status, dict(r.getheaders()), r.read())
    c.close()
    return out


def test_state_and_page_are_served_with_csp(served):
    _, port, _ = served
    st, hdr, body = _req(port, "GET", "/api/state")
    snap = orjson.loads(body)
    assert st == 200 and snap["mode"] == "PAPER" and snap["orders"] == "none"
    assert snap["freeze"]["ok"] is True                         # this checkout's evaluator hash equals the registry binding
    st, hdr, html = _req(port, "GET", "/")
    assert st == 200 and "script-src 'nonce-" in hdr["Content-Security-Policy"]
    assert b"http://" not in html and b"https://" not in html   # nothing external


def test_foreign_host_header_is_refused(served):
    _, port, _ = served
    assert _req(port, "GET", "/api/state", headers={"Host": "evil.example:80"})[0] == 421


@pytest.mark.parametrize("headers", [
    {"Content-Type": "text/plain", "X-Doppel-Desk": "kill"},             # form-style cross-site post
    {"Content-Type": "application/json"},                                 # no desk header
    {"Content-Type": "application/json", "X-Doppel-Desk": "kill", "Origin": "https://evil.example"},
    {"Content-Type": "application/json", "X-Doppel-Desk": "kill", "Origin": "null"},
])
def test_kill_refuses_cross_site_shapes(served, headers):
    _, port, tmp = served
    st, _, _ = _req(port, "POST", "/api/kill", b'{"scope":"all"}', headers)
    assert st == 403 and not (tmp / "control" / "ALL.KILL").exists()


def test_kalshi_close_s_handles_est_and_edt_dst():
    from doppel.desk.live_feed import kalshi_close_s

    # Winter (EST = UTC-5): 2026-11-30 12:00 EST == 2026-11-30 17:00 UTC
    assert kalshi_close_s("KXBTC15M-26NOV301200-00") == 1796058000
    # Summer (EDT = UTC-4): 2027-07-15 12:00 EDT == 2027-07-15 16:00 UTC
    assert kalshi_close_s("KXBTC15M-27JUL151200-00") == 1815667200


def test_kill_writes_the_file_the_paper_units_watch(served):
    desk, port, tmp = served
    hdr = {"Content-Type": "application/json", "X-Doppel-Desk": "kill", "Origin": f"http://127.0.0.1:{port}"}
    st, _, body = _req(port, "POST", "/api/kill", b'{"scope":"h1-maker-h1","reason":"drill"}', hdr)
    assert st == 200 and (tmp / "control" / "h1-maker-h1.KILL").exists()
    assert orjson.loads(body)["file"].endswith("h1-maker-h1.KILL")
    assert _req(port, "POST", "/api/kill", b'{"scope":"../etc/passwd"}', hdr)[0] == 400
    assert _req(port, "POST", "/api/kill", b'{"scope":"not-a-runtime"}', hdr)[0] == 400
    st, _, _ = _req(port, "POST", "/api/kill", b'{"scope":"all"}', hdr)
    desk.tick()
    assert st == 200 and orjson.loads(desk.state_bytes())["kill"]["all_active"] is True


def test_console_refuses_a_non_loopback_bind():
    from doppel.desk.console import main
    with pytest.raises(SystemExit):
        main(["--paper", "/x", "--control", "/y", "--host", "0.0.0.0"])


# ------------------------------------------------------------------ page script
def test_page_script_never_writes_html_from_data():
    js = page("n").decode()
    assert "innerHTML" not in js and "onclick=" not in js and "eval(" not in js


HARNESS = Path(__file__).with_name("desk_ui_harness.js")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_page_script_renders_a_real_snapshot_without_errors(served, tmp_path):
    desk, _, _ = served
    js = page("n").decode()
    script = js[js.index("<script nonce=\"n\">") + len("<script nonce=\"n\">"): js.rindex("</script>")]
    (tmp_path / "page.js").write_text(script)
    (tmp_path / "state.json").write_bytes(desk.state_bytes())
    r = subprocess.run(["node", str(HARNESS), str(tmp_path / "page.js"), str(tmp_path / "state.json")],
                       capture_output=True, text=True, timeout=30)
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["page_error"] == "" and out["thrown"] is None, out
    assert out["runtime_rows"] == 1 and out["feed_chip"] in ("LIVE DATA", "STALE")
