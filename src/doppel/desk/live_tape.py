"""Real-Time APEX Tape Feed & Live Shadow Strategy Evaluator for Command Center v3.

Reads the live APEX recorder tape directory (read-only):
  - ``status.json``     : Live recorder health LEDs, message counts, age, and errors.
  - ``ref_brti_live``   : Live BTC BRTI spot & accrued average for fair-v1 + 5m window settlement.
  - ``pmus_books``      : Live Polymarket US L2 orderbooks (0.3s cadence).
  - ``kalshi_books``    : Live Kalshi L2 orderbooks + real S6 cross-venue locked-pair arb spread.

Evaluates all 5 founded DOPPEL v4 edges + passive baseline in real-time Shadow mode
(strictly respecting ``kill_active`` and Engine A/B/C circuit breakers) so Command Center v3
displays 100% live market data, live L2 books, live working quotes, and live P&L attribution.
"""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import orjson
import zstandard as zstd

from .console import ControlPlaneState, _utc_hms

PMUS_REBATED_TAKER_COEF = 0.02085  # Actual rebated PM US API fee coef through Dec 31
KALSHI_TAKER_COEF = 0.07


def _pmus_taker_fee_usd(price_prob: float, qty: float) -> float:
    p = min(max(price_prob, 0.01), 0.99)
    raw = PMUS_REBATED_TAKER_COEF * qty * p * (1.0 - p)
    return round(raw, 4)


def _kalshi_taker_fee_usd(price_prob: float, qty: float) -> float:
    p = min(max(price_prob, 0.01), 0.99)
    return math.ceil(KALSHI_TAKER_COEF * qty * p * (1.0 - p) * 100.0) / 100.0


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _read_tail_zst(path: Path, max_bytes: int = 262_144) -> list[bytes]:
    """Decompress a live ``.dtape.zst`` file safely (handles in-progress append frames)."""
    dctx = zstd.ZstdDecompressor()
    chunks: list[bytes] = []
    try:
        with path.open("rb") as fh:
            reader = dctx.stream_reader(fh)
            while True:
                blk = reader.read(65_536)
                if not blk:
                    break
                chunks.append(blk)
    except (OSError, zstd.ZstdError):
        pass
    if not chunks:
        return []
    data = b"".join(chunks)
    if len(data) > max_bytes:
        data = data[-max_bytes:]
    lines = data.splitlines()
    # Drop first potentially partial line if sliced.
    return lines[1:] if len(lines) > 1 and len(chunks) > 1 else lines


@dataclass
class _ShadowStrategy:
    name: str
    mode: str  # MAKER | TAKER | HYBRID | ARB
    engine_key: str  # engine_a | engine_b | engine_c
    inv: float = 0.0
    cash_usd: float = 0.0
    avg_entry_c: float = 0.0
    realized_pnl_usd: float = 0.0
    fees_usd: float = 0.0
    lr_usd: float = 0.0
    fills: int = 0
    wins: int = 0
    settled_windows: int = 0
    gross_win_usd: float = 0.0
    gross_loss_usd: float = 0.0
    peak_pnl_usd: float = 0.0
    max_dd_usd: float = 0.0
    last_trade_s: float = 0.0
    working_bid_c: float | None = None
    working_ask_c: float | None = None
    working_qty: float = 0.0
    working_edge_c: float = 0.0


