"""DOPPEL desk console: live market data and paper trading, read-only except for the paper kill switch.

    python -m doppel.desk.console --tape TAPE --paper PAPER_ROOT --control CONTROL_DIR --repo /opt/doppel

What it serves (127.0.0.1 only; reach it through an SSH tunnel):
- ``GET /``            the page (``console_ui.py``), no external resources, strict CSP.
- ``GET /api/state``   one JSON snapshot, rebuilt once a second by a background thread.
- ``GET /api/stream``  the same snapshot as Server-Sent Events, once a second.
- ``POST /api/kill``   halt paper runtimes: writes ``CONTROL_DIR/ALL.KILL`` or ``CONTROL_DIR/<name>.KILL``,
  which every ``doppel-paper@`` unit watches. Success means the file was written; the page then shows each
  runtime's own journal confirming the halt. A halt is permanent for that journal.

There is no order path, no arming, no credential and no simulated P&L here. Market data is what the
recorder received (``live_feed.py``). Paper numbers are what the paper journals say (``paper_view.py``).

Requests are accepted only with a ``Host`` of 127.0.0.1/localhost on the serving port (blocks DNS
rebinding). ``POST /api/kill`` also needs ``Content-Type: application/json`` and the header
``X-Doppel-Desk: kill``, which a cross-site page cannot send without a CORS preflight this server never
answers, and an ``Origin`` (when present) on the same host.
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import signal
import threading
import time
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import orjson

from .console_ui import page
from .live_feed import LiveFeed
from .paper_view import PaperDesk

SCHEMA = "doppel.desk-console/v2"
NS = 1_000_000_000
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,80}$")
MAX_STREAMS = 6
TICK_S = 1.0


def _freeze_check(repo: Path | None) -> dict:
    """Compute the evaluator hash of the code this process runs, and the hash the registry binds H1-H4 to."""
    try:
        from ..twin.cli import code_sha256
        actual = code_sha256()
    except Exception as exc:  # noqa: BLE001  (shown on the page, never fatal)
        return {"actual": None, "bound": None, "ok": False, "error": type(exc).__name__}
    bound = set()
    p = None if repo is None else Path(repo) / "registry" / "genomes.jsonl"
    if p is not None and p.is_file():
        for line in p.read_bytes().splitlines():
            try:
                r = orjson.loads(line)
            except orjson.JSONDecodeError:
                continue
            if r.get("kind") == "protocol" and isinstance(r.get("protocol"), dict):
                bound.add(r["protocol"].get("code_sha256"))
    bound.discard(None)
    return {"actual": actual, "bound": sorted(bound), "ok": bool(bound) and bound == {actual}}


class Desk:
    """Polls the feeds, keeps the latest snapshot as bytes, and owns the kill switch."""

    def __init__(self, tape: Path | None, paper_root: Path, control: Path, repo: Path | None, clock=time.time_ns):
        self.clock = clock
        self.feed = LiveFeed(tape, clock=clock) if tape is not None else None
        self.paper = PaperDesk(paper_root, repo, clock=clock)
        self.control = Path(control)
        deployed = None
        if repo is not None and (Path(repo) / "DEPLOYED_COMMIT").is_file():
            deployed = (Path(repo) / "DEPLOYED_COMMIT").read_text().strip()[:40]
        self.meta = {"schema": SCHEMA, "started_s": clock() // NS, "deployed_commit": deployed,
                     "freeze": _freeze_check(repo), "mode": "PAPER", "orders": "none",
                     "paper_root": str(paper_root), "control": str(self.control)}
        self.events: deque = deque(maxlen=200)
        self.kills: deque = deque(maxlen=20)
        self._prev: dict[str, Any] = {}
        self._lock = threading.Lock()
        self._bytes = b"{}"
        self._tick_cpu_s = 0.0

    # -------------------------------------------------------------- tick
    def tick(self) -> None:
        c0 = time.process_time()
        if self.feed is not None:
            self.feed.poll()
        self.paper.poll()
        market = self.feed.snapshot() if self.feed is not None else None
        paper = self.paper.snapshot()
        self._derive_events(market, paper)
        self._tick_cpu_s = time.process_time() - c0
        snap = {**self.meta, "now_s": self.clock() / NS, "market": market, "paper": paper,
                "kill": {"all_active": (self.control / "ALL.KILL").exists(), "recent": list(self.kills)},
                "events": list(self.events)[-80:][::-1], "tick_cpu_ms": round(self._tick_cpu_s * 1000, 1)}
        data = orjson.dumps(snap, option=orjson.OPT_NON_STR_KEYS | orjson.OPT_SERIALIZE_NUMPY)
        with self._lock:
            self._bytes = data

    def state_bytes(self) -> bytes:
        with self._lock:
            return self._bytes

    def _event(self, kind: str, msg: str, t: float | None = None) -> None:
        self.events.append({"t": round(t if t is not None else self.clock() / NS, 3), "kind": kind, "msg": msg})

    def _derive_events(self, market: dict | None, paper: dict) -> None:
        first = not self._prev
        if market is not None:
            src = market["recorder"]["sources"]
            prev_src = self._prev.get("sources", {})
            for name, v in src.items():
                was = prev_src.get(name)
                if not first and was is not None and was != v["connected"]:
                    self._event("RECORDER", f"{name} {'reconnected' if v['connected'] else 'DISCONNECTED'}")
            self._prev["sources"] = {k: v["connected"] for k, v in src.items()}
        prev_rt = self._prev.get("runtimes", {})
        now_rt = {}
        for v in paper["runtimes"]:
            now_rt[v["name"]] = (v["n_fills"], v["settled_windows"], v["state"])
            if first or v["name"] not in prev_rt:
                continue
            pf, ps, pstate = prev_rt[v["name"]]
            for f in v["fills"][: max(0, v["n_fills"] - pf)][::-1]:
                self._event("FILL", f"{v['name']}: {f.get('role')} {f.get('side')} {f.get('qty')} @ {f.get('px')} "
                                    f"({f.get('slug')})", (f.get("t") or 0) / NS or None)
            for s in v["recent_settles"][: max(0, v["settled_windows"] - ps)][::-1]:
                if (s.get("n_fills") or 0) > 0:
                    self._event("SETTLE", f"{v['name']}: {s.get('slug')} net ${s.get('net_usd')}", (s.get("t") or 0) / NS or None)
            if v["state"] != pstate:
                why = f" ({v['halted']})" if v["state"] == "HALTED" and v["halted"] else ""
                self._event("PAPER", f"{v['name']}: {pstate} -> {v['state']}{why}")
        self._prev["runtimes"] = now_rt

    # -------------------------------------------------------------- kill
    def kill(self, scope: str, reason: str) -> dict:
        if scope != "all" and (not NAME_RE.match(scope) or scope not in self.paper.runtimes):
            raise ValueError("unknown runtime")
        self.control.mkdir(parents=True, exist_ok=True)
        target = self.control / ("ALL.KILL" if scope == "all" else f"{scope}.KILL")
        body = orjson.dumps({"scope": scope, "reason": reason[:200], "ts_ns": self.clock()}) + b"\n"
        tmp = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
        with open(tmp, "wb") as fh:
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
        rec = {"t": round(self.clock() / NS, 3), "scope": scope, "file": str(target), "reason": reason[:200]}
        self.kills.append(rec)
        self._event("KILL", f"kill file written for {scope}: {target.name}; waiting for each journal to confirm")
        return rec


def make_server(desk: Desk, host: str = "127.0.0.1", port: int = 8787) -> ThreadingHTTPServer:
    nonce = secrets.token_urlsafe(16)
    html = page(nonce)
    csp = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; connect-src 'self'; "
           "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
    streams = threading.BoundedSemaphore(MAX_STREAMS)
    stop = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        server_version = "doppel-desk"
        sys_version = ""

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _host_ok(self) -> bool:
            port_now = int(getattr(self.server, "server_port", 0))
            return self.headers.get("Host", "") in (f"127.0.0.1:{port_now}", f"localhost:{port_now}")

        def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if ctype.startswith("text/html"):
                self.send_header("Content-Security-Policy", csp)
            self.end_headers()
            self.wfile.write(body)

        def _err(self, code: int, msg: str) -> None:
            self._send(code, orjson.dumps({"error": msg}))

        def do_GET(self) -> None:  # noqa: N802
            if not self._host_ok():
                return self._err(HTTPStatus.MISDIRECTED_REQUEST, "bad host")
            if self.path == "/":
                return self._send(HTTPStatus.OK, html, "text/html; charset=utf-8")
            if self.path == "/api/state":
                return self._send(HTTPStatus.OK, desk.state_bytes())
            if self.path == "/api/stream":
                if not streams.acquire(blocking=False):
                    return self._err(HTTPStatus.SERVICE_UNAVAILABLE, "too many streams")
                try:
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    while not stop.is_set():
                        self.wfile.write(b"data: " + desk.state_bytes() + b"\n\n")
                        self.wfile.flush()
                        if stop.wait(TICK_S):
                            break
                except OSError:
                    pass
                finally:
                    streams.release()
                return None
            return self._err(HTTPStatus.NOT_FOUND, "not found")

        def do_POST(self) -> None:
            if not self._host_ok():
                return self._err(HTTPStatus.MISDIRECTED_REQUEST, "bad host")
            if self.path != "/api/kill":
                return self._err(HTTPStatus.NOT_FOUND, "not found")
            origin = self.headers.get("Origin")
            if origin is not None and origin.split("://", 1)[-1] != self.headers.get("Host"):
                return self._err(HTTPStatus.FORBIDDEN, "cross-origin")
            if (self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json"
                    or self.headers.get("X-Doppel-Desk") != "kill"):
                return self._err(HTTPStatus.FORBIDDEN, "missing desk header")
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 < n <= 4096:
                return self._err(HTTPStatus.BAD_REQUEST, "body")
            try:
                body = orjson.loads(self.rfile.read(n))
                scope, reason = str(body.get("scope", "")), str(body.get("reason", "console"))
                rec = desk.kill(scope, reason)
            except (orjson.JSONDecodeError, AttributeError, ValueError) as exc:
                return self._err(HTTPStatus.BAD_REQUEST, str(exc)[:80])
            except OSError as exc:
                return self._err(HTTPStatus.INTERNAL_SERVER_ERROR, f"kill file not written: {type(exc).__name__}")
            return self._send(HTTPStatus.OK, orjson.dumps({"ok": True, **rec}))

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    original = server.shutdown

    def shutdown() -> None:
        stop.set()
        original()

    server.shutdown = shutdown  # type: ignore[method-assign]
    return server


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="doppel-desk-console", description="DOPPEL desk console (paper only)")
    ap.add_argument("--tape", type=Path, default=None, help="recorder tape root (read only)")
    ap.add_argument("--paper", type=Path, required=True, help="root holding one directory per paper runtime")
    ap.add_argument("--control", type=Path, required=True, help="directory the paper units watch for kill files")
    ap.add_argument("--repo", type=Path, default=None, help="deployed release (registry/, DEPLOYED_COMMIT)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8787)
    a = ap.parse_args(argv)
    if a.host not in ("127.0.0.1", "localhost", "::1"):
        ap.error("the console serves loopback only; reach it through an SSH tunnel")
    desk = Desk(a.tape, a.paper, a.control, a.repo)
    halt = threading.Event()

    def loop() -> None:
        while not halt.is_set():
            try:
                desk.tick()
            except Exception as exc:  # noqa: BLE001  (a bad poll is shown, never kills the console)
                desk._event("ERROR", f"tick failed: {type(exc).__name__}: {str(exc)[:160]}")
            halt.wait(TICK_S)

    threading.Thread(target=loop, daemon=True, name="desk-tick").start()
    server = make_server(desk, a.host, a.port)

    def stop(*_: Any) -> None:
        halt.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
