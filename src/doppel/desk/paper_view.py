"""Paper desk view: what each ``doppel-paper`` runtime has journaled, read incrementally and verified.

Every number here comes from a paper journal (``paper/journal.py``): fills are the frozen twin engine's
fill model on the live tape, P&L is the sum of the journal's ``settle`` records. Nothing is simulated
by the desk. Each line's hash chain is checked as it is read (``n``, ``prev``, ``h``); a break is shown
and stops reading that journal, so a tampered or torn file is visible instead of silently summed.

Registry status comes from ``registry/genomes.jsonl``: a genome is shown as registered only when its id
is in a ``register`` row. Unregistered genomes are flagged; they are not counted trials.
"""

from __future__ import annotations

import hashlib
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import orjson

NS = 1_000_000_000
GENESIS = "0" * 64
LIVE_CYCLE_S = 30.0
READ_BUDGET = 8 << 20          # journal bytes per poll per runtime (catch-up after a restart is spread out)


def _digest(prev: str, body: dict) -> str:
    return hashlib.sha256(prev.encode() + orjson.dumps(body, option=orjson.OPT_SORT_KEYS)).hexdigest()


def load_registry(repo: Path | None) -> dict[str, dict]:
    """genome id -> {name, family, seq, eval_window} for every ``register`` row."""
    out: dict[str, dict] = {}
    p = None if repo is None else Path(repo) / "registry" / "genomes.jsonl"
    if p is None or not p.is_file():
        return out
    for line in p.read_bytes().splitlines():
        try:
            r = orjson.loads(line)
        except orjson.JSONDecodeError:
            continue
        if r.get("kind") == "register" and r.get("genome_id"):
            ew = r.get("eval_window") or {}
            out[r["genome_id"]] = {"name": r.get("name"), "family": r.get("family"), "seq": r.get("seq"),
                                   "eval_start": ew.get("start"), "eval_end": ew.get("end")}
    return out


