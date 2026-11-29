"""Causal candidate forecasts and in-process monitoring for an admitted paper session."""

from __future__ import annotations

import bisect
import hashlib
import math
from collections import deque
from dataclasses import dataclass, field
from statistics import stdev

import orjson

from ..lab.skilldecay import CLIP, LAM, watchdog_update
from ..strategy.shadow_probability import ShadowProbability
from ..lab.xvenue import API_COEF, API_REBATE, PmusOrderFees
from ..twin.features import Features
from ..twin.tape import Book, NS
from .inputs import LiveWindow

UNARMED = "UNARMED"
HEALTHY = "HEALTHY"
WARN = "WARN_THROTTLE_50"
KILL = "KILL_DEMOTE_SHADOW"
MAX_BOOK_AGE = 3 * NS
HORIZONS_NS = {"markout_500ms": NS // 2, "markout_2s": 2 * NS,
               "markout_10s": 10 * NS, "markout_60s": 60 * NS}
OBSERVABLE = ("delta_log_loss", "markout_2s", "markout_10s")
MARKETS_PER_BLOCK = 100
MIN_COVERED_MARKETS = 95
BASELINE_BLOCKS = 20
CONFIRM_BLOCKS = 20
BASELINE_SE = 2.86
DECLINE_SE = 3.5
SIGMA_FLOORS = {"delta_log_loss": 0.01, "markout_2s": 0.10, "markout_10s": 0.10}


def coverage_policy() -> dict:
    """The preregistered policy sealed into v2 Shadow admission."""
    return {"schema": "doppel.shadow-watchdog-coverage/v1", "metrics": list(OBSERVABLE),
            "markets_per_block": MARKETS_PER_BLOCK, "min_covered_markets": MIN_COVERED_MARKETS,
            "baseline_blocks": BASELINE_BLOCKS, "confirm_blocks": CONFIRM_BLOCKS,
            "baseline_se": BASELINE_SE, "decline_se": DECLINE_SE, "sigma_floors": dict(SIGMA_FLOORS),
            "cusum_lambda": LAM, "log_loss_clip": CLIP,
            "kill_missing": "worst_bounded_loss", "warn_missing": "observed_only",
            "insufficient": "unarmed_preserve_history", "recover": "next_sufficient_block"}


def _row(body: dict) -> dict:
    return {**body, "record_sha256": hashlib.sha256(orjson.dumps(body, option=orjson.OPT_SORT_KEYS)).hexdigest()}


def _book_at(books: list[Book], gaps: list[int], t: int, *, strict: bool) -> Book | None:
    # Clock stamps are integer nanoseconds. Subtract one to exclude a tied witness.
    bound = t - int(strict)
    i = bisect.bisect_right(books, bound, key=lambda b: b.tw) - 1
    if i < 0:
        return None
    book = books[i]
    j = bisect.bisect_right(gaps, bound) - 1
    if (not book.open or book.best_bid is None or book.best_ask is None
            or not 0 < book.best_bid <= book.best_ask < 1
            or t - book.tw > MAX_BOOK_AGE or (j >= 0 and gaps[j] >= book.tw)):
        return None
    return book


def paper_marks(w: LiveWindow) -> dict[str, float | None]:
    """Per-fill side-adjusted markouts in cents using fresh in-market books."""
    marks: dict[str, float | None] = dict.fromkeys(HORIZONS_NS)
    if w.late or not w.sim.fills or w.wt.source != "ws":
        return marks
    books, gaps = sorted(w.wt.books, key=lambda b: b.tw), sorted(w.wt.gaps)
    qty = math.fsum(f["qty"] for f in w.sim.fills)
    for name, delta in HORIZONS_NS.items():
        total = 0.0
        for f in w.sim.fills:
            at = f["t_ns"] + delta
            book = _book_at(books, gaps, at, strict=False) if at < w.end * NS else None
            mid = None if book is None else book.mid
            if mid is None:
                break
            side = 1.0 if f["side"] == "buy" else -1.0
            total += 100.0 * side * (mid - f["px"]) * f["qty"]
        else:
            marks[name] = round(total / qty, 4)
    return marks


