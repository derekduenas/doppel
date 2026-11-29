"""DOPPEL v4 Unified Control Plane Daemon & Institutional Command Center v2.

Zero-dependency HTTP/SSE server exposing:
- ``GET /``                   : 60 FPS HTML5 Canvas + SSE Institutional Command Center.
- ``GET /api/state``          : Point-in-time JSON telemetry snapshot.
- ``GET /api/stream``         : Server-Sent Events (SSE) push stream (500 ms cadence).
- ``POST /api/engine/toggle`` : Granular Engine A/B/C circuit-breaker toggles.
- ``POST /api/genome/action`` : Per-genome pause / resume / demote controls.
- ``POST /api/kill``          : Atomic global ``riskd`` KILL latch (disarms all genomes).
- ``POST /api/arm``           : HMAC-SHA256 authenticated owner arming gate.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import math
import os
import random
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import orjson

from .console_ui import COMMAND_CENTER_HTML

SCHEMA = "doppel.control-plane/v1"


def _utc_hms() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


def _default_telemetry() -> dict[str, Any]:
    return {
        "fair_series": [
            {"bid_c": 48.0, "ask_c": 50.0, "p_star_c": 49.4, "kalshi_c": 49.6, "edge_c": 0.4}
            for _ in range(40)
        ],
        "markout_curve": {
            "labels": ["-2s", "0", "+500ms", "+2s", "+10s", "+60s"],
            "doppel": [0.0, 0.0, 0.85, 1.65, 2.30, 2.85],
            "snipers": [-0.3, 0.0, 0.65, 1.35, 1.90, 2.15],
            "donors": [0.2, 0.0, -0.95, -1.85, -2.40, -2.90],
        },
        "l2_book": {
            "pmus_bids": [[48.0, 140.0], [47.0, 260.0], [46.0, 410.0], [45.0, 320.0], [44.0, 500.0]],
            "pmus_asks": [[50.0, 115.0], [51.0, 240.0], [52.0, 380.0], [53.0, 290.0], [54.0, 460.0]],
            "kalshi_bids": [[48.0, 120.0], [47.0, 210.0], [46.0, 350.0], [45.0, 280.0], [44.0, 400.0]],
            "kalshi_asks": [[50.0, 130.0], [51.0, 200.0], [52.0, 310.0], [53.0, 270.0], [54.0, 390.0]],
            "s6_arb_lock_c": 0.25,
        },
        "latency_hist": {
            "p50_ns": 205,
            "p95_ns": 340,
            "p99_ns": 485,
            "buckets": [
                {"label": "<250n", "count": 64},
                {"label": "<500n", "count": 26},
                {"label": "<1us", "count": 7},
                {"label": "<5us", "count": 2},
                {"label": "<50us", "count": 1},
                {"label": "<1ms", "count": 0},
                {"label": "<10m", "count": 0},
            ],
        },
        "pnl_summary": {
            "total_net_usd": 0.0,
            "realized_usd": 0.0,
            "unrealized_usd": 0.0,
            "fees_usd": 0.0,
            "liquidity_rewards_usd": 0.0,
            "win_rate_pct": 0.0,
            "total_fills": 0,
            "by_engine": {"engine_b": 0.0, "engine_a": 0.0, "engine_c": 0.0},
        },
        "pnl_series": [
            {"total": 0.0, "engine_b": 0.0, "engine_a": 0.0, "engine_c": 0.0}
            for _ in range(30)
        ],
        "open_orders": [],
        "recent_fills": [],
    }


def _empty_live_telemetry() -> dict[str, Any]:
    """Zero-fabrication telemetry for non-demo live/shadow mode until real feeds arrive."""
    return {
        "fair_series": [],
        "markout_curve": {"labels": ["-2s", "0", "+500ms", "+2s", "+10s", "+60s"], "doppel": [], "snipers": [], "donors": []},
        "l2_book": {"pmus_bids": [], "pmus_asks": [], "kalshi_bids": [], "kalshi_asks": [], "s6_arb_lock_c": None},
        "latency_hist": {"p50_ns": None, "p95_ns": None, "p99_ns": None, "buckets": []},
        "pnl_summary": {
            "total_net_usd": 0.0,
            "realized_usd": 0.0,
            "unrealized_usd": 0.0,
            "fees_usd": 0.0,
            "liquidity_rewards_usd": 0.0,
            "win_rate_pct": 0.0,
            "total_fills": 0,
            "by_engine": {"engine_b": 0.0, "engine_a": 0.0, "engine_c": 0.0},
        },
        "pnl_series": [],
        "open_orders": [],
        "recent_fills": [],
    }


@dataclass
class ControlPlaneState:
    kill_file: Path
    arm_secret: bytes
    demo_mode: bool = False
    recorders: dict[str, dict[str, Any]] = field(default_factory=dict)
    reconcile_status: str = "UNVERIFIED"
    toxicity_regime: str = "Normal"
    toxicity_vpin: float = 0.0
    toxicity_ssm_2s_c: float = 0.0
    toxicity_veto_count: int = 0
    operator_cluster_count: int = 0
    donor_radar_count: int = 0
    donor_qualifying_count: int = 0
    donor_expected_null: float = 0.0
    sniper_count: int = 0
    donor_sample: list[str] = field(default_factory=list)
    sniper_sample: list[str] = field(default_factory=list)
    upgrade_alerts: list[dict[str, Any]] = field(default_factory=list)
    meta_oracle_weights: dict[str, float] = field(default_factory=dict)
    engines: dict[str, bool] = field(
        default_factory=lambda: {"engine_b": True, "engine_a": True, "engine_c": False}
    )
    ladder: list[dict[str, Any]] = field(default_factory=list)
    telemetry: dict[str, Any] = field(default_factory=_empty_live_telemetry)
    events: deque[dict[str, str]] = field(default_factory=lambda: deque(maxlen=120))
    owner_armed: bool = False
    _used_nonces: set[str] = field(default_factory=set, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        if self.demo_mode and not self.telemetry.get("fair_series"):
            self.telemetry = _default_telemetry()
            self.reconcile_status = "ARMED_DEMO"

    def log_event(self, kind: str, msg: str) -> None:
        self.events.append({"time": _utc_hms(), "kind": kind, "msg": msg})

    def kill_active(self) -> bool:
        return self.kill_file.exists()

    def trigger_kill(self, reason: str = "console_manual_kill") -> dict[str, Any]:
        with self._lock:
            # Write & fsync the durable KILL latch FIRST before mutating state or claiming success.
            self.kill_file.parent.mkdir(parents=True, exist_ok=True)
            payload = orjson.dumps(
                {"reason": reason, "ts_ns": time.time_ns()}, option=orjson.OPT_SORT_KEYS
            ) + b"\n"
            tmp = self.kill_file.with_suffix(".tmp")
            with tmp.open("wb") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            tmp.replace(self.kill_file)

            self.owner_armed = False
            self.reconcile_status = "KILL_LATCH_WRITTEN_UNRESOLVED"
            for k in self.engines:
                self.engines[k] = False
            for row in self.ladder:
                row["owner_armed"] = False
            self.log_event(
                "KILL",
                f"Durable KILL latch written ({reason}) -> awaiting runtime cancel confirmation",
            )
            return self.snapshot_unlocked()

    def toggle_engine(self, engine: str, enabled: bool) -> tuple[bool, dict[str, Any]]:
        with self._lock:
            if engine not in self.engines:
                return False, self.snapshot_unlocked()
            if enabled and self.kill_active():
                return False, self.snapshot_unlocked()
            self.engines[engine] = bool(enabled)
            self.log_event("ENGINE", f"{engine} {'ENABLED' if enabled else 'PAUSED'}")
            return True, self.snapshot_unlocked()

    def genome_action(self, genome_id: str, action: str) -> tuple[bool, dict[str, Any]]:
        with self._lock:
            for row in self.ladder:
                if row.get("genome_id") == genome_id:
                    if action == "demote":
                        row["tier"] = "DEMOTED"
                        row["owner_armed"] = False
                        row["allocation_usd"] = 0.0
                    elif action == "pause":
                        row["watchdog"] = "PAUSED"
                        row["allocation_usd"] = 0.0
                    elif action == "resume" and not self.kill_active():
                        row["tier"] = "SHADOW"
                        row["watchdog"] = "UNARMED"
                    else:
                        return False, self.snapshot_unlocked()
                    self.log_event("ENGINE", f"Genome {genome_id} -> {action.upper()}")
                    return True, self.snapshot_unlocked()
            return False, self.snapshot_unlocked()

    def verify_arm_token(self, token_hex: str, nonce: str) -> bool:
        if not token_hex or not nonce:
            return False
        expected = hmac.new(
            self.arm_secret, f"ARM:{nonce}".encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected, token_hex.strip().lower())

    def arm(self, token_hex: str, nonce: str) -> tuple[bool, str, dict[str, Any]]:
        with self._lock:
            if self.kill_active():
                return False, "kill_latch_present", self.snapshot_unlocked()
            if nonce in self._used_nonces:
                return False, "nonce_replayed", self.snapshot_unlocked()
            if not self.verify_arm_token(token_hex, nonce):
                return False, "invalid_arm_signature", self.snapshot_unlocked()
            if len(self._used_nonces) > 4096:
                self._used_nonces.clear()
            self._used_nonces.add(nonce)
            self.owner_armed = True
            self.log_event("RECONCILE", f"Owner cryptographic arm verified (nonce={nonce})")
            return True, "armed", self.snapshot_unlocked()

    def step_demo_telemetry(self, rng: random.Random) -> None:
        """Advance realistic microstructure telemetry for local demo/inspection mode."""
        with self._lock:
            series: list[dict[str, float]] = self.telemetry["fair_series"]
            last = series[-1]
            kalshi_move = rng.gauss(0.0, 0.75)
            kalshi_c = max(12.0, min(88.0, last["kalshi_c"] + kalshi_move))
            p_star_c = max(12.0, min(88.0, 0.72 * last["p_star_c"] + 0.28 * kalshi_c + rng.gauss(0.0, 0.35)))
            mid_c = max(12.0, min(88.0, 0.85 * ((last["bid_c"] + last["ask_c"]) * 0.5) + 0.15 * p_star_c))
            bid_c = round(mid_c - 1.0, 1)
            ask_c = round(mid_c + 1.0, 1)
            edge_c = round(p_star_c - ask_c if p_star_c >= mid_c else bid_c - p_star_c, 2)
            series.append(
                {
                    "bid_c": bid_c,
                    "ask_c": ask_c,
                    "p_star_c": round(p_star_c, 2),
                    "kalshi_c": round(kalshi_c, 2),
                    "edge_c": edge_c,
                }
            )
            if len(series) > 80:
                del series[: len(series) - 80]

            self.toxicity_vpin = max(0.08, min(0.92, self.toxicity_vpin + rng.gauss(0.0, 0.045)))
            self.toxicity_ssm_2s_c = round(0.9 - 1.8 * self.toxicity_vpin + rng.gauss(0.0, 0.15), 2)
            if abs(kalshi_move) >= 1.25 or self.toxicity_vpin >= 0.72:
                self.toxicity_regime = "ToxicVeto"
                self.toxicity_veto_count += 1
                self.log_event("VETO", f"ToxicityShield pulled quotes (Kalshi d={kalshi_move:+.2f}c, VPIN={self.toxicity_vpin:.2f})")
            elif rng.random() < 0.18:
                self.toxicity_regime = "DonorSurplus"
                self.log_event("FILL", f"Donor Radar flow hit -> Engine A tightened spread at {p_star_c:.1f}c")
            else:
                self.toxicity_regime = "Normal"

            # Update L2 book and S6 arb spread.
            s6_lock = round(100.0 - bid_c - (100.0 - kalshi_c + 0.5) - 1.7, 2)
            self.telemetry["l2_book"] = {
                "pmus_bids": [[round(bid_c - i, 1), round(90 + rng.uniform(20, 260), 0)] for i in range(5)],
                "pmus_asks": [[round(ask_c + i, 1), round(90 + rng.uniform(20, 260), 0)] for i in range(5)],
                "kalshi_bids": [[round(kalshi_c - 1 - i, 1), round(80 + rng.uniform(20, 220), 0)] for i in range(5)],
                "kalshi_asks": [[round(kalshi_c + 1 + i, 1), round(80 + rng.uniform(20, 220), 0)] for i in range(5)],
                "s6_arb_lock_c": s6_lock,
            }

            # Update per-strategy P&L, open orders, and recent fills blotter.
            pnl = self.telemetry["pnl_summary"]
            if self.ladder and not self.kill_active():
                active_rows = [r for r in self.ladder if r.get("tier") != "DEMOTED"][:6]
                # Refresh working quotes (open orders) when Maker Engine A is enabled and not vetoed.
                open_orders: list[dict[str, Any]] = []
                if self.engines.get("engine_a") and self.toxicity_regime != "ToxicVeto" and active_rows:
                    for idx, row in enumerate(active_rows[:3]):
                        open_orders.append({
                            "order_id": f"dpl-demo-{1000 + idx}",
                            "strategy": row["name"],
                            "engine": "Engine A",
                            "venue": "PMUS",
                            "side": "BUY UP",
                            "price_c": round(max(1.0, p_star_c - 2.0 - idx * 0.5), 1),
                            "qty": 25,
                            "post_only": True,
                            "edge_c": round(2.0 + idx * 0.5, 2),
                        })
                        open_orders.append({
                            "order_id": f"dpl-demo-{2000 + idx}",
                            "strategy": row["name"],
                            "engine": "Engine A",
                            "venue": "PMUS",
                            "side": "SELL UP",
                            "price_c": round(min(99.0, p_star_c + 2.0 + idx * 0.5), 1),
                            "qty": 25,
                            "post_only": True,
                            "edge_c": round(2.0 + idx * 0.5, 2),
                        })
                self.telemetry["open_orders"] = open_orders

                # Simulate fills & per-strategy P&L updates when an engine is enabled.
                if active_rows and rng.random() < 0.45:
                    row = rng.choice(active_rows)
                    eng_key = "engine_b" if (row.get("mode") == "TAKER" and self.engines.get("engine_b")) else (
                        "engine_a" if self.engines.get("engine_a") else ("engine_c" if self.engines.get("engine_c") else None)
                    )
                    if eng_key is not None:
                        qty = rng.choice([10, 25, 50])
                        side = "BUY UP" if p_star_c >= mid_c else "SELL UP"
                        px_c = ask_c if eng_key == "engine_b" else (bid_c if side == "BUY UP" else ask_c)
                        fee_usd = round(0.0052 * qty if eng_key == "engine_b" else 0.0, 3)
                        mk_2s_c = round(rng.gauss(1.8 if eng_key == "engine_a" else 1.4, 1.3), 2)
                        fill_pnl = round((mk_2s_c / 100.0) * qty - fee_usd, 2)
                        lr_usd = round(0.02 * (qty / 25.0), 3) if eng_key == "engine_a" else 0.0

                        row["fills"] = int(row.get("fills", 0)) + 1
                        row["wins"] = int(row.get("wins", 0)) + (1 if fill_pnl > 0 else 0)
                        row["inv"] = int(row.get("inv", 0)) + (qty if side == "BUY UP" else -qty)
                        row["realized_pnl_usd"] = round(float(row.get("realized_pnl_usd", 0.0)) + fill_pnl, 2)
                        row["unrealized_pnl_usd"] = round(float(row.get("inv", 0)) * (p_star_c - mid_c) / 100.0, 2)
                        row["fees_usd"] = round(float(row.get("fees_usd", 0.0)) + fee_usd, 3)
                        row["lr_usd"] = round(float(row.get("lr_usd", 0.0)) + lr_usd, 3)

                        pnl["by_engine"][eng_key] = round(float(pnl["by_engine"].get(eng_key, 0.0)) + fill_pnl + lr_usd, 2)
                        fills_list: list[dict[str, Any]] = self.telemetry["recent_fills"]
                        fills_list.insert(0, {
                            "time": _utc_hms(),
                            "strategy": row["name"],
                            "engine": eng_key.replace("_", " ").upper(),
                            "venue": "PMUS",
                            "side": side,
                            "price_c": px_c,
                            "qty": qty,
                            "fee_usd": fee_usd,
                            "markout_2s_c": mk_2s_c,
                            "net_pnl_usd": fill_pnl,
                        })
                        if len(fills_list) > 40:
                            del fills_list[40:]

                realized = round(math.fsum(float(r.get("realized_pnl_usd", 0.0)) for r in self.ladder), 2)
                unrealized = round(math.fsum(float(r.get("unrealized_pnl_usd", 0.0)) for r in self.ladder), 2)
                fees_tot = round(math.fsum(float(r.get("fees_usd", 0.0)) for r in self.ladder), 2)
                lr_tot = round(math.fsum(float(r.get("lr_usd", 0.0)) for r in self.ladder), 2)
                tot_fills = sum(int(r.get("fills", 0)) for r in self.ladder)
                tot_wins = sum(int(r.get("wins", 0)) for r in self.ladder)
                pnl["realized_usd"] = realized
                pnl["unrealized_usd"] = unrealized
                pnl["fees_usd"] = fees_tot
                pnl["liquidity_rewards_usd"] = lr_tot
                pnl["total_net_usd"] = round(realized + unrealized + lr_tot, 2)
                pnl["total_fills"] = tot_fills
                pnl["win_rate_pct"] = round(100.0 * tot_wins / tot_fills, 1) if tot_fills else 0.0

                pseries: list[dict[str, float]] = self.telemetry["pnl_series"]
                pseries.append({
                    "total": pnl["total_net_usd"],
                    "engine_b": pnl["by_engine"]["engine_b"],
                    "engine_a": pnl["by_engine"]["engine_a"],
                    "engine_c": pnl["by_engine"]["engine_c"],
                })
                if len(pseries) > 80:
                    del pseries[: len(pseries) - 80]

            if rng.random() < 0.08:
                self.log_event("RECONCILE", "5s venue reconciliation OK (drift=0.00 contracts, $0.00 cash)")

    def snapshot_unlocked(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "ts_ns": time.time_ns(),
            "demo_mode": self.demo_mode,
            "kill_active": self.kill_active(),
            "owner_armed": self.owner_armed and not self.kill_active(),
            "reconcile_status": self.reconcile_status,
            "recorders": dict(self.recorders),
            "engines": dict(self.engines),
            "toxicity": {
                "regime": self.toxicity_regime,
                "vpin": round(self.toxicity_vpin, 4),
                "ssm_2s_c": self.toxicity_ssm_2s_c,
                "veto_count": self.toxicity_veto_count,
            },
            "intake": {
                "operator_clusters": self.operator_cluster_count,
                "donor_radar_count": self.donor_radar_count,
                "donor_qualifying_count": self.donor_qualifying_count,
                "donor_expected_null": self.donor_expected_null,
                "sniper_count": self.sniper_count,
                "donor_sample": list(self.donor_sample[:8]),
                "sniper_sample": list(self.sniper_sample[:8]),
                "upgrade_alerts": list(self.upgrade_alerts[-20:]),
            },
            "meta_oracle_weights": dict(self.meta_oracle_weights),
            "ladder": copy.deepcopy(self.ladder),
            "telemetry": copy.deepcopy(self.telemetry),
            "events": list(self.events),
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self.snapshot_unlocked()


def hydrate_from_repo(state: ControlPlaneState, repo_root: Path) -> None:
    """Populate ControlPlaneState with real registry genomes and frozen Cohort v2 slices."""
    reg_path = repo_root / "registry" / "genomes.jsonl"
    if reg_path.is_file():
        by_id: dict[str, dict[str, Any]] = {}
        for line in reg_path.read_bytes().splitlines():
            if not line.strip():
                continue
            try:
                rec = orjson.loads(line)
            except orjson.JSONDecodeError:
                continue
            g = rec.get("genome")
            if isinstance(g, dict) and g.get("name"):
                gid = str(rec.get("genome_id") or g.get("id") or "")
                u = g.get("universe") or {}
                by_id[gid or g["name"]] = {
                    "genome_id": gid[:12] if gid else "sealed",
                    "name": str(g.get("name", "")),
                    "mode": str(g.get("mode", "")).upper(),
                    "venue": str(u.get("venue", "pmus")).upper(),
                    "horizons": ",".join(u.get("horizons", ("5m",))),
                    "tier": "SHADOW",
                    "watchdog": "UNARMED",
                    "e_value": 1.0,
                    "allocation_usd": 0.0,
                    "owner_armed": False,
                }
        state.ladder = list(by_id.values())

    donors_path = repo_root / "evidence" / "2026-11-28-cohort-v2-freeze" / "cohort-v2-donors.json"
    snipers_path = repo_root / "evidence" / "2026-11-28-cohort-v2-freeze" / "cohort-v2-snipers.json"
    if donors_path.is_file():
        d = orjson.loads(donors_path.read_bytes())
        state.donor_radar_count = len(d.get("wallets", ()))
        state.donor_qualifying_count = int((d.get("eligible") or {}).get("donor_qualifying", 0))
        state.donor_expected_null = float(((d.get("null") or {}).get("donor_floor") or {}).get("expected_null", 0.0))
        state.donor_sample = [str(w) for w in d.get("wallets", ())[:8]]
        state.operator_cluster_count = len(set(d.get("wallets", ())) | set(d.get("controls", ())))
    if snipers_path.is_file():
        s = orjson.loads(snipers_path.read_bytes())
        state.sniper_count = len(s.get("wallets", ()))
        state.sniper_sample = [str(w) for w in s.get("wallets", ())[:8]]
        state.operator_cluster_count += state.sniper_count

    state.log_event(
        "RECONCILE",
        f"Hydrated {len(state.ladder)} sealed genomes, {state.donor_qualifying_count} qual donors, {state.sniper_count} snipers",
    )


class JournalTailer:
    """Incrementally tails real ``doppel-paper`` (journal.jsonl) & ``doppel-core-exec`` (shadow.jsonl)."""

    def __init__(self, state: ControlPlaneState, journal_dir: Path) -> None:
        self.state = state
        self.journal_dir = journal_dir
        self._offsets: dict[Path, int] = {}
        self._file_strategy: dict[Path, str] = {}

    def _discover_files(self) -> list[Path]:
        if not self.journal_dir.exists():
            return []
        found: list[Path] = []
        for pattern in ("journal*.jsonl", "shadow*.jsonl", "*/journal*.jsonl", "*/shadow*.jsonl"):
            for p in sorted(self.journal_dir.glob(pattern)):
                if p.is_file() and p not in found:
                    found.append(p)
        return found

    def _find_or_create_row(self, strategy_name: str, mode: str = "HYBRID", venue: str = "PMUS") -> dict[str, Any]:
        for row in self.state.ladder:
            if row.get("name") == strategy_name or row.get("genome_id") == strategy_name:
                return row
        row: dict[str, Any] = {
            "genome_id": strategy_name[:12],
            "name": strategy_name,
            "mode": mode,
            "venue": venue,
            "horizons": "5m",
            "tier": "SHADOW",
            "watchdog": "LIVE",
            "e_value": 1.0,
            "allocation_usd": 0.0,
            "owner_armed": False,
            "fills": 0,
            "wins": 0,
            "inv": 0,
            "realized_pnl_usd": 0.0,
            "unrealized_pnl_usd": 0.0,
            "fees_usd": 0.0,
            "lr_usd": 0.0,
        }
        self.state.ladder.append(row)
        return row

    def _recompute_pnl_unlocked(self) -> None:
        pnl = self.state.telemetry["pnl_summary"]
        realized = round(math.fsum(float(r.get("realized_pnl_usd", 0.0)) for r in self.state.ladder), 2)
        unrealized = round(math.fsum(float(r.get("unrealized_pnl_usd", 0.0)) for r in self.state.ladder), 2)
        fees_tot = round(math.fsum(float(r.get("fees_usd", 0.0)) for r in self.state.ladder), 2)
        lr_tot = round(math.fsum(float(r.get("lr_usd", 0.0)) for r in self.state.ladder), 2)
        tot_fills = sum(int(r.get("fills", 0)) for r in self.state.ladder)
        tot_wins = sum(int(r.get("wins", 0)) for r in self.state.ladder)
        tot_settled = sum(int(r.get("settled_windows", 0)) for r in self.state.ladder)
        denom = tot_settled if tot_settled > 0 else tot_fills
        pnl["realized_usd"] = realized
        pnl["unrealized_usd"] = unrealized
        pnl["fees_usd"] = fees_tot
        pnl["liquidity_rewards_usd"] = lr_tot
        pnl["total_net_usd"] = round(realized + unrealized + lr_tot, 2)
        pnl["total_fills"] = tot_fills
        pnl["win_rate_pct"] = round(100.0 * tot_wins / denom, 1) if denom else 0.0

        pseries: list[dict[str, float]] = self.state.telemetry["pnl_series"]
        pseries.append({
            "total": pnl["total_net_usd"],
            "engine_b": float(pnl["by_engine"].get("engine_b", 0.0)),
            "engine_a": float(pnl["by_engine"].get("engine_a", 0.0)),
            "engine_c": float(pnl["by_engine"].get("engine_c", 0.0)),
        })
        if len(pseries) > 80:
            del pseries[: len(pseries) - 80]

    def _apply_record_unlocked(self, path: Path, rec: dict[str, Any]) -> None:
        kind = rec.get("k")
        if kind == "run":
            raw_g = rec.get("genome")
            g: dict[str, Any] = raw_g if isinstance(raw_g, dict) else {}
            name = str(rec.get("genome_name") or g.get("name") or path.parent.name or "paper-run")
            self._file_strategy[path] = name
            self._find_or_create_row(name, mode=str(g.get("mode", "HYBRID")).upper())
            self.state.log_event("RECONCILE", f"Attached live paper journal for {name}")
            return

        if kind == "fill":
            strat = str(rec.get("strategy") or self._file_strategy.get(path) or path.parent.name or "doppel-paper")
            is_maker = bool(rec.get("maker", rec.get("role") == "maker"))
            eng_key = "engine_a" if is_maker else "engine_b"
            row = self._find_or_create_row(strat, mode="MAKER" if is_maker else "TAKER")
            qty = float(rec.get("qty", rec.get("size", 0.0)))
            if "price_c" in rec:
                raw_px = float(rec["price_c"])
            elif "px" in rec:
                raw_px = float(rec["px"]) * 100.0
            else:
                raw_px = float(rec.get("price", 0.5)) * 100.0
            side_raw = str(rec.get("side", "buy")).upper()
            side = "BUY UP" if side_raw in ("BUY", "BUY_UP", "BUY UP", "BID", "UP") else "SELL UP"
            fee = float(rec.get("fee", rec.get("fee_usd", 0.0)))
            mk_2s = float(rec.get("markout_2s_c", 0.0))
            net_pnl = float(rec.get("net_pnl_usd", -fee))

            row["fills"] = int(row.get("fills", 0)) + 1
            if "inv" in rec:
                row["inv"] = round(float(rec["inv"]), 4)
            else:
                row["inv"] = round(float(row.get("inv", 0.0)) + (qty if side == "BUY UP" else -qty), 4)
            row["fees_usd"] = round(float(row.get("fees_usd", 0.0)) + fee, 4)
            if "net_pnl_usd" in rec:
                row["realized_pnl_usd"] = round(float(row.get("realized_pnl_usd", 0.0)) + net_pnl, 4)
                if net_pnl > 0:
                    row["wins"] = int(row.get("wins", 0)) + 1
                pnl_by = self.state.telemetry["pnl_summary"]["by_engine"]
                pnl_by[eng_key] = round(float(pnl_by.get(eng_key, 0.0)) + net_pnl, 2)

            fills_list: list[dict[str, Any]] = self.state.telemetry["recent_fills"]
            fills_list.insert(0, {
                "time": _utc_hms(),
                "strategy": strat,
                "engine": eng_key.replace("_", " ").upper(),
                "venue": str(rec.get("venue", "PMUS")).upper(),
                "side": side,
                "price_c": round(raw_px, 2),
                "qty": qty,
                "fee_usd": round(fee, 4),
                "markout_2s_c": round(mk_2s, 2),
                "net_pnl_usd": round(net_pnl, 2),
            })
            if len(fills_list) > 40:
                del fills_list[40:]
            self._recompute_pnl_unlocked()
            self.state.log_event("FILL", f"{strat} {side} {qty:g} @ {raw_px:.1f}c (fee ${fee:.3f})")
            return

        if kind == "settle":
            strat = str(rec.get("strategy") or self._file_strategy.get(path) or path.parent.name or "doppel-paper")
            row = self._find_or_create_row(strat)
            net_usd = float(rec.get("net_usd", 0.0))
            fees_usd = float(rec.get("fees_usd", 0.0))
            row["realized_pnl_usd"] = round(float(row.get("realized_pnl_usd", 0.0)) + net_usd, 4)
            row["unrealized_pnl_usd"] = 0.0
            final_inv = float(rec.get("final_inventory", 0.0))
            if final_inv != 0.0:
                row["inv"] = round(float(row.get("inv", 0.0)) - final_inv, 4)
            row["settled_windows"] = int(row.get("settled_windows", 0)) + 1
            if net_usd > 0:
                row["wins"] = int(row.get("wins", 0)) + 1
            if fees_usd > 0 and int(row.get("fills", 0)) == 0:
                row["fees_usd"] = round(float(row.get("fees_usd", 0.0)) + fees_usd, 4)
            eng_key = "engine_a" if row.get("mode") == "MAKER" else "engine_b"
            pnl_by = self.state.telemetry["pnl_summary"]["by_engine"]
            pnl_by[eng_key] = round(float(pnl_by.get(eng_key, 0.0)) + net_usd, 2)
            self._recompute_pnl_unlocked()
            self.state.log_event("RECONCILE", f"Settled {rec.get('slug', strat)} net={net_usd:+.2f} USD")
            return

        if kind == "risk":
            ev = str(rec.get("event", "risk"))
            self.state.log_event("KILL" if "loss" in ev or "halt" in ev else "VETO", f"Paper risk event: {ev}")
            return

        if rec.get("mode") == "shadow":
            venue = str(rec.get("venue", "PMUS")).upper()
            method = str(rec.get("method", "POST")).upper()
            req_path = str(rec.get("path", ""))
            raw_body = rec.get("body")
            body: dict[str, Any] = raw_body if isinstance(raw_body, dict) else {}
            self.state.recorders["doppel-core-exec"] = {
                "status": "SHADOW_LIVE",
                "last_ts_ns": int(rec.get("ts_ns", time.time_ns())),
            }
            if "heartbeat" in req_path:
                return
            if method == "DELETE":
                self.state.telemetry["open_orders"] = []
                self.state.log_event("VETO", f"Shadow {venue} DELETE {req_path}")
            elif method == "POST":
                post_only = bool(body.get("postOnly", body.get("post_only", False)))
                oid = str(body.get("clientOrderId", body.get("client_order_id", "shadow-ord")))
                px_obj = body.get("price", body.get("yes_price", 50.0))
                if isinstance(px_obj, dict):
                    px_raw = float(px_obj.get("value", 0.5))
                else:
                    px_raw = float(px_obj)
                px_c = px_raw * 100.0 if px_raw <= 1.0 else px_raw
                qty = float(body.get("quantity", body.get("count", body.get("size", 1.0))))
                intent_raw = str(body.get("intent", "")).upper()
                if "SELL" in intent_raw:
                    side = "SELL UP"
                elif "BUY" in intent_raw:
                    side = "BUY UP"
                else:
                    side = str(body.get("side", "BUY")).upper()
                if post_only:
                    orders: list[dict[str, Any]] = self.state.telemetry["open_orders"]
                    orders.insert(0, {
                        "order_id": oid,
                        "strategy": "doppel-core-exec",
                        "engine": "Engine A",
                        "venue": venue,
                        "side": side,
                        "price_c": round(px_c, 2),
                        "qty": qty,
                        "post_only": True,
                        "edge_c": 0.0,
                    })
                    if len(orders) > 20:
                        del orders[20:]
                self.state.log_event("ENGINE", f"Shadow {venue} POST {side} {qty:g} @ {px_c:.1f}c ({'MAKER' if post_only else 'IOC'})")

    def poll(self) -> int:
        """Read any newly appended complete JSONL lines across all discovered journals."""
        processed = 0
        for path in self._discover_files():
            offset = self._offsets.get(path, 0)
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size < offset:
                offset = 0
            if size == offset:
                continue
            with path.open("rb") as fh:
                fh.seek(offset)
                chunk = fh.read()
            last_nl = chunk.rfind(b"\n")
            if last_nl < 0:
                continue
            complete = chunk[: last_nl + 1]
            self._offsets[path] = offset + len(complete)
            with self.state._lock:
                for line in complete.splitlines():
                    if not line.strip():
                        continue
                    try:
                        rec = orjson.loads(line)
                    except orjson.JSONDecodeError:
                        continue
                    if isinstance(rec, dict):
                        self._apply_record_unlocked(path, rec)
                        processed += 1
        return processed


def make_console_server(
    state: ControlPlaneState, host: str = "127.0.0.1", port: int = 8787
) -> ThreadingHTTPServer:
    """Create a bound ``ThreadingHTTPServer`` serving the DOPPEL v4 Command Center v2."""
    stop_stream = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, obj: dict[str, Any]) -> None:
            body = orjson.dumps(obj, option=orjson.OPT_SORT_KEYS)
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(COMMAND_CENTER_HTML)))
                self.end_headers()
                self.wfile.write(COMMAND_CENTER_HTML)
                return
            if self.path == "/api/state":
                self._send_json(HTTPStatus.OK, state.snapshot())
                return
            if self.path == "/api/stream":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                try:
                    while not stop_stream.is_set():
                        frame = b"data: " + orjson.dumps(state.snapshot(), option=orjson.OPT_SORT_KEYS) + b"\n\n"
                        self.wfile.write(frame)
                        self.wfile.flush()
                        if stop_stream.wait(0.5):
                            break
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(min(length, 65_536)) if length > 0 else b"{}"
            try:
                body = orjson.loads(raw) if raw else {}
            except orjson.JSONDecodeError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
                return
            if not isinstance(body, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "expected_object"})
                return

            if self.path == "/api/kill":
                snap = state.trigger_kill(reason=str(body.get("reason", "api_kill")))
                self._send_json(HTTPStatus.OK, snap)
                return
            if self.path == "/api/arm":
                ok, msg, snap = state.arm(str(body.get("token", "")), str(body.get("nonce", "")))
                self._send_json(HTTPStatus.OK if ok else HTTPStatus.FORBIDDEN, {"ok": ok, "message": msg, "state": snap})
                return
            if self.path == "/api/engine/toggle":
                ok, snap = state.toggle_engine(str(body.get("engine", "")), bool(body.get("enabled", False)))
                self._send_json(HTTPStatus.OK if ok else HTTPStatus.FORBIDDEN, {"ok": ok, "state": snap})
                return
            if self.path == "/api/genome/action":
                ok, snap = state.genome_action(str(body.get("genome_id", "")), str(body.get("action", "")))
                self._send_json(HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST, {"ok": ok, "state": snap})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    server = ThreadingHTTPServer((host, port), Handler)
    orig_shutdown = server.shutdown

    def _shutdown_with_stream() -> None:
        stop_stream.set()
        orig_shutdown()

    server.shutdown = _shutdown_with_stream  # type: ignore[method-assign]
    return server


def _load_arm_secret(secret_file: Path | None) -> bytes:
    import os

    if secret_file is not None and secret_file.exists():
        return secret_file.read_bytes().strip()
    cred_dir = os.environ.get("CREDENTIALS_DIRECTORY")
    if cred_dir:
        cred_path = Path(cred_dir) / "arm-secret"
        if cred_path.exists():
            return cred_path.read_bytes().strip()
    env_val = os.environ.get("DOPPEL_ARM_SECRET", "")
    if env_val:
        return env_val.encode("utf-8")
    raise RuntimeError(
        "arm secret missing: provide --arm-secret-file, CREDENTIALS_DIRECTORY/arm-secret, or DOPPEL_ARM_SECRET"
    )


def main(argv: list[str] | None = None) -> int:
    import argparse
    import signal

    parser = argparse.ArgumentParser(description="DOPPEL v4 Institutional Command Center v2")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--kill-file", type=Path, default=Path("/var/lib/doppel-core/KILL"))
    parser.add_argument("--arm-secret-file", type=Path, default=None)
    parser.add_argument("--repo", type=Path, default=None, help="Hydrate registry genomes & Cohort v2 slices")
    parser.add_argument(
        "--journal-dir",
        type=Path,
        default=None,
        help="Tail real doppel-paper journal*.jsonl and doppel-core-exec shadow.jsonl files",
    )
    parser.add_argument(
        "--tape-dir",
        type=Path,
        default=None,
        help="Read live APEX tape dir (pmus_books, kalshi_books, ref_brti_live, status.json) for real-time books & Shadow edge eval",
    )
    parser.add_argument("--demo-feed", action="store_true", help="Stream simulated microstructure telemetry locally")
    args = parser.parse_args(argv)

    secret = _load_arm_secret(args.arm_secret_file)
    demo_mode = bool(args.demo_feed) and args.journal_dir is None and args.tape_dir is None
    state = ControlPlaneState(kill_file=args.kill_file, arm_secret=secret, demo_mode=demo_mode)
    if args.repo is not None:
        hydrate_from_repo(state, args.repo)

    stop_bg = threading.Event()
    if args.tape_dir is not None:
        from .live_tape import LiveTapeFeed

        tape_feed = LiveTapeFeed(state=state, tape_dir=args.tape_dir)
        tape_feed.poll()

        def _tape_loop() -> None:
            while not stop_bg.is_set():
                try:
                    tape_feed.poll()
                except Exception as exc:  # noqa: BLE001
                    with state._lock:
                        state.log_event("VETO", f"LiveTapeFeed poll error: {exc}")
                stop_bg.wait(0.75)

        threading.Thread(target=_tape_loop, daemon=True).start()

    if args.journal_dir is not None:
        tailer = JournalTailer(state, args.journal_dir)
        tailer.poll()

        def _tail_loop() -> None:
            while not stop_bg.is_set():
                try:
                    tailer.poll()
                except Exception as exc:  # noqa: BLE001
                    with state._lock:
                        state.log_event("VETO", f"JournalTailer poll error: {exc}")
                stop_bg.wait(0.5)

        threading.Thread(target=_tail_loop, daemon=True).start()
    elif demo_mode:
        rng = random.Random(20261129)

        def _demo_loop() -> None:
            while not stop_bg.is_set():
                state.step_demo_telemetry(rng)
                stop_bg.wait(0.5)

        threading.Thread(target=_demo_loop, daemon=True).start()

    server = make_console_server(state, host=args.host, port=args.port)

    def _stop(_signum: int, _frame: Any) -> None:
        stop_bg.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        server.serve_forever()
    finally:
        stop_bg.set()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