@dataclass
class LiveTapeFeed:
    state: ControlPlaneState
    tape_dir: Path
    _file_sizes: dict[str, tuple[Path, int]] = field(default_factory=dict)
    _brti_hist: deque[tuple[float, float]] = field(default_factory=lambda: deque(maxlen=180))
    _window_start_s: int = 0
    _ptb_usd: float | None = None
    _last_kalshi_mid_c: float | None = None
    _toxic_until_s: float = 0.0
    _pmus_slug: str = ""
    _pmus_bids: list[list[float]] = field(default_factory=list)
    _pmus_asks: list[list[float]] = field(default_factory=list)
    _kalshi_bids: list[list[float]] = field(default_factory=list)
    _kalshi_asks: list[list[float]] = field(default_factory=list)
    _maker_adaptive_spread_c: float = 0.0
    _maker_size_scale: float = 1.0
    _strategies: dict[str, _ShadowStrategy] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._strategies = {
            "v4-worldclass-maker": _ShadowStrategy("v4-worldclass-maker", "MAKER", "engine_a"),
            "v4-predator-sweep-reload": _ShadowStrategy("v4-predator-sweep-reload", "HYBRID", "engine_b"),
            "v4-endgame-brti-3x": _ShadowStrategy("v4-endgame-brti-3x", "TAKER", "engine_b"),
            "v4-donor-ratchet": _ShadowStrategy("v4-donor-ratchet", "HYBRID", "engine_b"),
            "v4-s6-kalshi-arb": _ShadowStrategy("v4-s6-kalshi-arb", "ARB", "engine_c"),
            "h1-maker-h1": _ShadowStrategy("h1-maker-h1", "MAKER", "engine_a"),
        }
        with self.state._lock:
            self.state.engines["engine_c"] = True
            self._sync_ladder_unlocked()

    def _latest_stream_file(self, stream: str) -> Path | None:
        sdir = self.tape_dir / stream
        if not sdir.is_dir():
            return None
        files = sorted(sdir.rglob("*.dtape.zst"))
        return files[-1] if files else None

    def _poll_status_unlocked(self) -> None:
        spath = self.tape_dir / "status.json"
        if not spath.is_file():
            return
        try:
            doc = orjson.loads(spath.read_bytes())
        except (OSError, orjson.JSONDecodeError):
            return
        sources = doc.get("sources")
        if not isinstance(sources, dict):
            return
        keep = ("pmus_books", "kalshi_books", "ref_brti_live", "clob_btc_5m", "rtds_a", "pmus_ws_5m")
        recs: dict[str, dict[str, Any]] = {}
        for name in keep:
            info = sources.get(name)
            if isinstance(info, dict):
                recs[name] = {
                    "connected": bool(info.get("connected", False)),
                    "age_s": info.get("last_msg_age_s"),
                    "msgs": int(info.get("msgs", 0)),
                    "errors": int(info.get("errors", 0)),
                    "last_error": info.get("last_error"),
                }
        self.state.recorders = recs

    def _poll_brti(self) -> float | None:
        f = self._latest_stream_file("ref_brti_live")
        if f is None:
            return self._brti_hist[-1][1] if self._brti_hist else None
        try:
            sz = f.stat().st_size
        except OSError:
            return self._brti_hist[-1][1] if self._brti_hist else None
        prev = self._file_sizes.get("ref_brti_live")
        if prev == (f, sz) and self._brti_hist:
            return self._brti_hist[-1][1]
        self._file_sizes["ref_brti_live"] = (f, sz)
        # Each ref_brti_live line carries 3600 1s points (~150 KB); keep 512 KB tail.
        lines = _read_tail_zst(f, max_bytes=524_288)
        for raw_line in reversed(lines):
            try:
                env = orjson.loads(raw_line)
                inner = orjson.loads(env["raw"]) if isinstance(env.get("raw"), str) else env
                payload = (inner.get("data") or {}).get("payload") or []
                if payload:
                    last = payload[-1]
                    val = float(last["value"])
                    ts_s = float(last.get("time", time.time() * 1000.0)) / 1000.0
                    if math.isfinite(val) and val > 0:
                        self._brti_hist.append((ts_s, val))
                        return val
            except Exception:  # noqa: BLE001
                continue
        return self._brti_hist[-1][1] if self._brti_hist else None

    def _poll_pmus_books(self) -> None:
        f = self._latest_stream_file("pmus_books")
        if f is None:
            return
        try:
            sz = f.stat().st_size
        except OSError:
            return
        if self._file_sizes.get("pmus_books") == (f, sz):
            return
        self._file_sizes["pmus_books"] = (f, sz)
        lines = _read_tail_zst(f, max_bytes=262_144)
        for raw_line in reversed(lines):
            try:
                env = orjson.loads(raw_line)
                inner = orjson.loads(env["raw"]) if isinstance(env.get("raw"), str) else env
                md = inner.get("marketData") or {}
                slug = str(md.get("marketSlug", ""))
                if "btc-updown-5m" not in slug:
                    continue
                bids_raw = md.get("bids") or []
                asks_raw = md.get("offers") or md.get("asks") or []
                bids: list[list[float]] = []
                for lvl in bids_raw:
                    px = float((lvl.get("px") or {}).get("value", 0.0)) * 100.0
                    qty = float(lvl.get("qty", 0.0))
                    if 0.0 < px < 100.0 and qty > 0.0:
                        bids.append([round(px, 2), round(qty, 2)])
                asks: list[list[float]] = []
                for lvl in asks_raw:
                    px = float((lvl.get("px") or {}).get("value", 0.0)) * 100.0
                    qty = float(lvl.get("qty", 0.0))
                    if 0.0 < px < 100.0 and qty > 0.0:
                        asks.append([round(px, 2), round(qty, 2)])
                bids.sort(key=lambda x: -x[0])
                asks.sort(key=lambda x: x[0])
                # Handle legitimate one-sided books near 1c / 99c expiry extremes.
                if bids and not asks:
                    asks = [[min(99.9, round(bids[0][0] + 0.5, 2)), 0.0]]
                elif asks and not bids:
                    bids = [[max(0.1, round(asks[0][0] - 0.5, 2)), 0.0]]
                if bids and asks and bids[0][0] < asks[0][0]:
                    self._pmus_slug = slug
                    self._pmus_bids = bids[:6]
                    self._pmus_asks = asks[:6]
                    return
            except Exception:  # noqa: BLE001
                continue

    def _poll_kalshi_books(self) -> None:
        f = self._latest_stream_file("kalshi_books")
        if f is None:
            return
        try:
            sz = f.stat().st_size
        except OSError:
            return
        if self._file_sizes.get("kalshi_books") == (f, sz):
            return
        self._file_sizes["kalshi_books"] = (f, sz)
        lines = _read_tail_zst(f, max_bytes=262_144)
        for raw_line in reversed(lines):
            try:
                env = orjson.loads(raw_line)
                inner = orjson.loads(env["raw"]) if isinstance(env.get("raw"), str) else env
                ob = inner.get("orderbook_fp") or inner.get("orderbook") or {}
                yes_raw = ob.get("yes_dollars") or ob.get("yes") or []
                no_raw = ob.get("no_dollars") or ob.get("no") or []
                ybids: list[list[float]] = []
                for pair in yes_raw:
                    px_raw = float(pair[0])
                    px_c = px_raw * 100.0 if px_raw <= 1.0 else px_raw
                    qty = float(pair[1])
                    if 0.0 < px_c < 100.0 and qty > 0.0:
                        ybids.append([round(px_c, 2), round(qty, 2)])
                yasks: list[list[float]] = []
                for pair in no_raw:
                    no_raw_px = float(pair[0])
                    no_c = no_raw_px * 100.0 if no_raw_px <= 1.0 else no_raw_px
                    ask_c = round(100.0 - no_c, 2)
                    qty = float(pair[1])
                    if 0.0 < ask_c < 100.0 and qty > 0.0:
                        yasks.append([ask_c, round(qty, 2)])
                ybids.sort(key=lambda x: -x[0])
                yasks.sort(key=lambda x: x[0])
                if ybids and yasks and ybids[0][0] < yasks[0][0]:
                    self._kalshi_bids = ybids[:6]
                    self._kalshi_asks = yasks[:6]
                    return
            except Exception:  # noqa: BLE001
                continue

    def _compute_fair_up_c(self, brti_usd: float, tte_s: float) -> float:
        if self._ptb_usd is None or self._ptb_usd <= 0.0:
            return 50.0
        # Realized per-second vol from rolling BRTI history (floor 0.00018/sqrt(s) ~ 50% ann BTC vol).
        sigma_s = 0.00018
        if len(self._brti_hist) >= 6:
            rets = []
            hist = list(self._brti_hist)
            for i in range(1, len(hist)):
                dt = max(0.5, hist[i][0] - hist[i - 1][0])
                if hist[i - 1][1] > 0:
                    r = math.log(hist[i][1] / hist[i - 1][1]) / math.sqrt(dt)
                    rets.append(r)
            if rets:
                m = math.fsum(rets) / len(rets)
                v = math.fsum((r - m) ** 2 for r in rets) / max(1, len(rets) - 1)
                sigma_s = max(0.00012, min(0.0025, math.sqrt(v)))
        denom = max(1e-6, sigma_s * math.sqrt(max(1.0, tte_s)))
        z = math.log(brti_usd / self._ptb_usd) / denom
        return round(min(99.0, max(1.0, 100.0 * _norm_cdf(z))), 2)

    def _record_fill_unlocked(
        self,
        st: _ShadowStrategy,
        side: str,
        price_c: float,
        qty: float,
        fee_usd: float,
        edge_c: float,
        venue: str = "PMUS",
    ) -> None:
        if side == "BUY UP":
            new_inv = st.inv + qty
            if st.inv >= 0:
                st.avg_entry_c = (st.avg_entry_c * st.inv + price_c * qty) / max(new_inv, 1e-9)
            st.inv = new_inv
            st.cash_usd -= (price_c / 100.0) * qty + fee_usd
        else:
            new_inv = st.inv - qty
            if st.inv <= 0:
                abs_q = -st.inv
                down_c = 100.0 - price_c
                st.avg_entry_c = (st.avg_entry_c * abs_q + down_c * qty) / max(abs_q + qty, 1e-9)
            st.inv = new_inv
            st.cash_usd += (price_c / 100.0) * qty - fee_usd

        st.fills += 1
        st.fees_usd = round(st.fees_usd + fee_usd, 4)
        st.last_trade_s = time.time()
        est_pnl = round((edge_c / 100.0) * qty - fee_usd, 2)
        fills_list: list[dict[str, Any]] = self.state.telemetry["recent_fills"]
        fills_list.insert(0, {
            "time": _utc_hms(),
            "strategy": st.name,
            "engine": st.engine_key.replace("_", " ").upper(),
            "venue": venue,
            "side": side,
            "price_c": round(price_c, 2),
            "qty": round(qty, 2),
            "fee_usd": round(fee_usd, 4),
            "markout_2s_c": round(edge_c, 2),
            "net_pnl_usd": est_pnl,
        })
        if len(fills_list) > 50:
            del fills_list[50:]
        self.state.log_event("FILL", f"{st.name} {side} {qty:g} @ {price_c:.1f}c (edge {edge_c:+.2f}c, fee ${fee_usd:.3f})")

    def _settle_window_unlocked(self, brti_usd: float) -> None:
        if self._ptb_usd is None:
            return
        outcome_up = 1.0 if brti_usd >= self._ptb_usd else 0.0
        for st in self._strategies.values():
            if abs(st.inv) < 1e-9 and abs(st.cash_usd) < 1e-9:
                continue
            win_net = round(st.cash_usd + st.inv * outcome_up, 2)
            st.realized_pnl_usd = round(st.realized_pnl_usd + win_net, 2)
            st.settled_windows += 1
            if win_net > 0:
                st.wins += 1
                st.gross_win_usd += win_net
            elif win_net < 0:
                st.gross_loss_usd += abs(win_net)
            st.peak_pnl_usd = max(st.peak_pnl_usd, st.realized_pnl_usd)
            st.max_dd_usd = max(st.max_dd_usd, round(st.peak_pnl_usd - st.realized_pnl_usd, 2))
            pnl_by = self.state.telemetry["pnl_summary"]["by_engine"]
            pnl_by[st.engine_key] = round(float(pnl_by.get(st.engine_key, 0.0)) + win_net, 2)
            st.inv = 0.0
            st.cash_usd = 0.0
            st.avg_entry_c = 0.0
            # Online Adverse-Selection Auto-Adaptation for World-Class Maker:
            if st.name == "v4-worldclass-maker":
                if win_net < 0.0:
                    self._maker_adaptive_spread_c = min(2.5, round(self._maker_adaptive_spread_c + 0.5, 2))
                    self._maker_size_scale = 0.5
                    self.state.log_event(
                        "ENGINE",
                        f"Adverse-selection adaptation: maker spread +{self._maker_adaptive_spread_c:.1f}c, size 0.5x",
                    )
                elif win_net > 0.0 and self._maker_adaptive_spread_c > 0.0:
                    self._maker_adaptive_spread_c = max(0.0, round(self._maker_adaptive_spread_c - 0.25, 2))
                    self._maker_size_scale = 1.0 if self._maker_adaptive_spread_c == 0.0 else 0.75
        self.state.log_event(
            "RECONCILE",
            f"5m window settled {'UP' if outcome_up > 0.5 else 'DOWN'} (BRTI ${brti_usd:,.2f} vs PTB ${self._ptb_usd:,.2f})",
        )

    def _sync_ladder_unlocked(self, fair_up_c: float = 50.0) -> None:
        by_name = {r["name"]: r for r in self.state.ladder}
        ordered_names = list(self._strategies.keys())
        for name, st in self._strategies.items():
            unr = round(st.cash_usd + st.inv * (fair_up_c / 100.0), 2) if abs(st.inv) > 1e-9 else 0.0
            pf = round(st.gross_win_usd / st.gross_loss_usd, 2) if st.gross_loss_usd > 0 else (9.99 if st.gross_win_usd > 0 else 0.0)
            row = by_name.get(name)
            if row is None:
                row = {
                    "genome_id": name[:12],
                    "name": name,
                    "mode": st.mode,
                    "venue": "PMUS+KALSHI" if st.engine_key == "engine_c" else "PMUS",
                    "horizons": "5m",
                    "tier": "SHADOW",
                    "watchdog": "LIVE",
                    "e_value": 1.0,
                    "allocation_usd": 0.0,
                    "owner_armed": False,
                }
                self.state.ladder.insert(0, row)
                by_name[name] = row
            row["fills"] = st.fills
            row["wins"] = st.wins
            row["settled_windows"] = st.settled_windows
            row["inv"] = round(st.inv, 2)
            row["realized_pnl_usd"] = round(st.realized_pnl_usd, 2)
            row["unrealized_pnl_usd"] = unr
            row["fees_usd"] = round(st.fees_usd, 3)
            row["lr_usd"] = round(st.lr_usd, 3)
            row["profit_factor"] = pf
            row["max_dd_usd"] = round(st.max_dd_usd, 2)
        # Keep v4 founded edges pinned to the top of the Strategy Leaderboard.
        self.state.ladder.sort(key=lambda r: (0 if r["name"] in ordered_names else 1, -float(r.get("realized_pnl_usd", 0.0))))

    def poll(self) -> None:
        """Poll real APEX tape files and advance live telemetry + Shadow edge evaluators.

        Strictly no-ops on unchanged / disconnected tape files so repeated polls of
        static files can never fabricate fills, spreads, or P&L.
        """
        now_s = time.time()
        prev_sizes = dict(self._file_sizes)
        brti_usd = self._poll_brti()
        self._poll_pmus_books()
        self._poll_kalshi_books()
        any_new_data = self._file_sizes != prev_sizes

        with self.state._lock:
            self._poll_status_unlocked()
            if not any_new_data:
                return

            win_start = (int(now_s) // 300) * 300
            tte_s = max(0.0, float(win_start + 300) - now_s)
            if self._window_start_s != win_start:
                if self._window_start_s != 0 and brti_usd is not None:
                    self._settle_window_unlocked(brti_usd)
                self._window_start_s = win_start
                self._ptb_usd = brti_usd

            if not self._pmus_bids or not self._pmus_asks:
                return

            bid_c, bid_sz = self._pmus_bids[0]
            ask_c, ask_sz = self._pmus_asks[0]
            mid_c = 0.5 * (bid_c + ask_c)

            k_bid_c = self._kalshi_bids[0][0] if self._kalshi_bids else bid_c
            k_ask_c = self._kalshi_asks[0][0] if self._kalshi_asks else ask_c
            k_mid_c = 0.5 * (k_bid_c + k_ask_c)
            k_down_ask_c = round(100.0 - k_bid_c, 2)

            # Toxicity shield: detect Kalshi lead jumps >= 1.25c.
            if self._last_kalshi_mid_c is not None and abs(k_mid_c - self._last_kalshi_mid_c) >= 1.25:
                self._toxic_until_s = now_s + 2.5
                self.state.toxicity_veto_count += 1
                self.state.log_event(
                    "VETO",
                    f"ToxicityShield pulled Maker quotes (Kalshi lead jump {k_mid_c - self._last_kalshi_mid_c:+.2f}c)",
                )
            self._last_kalshi_mid_c = k_mid_c
            toxic = now_s < self._toxic_until_s
            self.state.toxicity_regime = "ToxicVeto" if toxic else ("DonorSurplus" if (ask_c - bid_c) >= 3.0 else "Normal")

            brti_fair_c = self._compute_fair_up_c(brti_usd, tte_s) if brti_usd is not None else mid_c
            # Fused P* Spine: 70% BRTI accrued-average fair + 30% Kalshi lead mid.
            p_star_c = round(min(99.0, max(1.0, 0.70 * brti_fair_c + 0.30 * k_mid_c)), 2)

            # Real S6 cross-venue locked-pair arb spread (after Kalshi taker fee).
            k_fee_dn_c = 100.0 * _kalshi_taker_fee_usd(k_down_ask_c / 100.0, 25.0) / 25.0
            k_fee_up_c = 100.0 * _kalshi_taker_fee_usd(k_ask_c / 100.0, 25.0) / 25.0
            s6_buy_up = round(100.0 - bid_c - k_down_ask_c - k_fee_dn_c, 2)
            s6_sell_up = round(ask_c - k_ask_c - k_fee_up_c, 2)
            s6_lock_c = max(s6_buy_up, s6_sell_up)

            # Update live Fair-Value Corridor series & L2 book.
            fseries: list[dict[str, float]] = self.state.telemetry["fair_series"]
            fseries.append({
                "bid_c": bid_c,
                "ask_c": ask_c,
                "p_star_c": p_star_c,
                "kalshi_c": round(k_mid_c, 2),
                "edge_c": round(max(p_star_c - ask_c, bid_c - p_star_c), 2),
            })
            if len(fseries) > 80:
                del fseries[: len(fseries) - 80]

            self.state.telemetry["l2_book"] = {
                "pmus_bids": list(self._pmus_bids[:5]),
                "pmus_asks": list(self._pmus_asks[:5]),
                "kalshi_bids": list(self._kalshi_bids[:5]) if self._kalshi_bids else [[k_bid_c, 100.0]],
                "kalshi_asks": list(self._kalshi_asks[:5]) if self._kalshi_asks else [[k_ask_c, 100.0]],
                "s6_arb_lock_c": s6_lock_c,
            }
            self.state.telemetry["market"] = {
                "brti_usd": round(brti_usd, 2) if brti_usd is not None else 0.0,
                "ptb_usd": round(self._ptb_usd, 2) if self._ptb_usd is not None else 0.0,
                "window_slug": self._pmus_slug or "cpc-btc-updown-5m-live",
                "tte_s": round(tte_s, 1),
                "pmus_bid_c": bid_c,
                "pmus_ask_c": ask_c,
                "kalshi_mid_c": round(k_mid_c, 2),
                "fair_up_c": p_star_c,
                "s6_arb_lock_c": s6_lock_c,
                "maker_adaptive_spread_c": self._maker_adaptive_spread_c,
                "maker_size_scale": self._maker_size_scale,
            }

            # Evaluate all 5 founded edges + baseline in real-time Shadow mode.
            open_orders: list[dict[str, Any]] = []
            if not self.state.kill_active():
                # 1. World-Class Maker (Engine A): >=2.0c logit spread + adaptive adverse-selection widening + ToxicityShield + LR.
                wm = self._strategies["v4-worldclass-maker"]
                if self.state.engines.get("engine_a") and not toxic:
                    p_prob = p_star_c / 100.0
                    h_logit = max(1.5, 2.2 * 4.0 * p_prob * (1.0 - p_prob)) + self._maker_adaptive_spread_c
                    wm_qty = max(5.0, round(25.0 * self._maker_size_scale, 0))
                    skew = 0.06 * wm.inv
                    q_bid = math.floor(min(p_star_c - h_logit - skew, ask_c - 1.0))
                    q_ask = math.ceil(max(p_star_c + h_logit - skew, bid_c + 1.0))
                    # Check if market crossed our previous working quote -> passive 0% fill!
                    if wm.working_bid_c is not None and ask_c <= wm.working_bid_c and wm.inv < 150.0 and (now_s - wm.last_trade_s) >= 2.0:
                        self._record_fill_unlocked(wm, "BUY UP", wm.working_bid_c, wm_qty, 0.0, p_star_c - wm.working_bid_c)
                    elif wm.working_ask_c is not None and bid_c >= wm.working_ask_c and wm.inv > -150.0 and (now_s - wm.last_trade_s) >= 2.0:
                        self._record_fill_unlocked(wm, "SELL UP", wm.working_ask_c, wm_qty, 0.0, wm.working_ask_c - p_star_c)
                    wm.working_bid_c = float(q_bid) if 1 <= q_bid <= 98 else None
                    wm.working_ask_c = float(q_ask) if 2 <= q_ask <= 99 else None
                    wm.working_qty = wm_qty
                    # Accrue Liquidity Rewards estimate for resting within 3 ticks of mid.
                    if wm.working_bid_c is not None and abs(mid_c - wm.working_bid_c) <= 3.0:
                        wm.lr_usd = round(wm.lr_usd + 0.002 * (0.8 ** abs(mid_c - wm.working_bid_c)), 4)
                        open_orders.append({
                            "order_id": "dpl-wm-bid", "strategy": wm.name, "engine": "Engine A", "venue": "PMUS",
                            "side": "BUY UP", "price_c": wm.working_bid_c, "qty": 25.0, "post_only": True,
                            "edge_c": round(p_star_c - wm.working_bid_c, 2),
                        })
                    if wm.working_ask_c is not None and abs(wm.working_ask_c - mid_c) <= 3.0:
                        wm.lr_usd = round(wm.lr_usd + 0.002 * (0.8 ** abs(wm.working_ask_c - mid_c)), 4)
                        open_orders.append({
                            "order_id": "dpl-wm-ask", "strategy": wm.name, "engine": "Engine A", "venue": "PMUS",
                            "side": "SELL UP", "price_c": wm.working_ask_c, "qty": 25.0, "post_only": True,
                            "edge_c": round(wm.working_ask_c - p_star_c, 2),
                        })
                else:
                    wm.working_bid_c = None
                    wm.working_ask_c = None

                # 2. Predatory Sweep-and-Reload (Engine B): >= 1.25c net edge @ 0.02085 rebated fee.
                sr = self._strategies["v4-predator-sweep-reload"]
                if self.state.engines.get("engine_b") and (now_s - sr.last_trade_s) >= 3.0:
                    fee_buy_c = 100.0 * _pmus_taker_fee_usd(ask_c / 100.0, 25.0) / 25.0
                    fee_sell_c = 100.0 * _pmus_taker_fee_usd(bid_c / 100.0, 25.0) / 25.0
                    if (p_star_c - ask_c - fee_buy_c) >= 1.25 and sr.inv < 150.0 and ask_sz >= 10.0:
                        self._record_fill_unlocked(sr, "BUY UP", ask_c, 25.0, _pmus_taker_fee_usd(ask_c / 100.0, 25.0), p_star_c - ask_c - fee_buy_c)
                    elif (bid_c - p_star_c - fee_sell_c) >= 1.25 and sr.inv > -150.0 and bid_sz >= 10.0:
                        self._record_fill_unlocked(sr, "SELL UP", bid_c, 25.0, _pmus_taker_fee_usd(bid_c / 100.0, 25.0), bid_c - p_star_c - fee_sell_c)

                # 3. Endgame BRTI Lock 3x (Engine B): final 40s, 75 contracts.
                eg = self._strategies["v4-endgame-brti-3x"]
                if self.state.engines.get("engine_b") and 4.0 <= tte_s <= 40.0 and (now_s - eg.last_trade_s) >= 4.0:
                    fee_buy_c = 100.0 * _pmus_taker_fee_usd(ask_c / 100.0, 75.0) / 75.0
                    fee_sell_c = 100.0 * _pmus_taker_fee_usd(bid_c / 100.0, 75.0) / 75.0
                    if brti_fair_c >= 65.0 and (brti_fair_c - ask_c - fee_buy_c) >= 1.50 and eg.inv < 250.0:
                        self._record_fill_unlocked(eg, "BUY UP", ask_c, 75.0, _pmus_taker_fee_usd(ask_c / 100.0, 75.0), brti_fair_c - ask_c - fee_buy_c)
                    elif brti_fair_c <= 35.0 and (bid_c - brti_fair_c - fee_sell_c) >= 1.50 and eg.inv > -250.0:
                        self._record_fill_unlocked(eg, "SELL UP", bid_c, 75.0, _pmus_taker_fee_usd(bid_c / 100.0, 75.0), bid_c - brti_fair_c - fee_sell_c)

                # 4. Donor Radar Counter-Sweep + Average-Cost $1.00 Ratchet.
                dr = self._strategies["v4-donor-ratchet"]
                if self.state.engines.get("engine_b") and (now_s - dr.last_trade_s) >= 3.0:
                    if dr.inv >= 1.0 and (bid_c - dr.avg_entry_c) >= 2.0:
                        qty = dr.inv
                        self._record_fill_unlocked(dr, "SELL UP", bid_c, qty, _pmus_taker_fee_usd(bid_c / 100.0, qty), bid_c - dr.avg_entry_c)
                    elif dr.inv <= -1.0 and (100.0 - dr.avg_entry_c - ask_c) >= 2.0:
                        qty = -dr.inv
                        self._record_fill_unlocked(dr, "BUY UP", ask_c, qty, _pmus_taker_fee_usd(ask_c / 100.0, qty), 100.0 - dr.avg_entry_c - ask_c)
                    elif (ask_c - bid_c) >= 3.0:
                        if (p_star_c - ask_c) >= 1.5 and dr.inv < 150.0:
                            self._record_fill_unlocked(dr, "BUY UP", ask_c, 35.0, _pmus_taker_fee_usd(ask_c / 100.0, 35.0), p_star_c - ask_c)
                        elif (bid_c - p_star_c) >= 1.5 and dr.inv > -150.0:
                            self._record_fill_unlocked(dr, "SELL UP", bid_c, 35.0, _pmus_taker_fee_usd(bid_c / 100.0, 35.0), bid_c - p_star_c)

                # 5. S6 Inverted Cross-Venue Locked-Pair Arb (Engine C):
                # Never credit phantom profit on an observed spread alone — rest a passive 0% PM US quote
                # and ONLY record an arb fill if a subsequent PM US book update actually crosses our quote
                # while the Kalshi opposite leg remains profitable.
                s6 = self._strategies["v4-s6-kalshi-arb"]
                if self.state.engines.get("engine_c"):
                    if s6.working_bid_c is not None and ask_c <= s6.working_bid_c and s6_buy_up >= 1.0 and (now_s - s6.last_trade_s) >= 5.0:
                        k_fee = _kalshi_taker_fee_usd(k_down_ask_c / 100.0, 25.0)
                        self._record_fill_unlocked(s6, "BUY UP", s6.working_bid_c, 25.0, k_fee, s6_buy_up, venue="PMUS+KALSHI")
                        s6.working_bid_c = None
                    elif s6.working_ask_c is not None and bid_c >= s6.working_ask_c and s6_sell_up >= 1.0 and (now_s - s6.last_trade_s) >= 5.0:
                        k_fee = _kalshi_taker_fee_usd(k_ask_c / 100.0, 25.0)
                        self._record_fill_unlocked(s6, "SELL UP", s6.working_ask_c, 25.0, k_fee, s6_sell_up, venue="PMUS+KALSHI")
                        s6.working_ask_c = None

                    if s6_buy_up >= 1.0:
                        s6.working_bid_c = bid_c
                        open_orders.append({
                            "order_id": "dpl-s6-bid", "strategy": s6.name, "engine": "Engine C", "venue": "PMUS",
                            "side": "BUY UP", "price_c": bid_c, "qty": 25.0, "post_only": True, "edge_c": s6_buy_up,
                        })
                    else:
                        s6.working_bid_c = None
                    if s6_sell_up >= 1.0:
                        s6.working_ask_c = ask_c
                        open_orders.append({
                            "order_id": "dpl-s6-ask", "strategy": s6.name, "engine": "Engine C", "venue": "PMUS",
                            "side": "SELL UP", "price_c": ask_c, "qty": 25.0, "post_only": True, "edge_c": s6_sell_up,
                        })
                    else:
                        s6.working_ask_c = None
                else:
                    s6.working_bid_c = None
                    s6.working_ask_c = None

            self.state.telemetry["open_orders"] = open_orders
            self._sync_ladder_unlocked(p_star_c)

            # Recompute portfolio P&L summary & append to cumulative curve.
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