def realized_promo_net(w: LiveWindow, y: int) -> float:
    orders: dict[object, PmusOrderFees] = {}
    charges = []
    for i, fill in enumerate(w.sim.fills):
        if fill["role"] == "taker":
            order = w.sim.fill_order_ids[i] if i < len(w.sim.fill_order_ids) else None
            key = order if order is not None else ("single_fill", i)
            if key not in orders:
                orders[key] = PmusOrderFees()
            charges.append(orders[key].charge(fill["px"], fill["qty"], coef=API_COEF, rebate=API_REBATE))
    return round(w.sim.cash + w.sim.inv * y - math.fsum(charges), 6)


def _probability(value: float | None) -> float | None:
    return min(1 - CLIP, max(CLIP, value)) if value is not None and math.isfinite(value) else None


def _delta_ll(p: float | None, mid: float | None, y: int | None) -> float | None:
    if p is None or mid is None or y not in (0, 1):
        return None
    return math.log(p) - math.log(mid) if y == 1 else math.log1p(-p) - math.log1p(-mid)


def _adverse_delta_ll(p: float | None, mid: float | None) -> float:
    if p is not None and mid is not None:
        # Relative to the market forecast, the side favoured by the model is up iff p > mid.
        return math.log(p) - math.log(mid) if p < mid else math.log1p(-p) - math.log1p(-mid)
    model_likelihood = CLIP if p is None else min(p, 1 - p)
    market_likelihood = 1 - CLIP if mid is None else max(mid, 1 - mid)
    return math.log(model_likelihood) - math.log(market_likelihood)


def _adverse_markout(w: LiveWindow) -> float:
    if not w.sim.fills:
        return -100.0
    qty = math.fsum(fill["qty"] for fill in w.sim.fills)
    # Match the observed aggregation, with the mark set against each fill's side.
    adverse = math.fsum(100.0 * (-fill["px"] if fill["side"] == "buy" else fill["px"] - 1.0)
                        * fill["qty"] for fill in w.sim.fills)
    return round(adverse / qty, 4)


@dataclass
class DecayBlocks:
    """Calibrate on observed means and apply separate WARN and adverse KILL streams."""

    sigma_floor: float
    baseline: list[float] = field(default_factory=list)
    recent: deque[float] = field(default_factory=lambda: deque(maxlen=CONFIRM_BLOCKS))
    sensor: dict | None = None
    kill_recent: deque[float] = field(default_factory=lambda: deque(maxlen=CONFIRM_BLOCKS))
    kill_sensor: dict | None = None
    mean: float | None = None
    sigma: float | None = None
    completed: int = 0

    @property
    def armed(self) -> bool:
        return (self.mean is not None and self.sigma is not None
                and self.mean - BASELINE_SE * self.sigma / math.sqrt(BASELINE_BLOCKS) > self.sigma_floor)

    def observe(self, value: float | None, adverse: float | None = None) -> tuple[bool, bool]:
        if value is None:
            return False, False
        self.completed += 1
        if self.sigma is None:
            self.baseline.append(value)
            if len(self.baseline) == BASELINE_BLOCKS:
                self.mean = math.fsum(self.baseline) / BASELINE_BLOCKS
                self.sigma = max(self.sigma_floor, stdev(self.baseline))
            return False, False
        if not self.armed:
            return False, False
        adverse = value if adverse is None else adverse
        self.sensor = watchdog_update(self.sensor, value, sigma=self.sigma)
        self.kill_sensor = watchdog_update(self.kill_sensor, adverse, sigma=self.sigma)
        self.recent.append(value)
        self.kill_recent.append(adverse)
        warn = self.sensor["g"] > LAM / 2 and self._confirmed(self.recent)
        kill = self.kill_sensor["g"] > LAM and self._confirmed(self.kill_recent)
        return warn, kill

    def _confirmed(self, recent: deque[float]) -> bool:
        if len(recent) < CONFIRM_BLOCKS or self.mean is None or self.mean <= 0 or self.sigma is None:
            return False
        recent_mean = math.fsum(recent) / CONFIRM_BLOCKS
        se = math.hypot(self.sigma / math.sqrt(BASELINE_BLOCKS),
                        max(self.sigma_floor, stdev(recent)) / math.sqrt(CONFIRM_BLOCKS))
        return recent_mean <= self.mean / 2 and self.mean - recent_mean >= DECLINE_SE * se