@dataclass
class Runtime:
    """State of one paper runtime, rebuilt from its journal."""
    name: str
    path: Path
    files: dict[str, int] = field(default_factory=dict)     # journal file -> bytes consumed
    n: int = 0
    head: str = GENESIS
    chain_error: str | None = None
    genome: dict = field(default_factory=dict)
    run: dict = field(default_factory=dict)
    last_cycle_wall: int | None = None
    last_cycle_t: int | None = None
    halted: str | None = None
    kill_seen: bool = False
    open_windows: dict[str, dict] = field(default_factory=dict)
    inventory: dict[str, float] = field(default_factory=dict)
    pending: dict[tuple, dict] = field(default_factory=dict)  # (slug, side, ver) -> intent
    resting: dict[tuple, dict] = field(default_factory=dict)  # (slug, side) -> live quote
    fills: deque = field(default_factory=lambda: deque(maxlen=60))
    settles: list = field(default_factory=list)
    risk: deque = field(default_factory=lambda: deque(maxlen=20))
    ack_counts: dict[str, int] = field(default_factory=dict)
    n_fills: int = 0
    fees_usd: float = 0.0
    realized_usd: float = 0.0
    decisions: int = 0
    skips: dict[str, int] = field(default_factory=dict)

    # -------------------------------------------------------------- reading
    def poll(self) -> None:
        if self.chain_error is not None:
            return
        budget = READ_BUDGET
        for f in sorted(self.path.glob("journal-*.jsonl")):
            if budget <= 0:
                return
            start = self.files.get(f.name, 0)
            try:
                with open(f, "rb") as fh:
                    fh.seek(start)
                    data = fh.read(budget)
            except OSError:
                continue
            cut = data.rfind(b"\n") + 1
            if cut == 0:
                continue
            for line in data[:cut].splitlines():
                if not self._line(line):
                    return
            self.files[f.name] = start + cut
            budget -= cut

    def _line(self, line: bytes) -> bool:
        try:
            rec = orjson.loads(line)
        except orjson.JSONDecodeError:
            self.chain_error = f"line {self.n}: not JSON"
            return False
        h = rec.pop("h", None)
        if rec.get("n") != self.n or rec.get("prev") != self.head or h != _digest(self.head, rec):
            self.chain_error = f"line {self.n}: hash chain broken"
            return False
        self.n += 1
        self.head = h
        self._apply(rec)
        return True

    def _apply(self, r: dict) -> None:
        k = r.get("k")
        if k == "run":
            self.run = {key: r.get(key) for key in ("code_sha256", "cfg", "admission", "data", "wall", "t")}
            self.genome = r.get("genome") or {}
        elif k == "cycle":
            self.last_cycle_wall, self.last_cycle_t = r.get("wall"), r.get("W")
            self.halted = r.get("halted") or self.halted
            self.kill_seen = self.kill_seen or bool(r.get("kill"))
        elif k == "open":
            self.open_windows[r["slug"]] = {"slug": r["slug"], "start": r.get("start"), "end": r.get("end"),
                                            "horizon": r.get("horizon")}
        elif k == "decide":
            self.decisions += 1
            for s in r.get("skips") or ():
                self.skips[s] = self.skips.get(s, 0) + 1
        elif k == "intent":
            if r.get("kind") in ("post", "cancel", "replace") and r.get("ver") is not None:
                self.pending[(r["slug"], r.get("side"), r["ver"])] = {"px": r.get("px"), "size": r.get("size"),
                                                                      "t": r.get("t")}
        elif k == "ack":
            st = str(r.get("status"))
            self.ack_counts[st] = self.ack_counts.get(st, 0) + 1
            key = (r.get("slug"), r.get("side"), r.get("ver"))
            intent = self.pending.pop(key, None)
            if st == "live" and intent is not None and intent.get("px") is not None:
                self.resting[(r.get("slug"), r.get("side"))] = {**intent, "slug": r.get("slug"),
                                                                "side": r.get("side"), "since": r.get("t")}
            elif st == "cancelled":
                self.resting.pop((r.get("slug"), r.get("side")), None)
        elif k == "fill":
            self.n_fills += 1
            self.fees_usd += float(r.get("fee") or 0.0)
            self.inventory[r["slug"]] = float(r.get("inv") or 0.0)
            self.fills.append({key: r.get(key) for key in ("t", "slug", "role", "side", "px", "qty", "fee", "via", "inv")})
            if r.get("role") == "maker":
                side = "bid" if r.get("side") == "buy" else "ask"
                q = self.resting.get((r["slug"], side))
                if q is not None and q.get("size") is not None:
                    q["size"] = round(float(q["size"]) - float(r.get("qty") or 0.0), 6)
                    if q["size"] <= 1e-9:
                        self.resting.pop((r["slug"], side), None)
        elif k == "settle":
            slug = str(r.get("slug"))
            self.open_windows.pop(slug, None)
            self.inventory.pop(slug, None)
            for key in [key for key in self.resting if key[0] == slug]:
                del self.resting[key]
            for key in [key for key in self.pending if key[0] == slug]:
                del self.pending[key]
            net = r.get("net_usd")
            if isinstance(net, (int, float)) and r.get("status") != "unsettled_worst_case":
                self.realized_usd += float(net)
            self.settles.append({key: r.get(key) for key in ("t", "slug", "end", "net_usd", "gross_usd", "fees_usd",
                                                             "n_fills", "contracts", "outcome", "ptb", "settle",
                                                             "status", "final_inventory")})
            if len(self.settles) > 2000:
                del self.settles[:-2000]
        elif k == "risk":
            self.risk.append({key: r.get(key) for key in ("t", "event", "why", "limit_usd", "day_worst_case_net_usd")})
            if r.get("event") in ("halt", "halt_all"):
                self.halted = r.get("why") or self.halted

    # -------------------------------------------------------------- view
    def view(self, registry: dict[str, dict], now_ns: int) -> dict:
        gid = self.genome.get("id") if isinstance(self.genome, dict) else None
        if gid is None and self.genome:
            try:
                from ..strategy.genome import from_dict
                gid = from_dict(self.genome).id
            except Exception:  # noqa: BLE001  (a genome the installed code cannot parse is shown unregistered)
                gid = None
        reg = registry.get(gid or "")
        age = None if self.last_cycle_wall is None else (now_ns - self.last_cycle_wall) / NS
        if self.chain_error:
            state = "JOURNAL_BROKEN"
        elif self.halted:
            state = "HALTED"
        elif age is None:
            state = "STARTING"
        elif age > LIVE_CYCLE_S:
            state = "STALLED"
        else:
            state = "RUNNING"
        risk = self.genome.get("risk") if isinstance(self.genome, dict) else {}
        curve, total = [], 0.0
        for s in self.settles:
            if isinstance(s.get("net_usd"), (int, float)) and s.get("status") != "unsettled_worst_case":
                total += float(s["net_usd"])
                curve.append([s.get("end"), round(total, 4)])
        traded = [s for s in self.settles if (s.get("n_fills") or 0) > 0]
        wins = sum(1 for s in traded if (s.get("net_usd") or 0) > 0)
        return {
            "name": self.name, "genome_id": gid, "mode": self.genome.get("mode"),
            "horizons": (self.genome.get("universe") or {}).get("horizons"),
            "registered": reg is not None, "registry": reg,
            "state": state, "halted": self.halted, "kill_seen": self.kill_seen, "chain_error": self.chain_error,
            "journal_lines": self.n, "journal_head": self.head[:16], "last_cycle_age_s": None if age is None else round(age, 1),
            "code_sha256": (self.run.get("code_sha256") or "")[:16], "admission": (self.run.get("admission") or {}).get("state"),
            "opening": (self.run.get("cfg") or {}).get("opening"), "latency_ms": (self.run.get("cfg") or {}).get("latency_ms"),
            "max_loss_per_day": (risk or {}).get("max_loss_per_day"), "max_inventory": (risk or {}).get("max_inventory"),
            "open_windows": sorted(self.open_windows.values(), key=lambda w: w.get("start") or 0),
            "inventory": {k: v for k, v in self.inventory.items() if abs(v) > 1e-9},
            "resting": sorted(self.resting.values(), key=lambda q: (q.get("slug") or "", q.get("side") or "")),
            "fills": list(self.fills)[-25:][::-1], "n_fills": self.n_fills,
            "settled_windows": len(self.settles), "traded_windows": len(traded), "winning_windows": wins,
            "realized_usd": round(self.realized_usd, 4), "fees_usd": round(self.fees_usd, 4),
            "curve": curve[-500:], "recent_settles": self.settles[-12:][::-1],
            "risk": list(self.risk)[::-1], "ack_counts": self.ack_counts, "decisions": self.decisions,
            "skips": dict(sorted(self.skips.items(), key=lambda kv: -kv[1])[:6]),
        }


class PaperDesk:
    """All paper runtimes under ``root`` (one directory per runtime, each with ``journal-*.jsonl``)."""

    def __init__(self, root: Path, repo: Path | None, clock=time.time_ns):
        self.root, self.repo, self.clock = Path(root), repo, clock
        self.registry = load_registry(repo)
        self.runtimes: dict[str, Runtime] = {}

    def poll(self) -> None:
        if self.root.is_dir():
            for d in sorted(p for p in self.root.iterdir() if p.is_dir()):
                if any(d.glob("journal-*.jsonl")) and d.name not in self.runtimes:
                    self.runtimes[d.name] = Runtime(d.name, d)
        for rt in self.runtimes.values():
            rt.poll()

    def snapshot(self) -> dict:
        now = self.clock()
        views = [rt.view(self.registry, now) for rt in self.runtimes.values()]
        views.sort(key=lambda v: (not v["registered"], (v.get("registry") or {}).get("family") or "", v["name"]))
        return {"root": str(self.root), "runtimes": views,
                "totals": {"runtimes": len(views),
                           "running": sum(v["state"] == "RUNNING" for v in views),
                           "halted": sum(v["state"] == "HALTED" for v in views),
                           "unregistered": sum(not v["registered"] for v in views),
                           "realized_usd": round(sum(v["realized_usd"] for v in views), 4),
                           "fees_usd": round(sum(v["fees_usd"] for v in views), 4),
                           "fills": sum(v["n_fills"] for v in views),
                           "settled_windows": sum(v["settled_windows"] for v in views)}}