@dataclass
class ShadowWatchdog:
    model: ShadowProbability
    genome_id: str
    state: str = UNARMED
    pending: dict[str, dict] = field(default_factory=dict)
    ready: dict[str, dict] = field(default_factory=dict)
    detectors: dict[str, DecayBlocks] = field(default_factory=lambda: {
        name: DecayBlocks(SIGMA_FLOORS[name]) for name in OBSERVABLE})
    block_rows: int = 0
    block_values: dict[str, list[float]] = field(default_factory=lambda: {name: [] for name in OBSERVABLE})
    block_missing_losses: dict[str, list[float]] = field(default_factory=lambda: {name: [] for name in OBSERVABLE})
    insufficient_streak: dict[str, int] = field(default_factory=lambda: dict.fromkeys(OBSERVABLE, 0))

    def forecast(self, w: LiveWindow, t: int, now: int, *, active: bool) -> dict:
        if w.slug in self.pending or t != (w.start + self.model.offset_s) * NS:
            raise ValueError("unexpected or duplicate probability cutoff")
        book = _book_at(sorted(w.wt.books, key=lambda b: b.tw), sorted(w.wt.gaps), t,
                        strict=True) if active and t <= now < w.end * NS and not w.late else None
        mid = book.mid if book is not None else None
        probability, inputs = None, None
        if mid is not None:
            # Whole-second reference observations use the prior second. The L2 snapshot
            # has its own strictly prior receipt clock. Never mutate the trading features.
            x = Features(w.sim.g, w.ref, w.cfg.feature_config()).at(t // NS - 1, book, 0.0)
            probability = self.model.predict(x)
            if probability is not None:
                inputs = {name: x[name] for name, _ in self.model.weights}
        row = _row({
            "stage": "forecast", "window_id": w.slug, "ts_ns": t, "genome_id": self.genome_id,
            "window_end_ns": w.end * NS, "observation_ns": now,
            "model_sha256": self.model.sha256, "book_tw_ns": book.tw if book is not None else None,
            "reference_cutoff_ns": t - NS, "features": inputs,
            "p_hat": probability, "p_mkt_mid": mid, "realized_y": None, "net_return_02085": None,
            "e_value_running": None, **dict.fromkeys(HORIZONS_NS),
            "status": "SEALED" if probability is not None else "UNMEASURED",
        })
        self.pending[w.slug] = row
        return row

    def settle(self, w: LiveWindow, t: int, result: dict | None, e_value: float | None,
               *, active: bool, missing: bool = False) -> tuple[dict, list[dict]]:
        forecast = self.pending.get(w.slug)
        if forecast is None:
            raise ValueError("settlement is missing its scheduled forecast record")
        outcome = None if result is None else result["outcome"]
        row = _row({
            "stage": "missing_settlement" if missing else "settlement", "window_id": w.slug, "ts_ns": t,
            "genome_id": self.genome_id,
            "forecast_sha256": forecast["record_sha256"], "p_hat": forecast["p_hat"],
            "p_mkt_mid": forecast["p_mkt_mid"], "realized_y": outcome,
            "net_return_02085": None if outcome is None else realized_promo_net(w, outcome),
            "e_value_running": e_value, **paper_marks(w), "adverse_markout_c": _adverse_markout(w),
            "monitor_eligible": active and not w.late,
        })
        self.ready[w.slug] = row
        events = []
        while self.pending and (key := next(iter(self.pending))) in self.ready:
            self.pending.pop(key)
            events.extend(self.consume(self.ready.pop(key)))
        return row, events

    def consume(self, row: dict) -> list[dict]:
        """Consume the reconciliation record in the same form published to JSONL."""
        if self.state == KILL:
            return []
        p, mid = (_probability(row[key]) for key in ("p_hat", "p_mkt_mid"))
        values = {"delta_log_loss": _delta_ll(p, mid, row["realized_y"]), "markout_2s": row["markout_2s"],
                  "markout_10s": row["markout_10s"]}
        # A missing fill side/price or forecast uses the bounded worst case.
        markout_loss = row.get("adverse_markout_c", -100.0)
        if markout_loss is None or not math.isfinite(markout_loss) or not -100.0 <= markout_loss <= 0.0:
            markout_loss = -100.0
        for name, value in values.items():
            if row["monitor_eligible"] and value is not None and math.isfinite(value):
                self.block_values[name].append(value)
            else:
                adverse = _adverse_delta_ll(p, mid) if name == "delta_log_loss" else markout_loss
                self.block_missing_losses[name].append(adverse)
        self.block_rows += 1
        if self.block_rows < MARKETS_PER_BLOCK:
            return []
        coverage = {name: len(xs) for name, xs in self.block_values.items()}
        missing = {name: MARKETS_PER_BLOCK - count for name, count in coverage.items()}
        means, adverse_means, decisions = {}, {}, {}
        for name, values in self.block_values.items():
            enough = coverage[name] >= MIN_COVERED_MARKETS
            self.insufficient_streak[name] = 0 if enough else self.insufficient_streak[name] + 1
            means[name] = adverse_means[name] = None
            if enough:
                means[name] = math.fsum(values) / coverage[name]
                adverse_means[name] = math.fsum((*values, *self.block_missing_losses[name])) / MARKETS_PER_BLOCK
                decisions[name] = self.detectors[name].observe(means[name], adverse_means[name])
        self.block_rows = 0
        self.block_values = {name: [] for name in OBSERVABLE}
        self.block_missing_losses = {name: [] for name in OBSERVABLE}
        if self.state in (UNARMED, HEALTHY):
            ready = not any(self.insufficient_streak.values()) and all(metric.armed for metric in self.detectors.values())
            self.state = HEALTHY if ready else UNARMED
        warns = [name for name, (warn, _) in decisions.items() if warn]
        kills = [name for name, (_, kill) in decisions.items() if kill]
        report = {"window_id": row["window_id"], "markets_per_block": MARKETS_PER_BLOCK,
                  "coverage": coverage, "missing": missing, "insufficient_streak": self.insufficient_streak.copy(),
                  "delta_log_loss": means["delta_log_loss"], "observed_means": means, "adverse_means": adverse_means}
        events = []
        for phase, reasons in ((WARN, warns), (KILL, kills)):
            if reasons and (phase == KILL or self.state in (HEALTHY, UNARMED)):
                self.state = phase
                events.append({**report, "event": "transition", "state": phase, "metrics": reasons})
        return events or [{**report, "event": "block", "state": self.state}]

    def snapshot(self) -> dict:
        return {"status": self.state,
                "markets_per_block": MARKETS_PER_BLOCK, "markets_in_block": self.block_rows,
                "log_loss_measured": self.detectors["delta_log_loss"].sigma is not None,
                "metrics": {name: {"complete_blocks": metric.completed, "baseline_mean": metric.mean,
                                   "armed": metric.armed,
                                   "sigma": metric.sigma, "confirmation_blocks": len(metric.recent),
                                   "g": (metric.sensor or {}).get("g"),
                                   "kill_g": (metric.kill_sensor or {}).get("g"),
                                   "insufficient_streak": self.insufficient_streak[name]}
                            for name, metric in self.detectors.items()}}
