"""DOPPEL v4 Genome v2: Hybrid Maker/Taker & Sealed Meta-Oracle v2 contract.

Never mutates frozen v1 `strategy/genome.py`. Strictly requires a loaded, SHA-256
verified `ShadowProbability` v2 model whenever `meta-oracle-v2` or `meta_oracle`
is configured — zero silent fallback to `fair-v1`.
"""

from __future__ import annotations

import hashlib
import math
import time
from dataclasses import asdict, dataclass, field
from typing import Literal

import orjson

from ..strategy.genome import (
    FEATURES,
    Condition,
    Costs,
    Exit,
    KillRule,
    Risk,
    Source,
    Status,
    TakerRule,
    Universe,
)
from ..strategy.shadow_probability import ShadowProbability

SCHEMA_VERSION_V2 = 2
ModeV2 = Literal["maker", "taker", "hybrid"]


def _is_hex64(s: object) -> bool:
    return isinstance(s, str) and len(s) == 64 and all(c in "0123456789abcdef" for c in s)


@dataclass(frozen=True)
class FairModelV2:
    name: Literal["fair-v1", "meta-oracle-v2"] = "fair-v1"
    vol_window_s: int = 300
    note: str = "raw BRTI accrued-average or sealed meta-oracle-v2 spine"
    probability_sha256: str | None = None
    w_meta: float = 1.0
    w_kalshi: float = 0.35
    w_perp: float = 0.15


@dataclass(frozen=True)
class MakerRuleV2:
    quote_ref: Literal["fair", "mid", "meta_oracle"] = "fair"
    half_spread_c: float = 2.0
    size: float = 10.0
    sides: Literal["both", "bid_only", "ask_only"] = "both"
    skew_c_per_contract: float = 0.0
    requote_threshold_c: float = 1.0
    max_quote_age_s: int = 30
    pause_when: tuple[Condition, ...] = ()
    min_edge_vs_fair_c: float = 0.0
    spread_mode: Literal["cents", "logit"] = "cents"
    liquidity_reward_optimize: bool = False
    cancel_on_toxic_lead_c: float | None = None


@dataclass(frozen=True)
class GenomeV2:
    name: str
    universe: Universe
    mode: ModeV2
    source: Source
    fair: FairModelV2 = field(default_factory=FairModelV2)
    taker: tuple[TakerRule, ...] = ()
    maker: MakerRuleV2 | None = None
    exit: Exit = field(default_factory=Exit)
    risk: Risk = field(default_factory=Risk)
    costs: Costs = field(default_factory=Costs)
    kill: KillRule = field(default_factory=KillRule)
    gates: tuple[str, ...] = ("G2", "G3", "G4", "G5")
    evidence: dict = field(default_factory=dict)
    schema_version: int = SCHEMA_VERSION_V2
    status: Status = "candidate"
    created_tw: int = field(default_factory=time.time_ns)
    notes: str = ""

    def canonical(self) -> bytes:
        d = to_dict_v2(self)
        for k in ("status", "created_tw", "notes"):
            d.pop(k, None)
        return orjson.dumps(d, option=orjson.OPT_SORT_KEYS)

    @property
    def id(self) -> str:
        return hashlib.sha256(self.canonical()).hexdigest()

    def requires_meta_oracle(self) -> bool:
        return self.fair.name == "meta-oracle-v2" or (
            self.maker is not None and self.maker.quote_ref == "meta_oracle"
        )

    def _in_universe(self, x: dict[str, float]) -> bool:
        tau, tte = x.get("tau_s"), x.get("tte_s")
        if tau is None or tte is None:
            return False
        return tau >= self.universe.tau_min_s and tte >= self.universe.tte_min_s

    def taker_actions(self, x: dict[str, float]) -> list[TakerRule]:
        if self.mode not in ("taker", "hybrid") or not self._in_universe(x):
            return []
        return [r for r in self.taker if all(c.holds(x) for c in r.when)]

    def maker_paused(self, x: dict[str, float]) -> bool:
        if self.maker is None:
            return True
        return (not self._in_universe(x)) or any(c.holds(x) for c in self.maker.pause_when)

    def maker_quotes(
        self,
        x: dict[str, float],
        *,
        meta_model: ShadowProbability | None = None,
    ) -> tuple[float | None, float | None]:
        """Compute (bid_c, ask_c) strictly enforcing sealed Meta-Oracle binding (no silent fallback)."""
        m = self.maker
        if m is None or self.maker_paused(x):
            return None, None

        if m.quote_ref == "meta_oracle":
            if meta_model is None:
                raise ValueError("quote_ref='meta_oracle' requires a loaded ShadowProbability model")
            if self.fair.probability_sha256 is None or meta_model.sha256 != self.fair.probability_sha256:
                raise ValueError("loaded ShadowProbability SHA-256 does not match genome.fair.probability_sha256")
            tau_s, tte_s = x.get("tau_s"), x.get("tte_s")
            if tau_s is None or tte_s is None:
                return None, None
            p_meta = meta_model.predict_at(x, float(tau_s), float(tte_s))
            if p_meta is None or not math.isfinite(p_meta):
                return None, None
            ref = 100.0 * p_meta
        elif m.quote_ref == "fair":
            ref = 100.0 * x["fair_up"]
        else:
            ref = x.get("mid_up_c")

        if ref is None or ref != ref:
            return None, None
        fair_c = 100.0 * x["fair_up"]
        if fair_c != fair_c:
            return None, None

        skew = m.skew_c_per_contract * x.get("inventory_up", 0.0)
        h = m.half_spread_c
        if m.spread_mode == "logit":
            p = min(max(ref / 100.0, 0.01), 0.99)
            h = m.half_spread_c * 4.0 * p * (1.0 - p)
        # Anchor min_edge_vs_fair_c to the active spine (ref when meta_oracle, else fair_c).
        anchor_c = ref if m.quote_ref == "meta_oracle" else fair_c
        bid = min(round(ref - h - skew), math.floor(round(anchor_c - m.min_edge_vs_fair_c, 6)))
        ask = max(round(ref + h - skew), math.ceil(round(anchor_c + m.min_edge_vs_fair_c, 6)))
        if bid >= ask:
            ask = min(99, bid + 1)
        inv = x.get("inventory_up", 0.0)
        bid_ok = m.sides in ("both", "bid_only") and inv < self.risk.max_inventory
        ask_ok = m.sides in ("both", "ask_only") and inv > -self.risk.max_inventory
        return (
            max(1, min(99, bid)) if bid_ok else None,
            max(1, min(99, ask)) if ask_ok else None,
        )


def to_dict_v2(g: GenomeV2) -> dict:
    return asdict(g)


def from_dict_v2(d: dict) -> GenomeV2:
    d = dict(d)
    if d.get("schema_version") != SCHEMA_VERSION_V2:
        raise ValueError(f"expected GenomeV2 schema_version={SCHEMA_VERSION_V2}, got {d.get('schema_version')}")
    taker = tuple(
        TakerRule(**{**t, "when": tuple(Condition(**c) for c in t["when"])})
        for t in d.pop("taker", ())
    )
    mk = d.pop("maker", None)
    maker = (
        MakerRuleV2(**{**mk, "pause_when": tuple(Condition(**c) for c in mk.get("pause_when", ()))})
        if mk is not None
        else None
    )
    u = d.pop("universe")
    src = d.pop("source")
    return GenomeV2(
        universe=Universe(**{**u, "assets": tuple(u["assets"]), "horizons": tuple(u["horizons"])}),
        source=Source(
            **{
                **src,
                "wallets": tuple(src.get("wallets", ())),
                "dossier_sha256": tuple(src.get("dossier_sha256", ())),
                "parents": tuple(src.get("parents", ())),
            }
        ),
        fair=FairModelV2(**d.pop("fair")),
        taker=taker,
        maker=maker,
        exit=Exit(**d.pop("exit")),
        risk=Risk(**d.pop("risk")),
        costs=Costs(**d.pop("costs")),
        kill=KillRule(**d.pop("kill")),
        gates=tuple(d.pop("gates")),
        **d,
    )


def validate_v2(g: GenomeV2) -> list[str]:
    errs: list[str] = []
    if g.schema_version != SCHEMA_VERSION_V2:
        errs.append(f"expected schema_version={SCHEMA_VERSION_V2}")
    if g.mode in ("taker", "hybrid") and not g.taker:
        errs.append(f"{g.mode} genome without taker rules")
    if g.mode in ("maker", "hybrid") and g.maker is None:
        errs.append(f"{g.mode} genome without maker rule")
    if g.requires_meta_oracle() and not _is_hex64(g.fair.probability_sha256):
        errs.append("meta-oracle-v2 / meta_oracle requires a 64-hex fair.probability_sha256 binding")
    for r in g.taker:
        if not r.when:
            errs.append(f"taker rule {r.side} has no conditions")
        for c in r.when:
            if c.feature not in FEATURES:
                errs.append(f"unknown feature {c.feature}")
            if c.op == "between" and c.value_hi is None:
                errs.append(f"between without value_hi on {c.feature}")
        if r.size <= 0:
            errs.append("taker size must be > 0")
    if g.maker is not None:
        if g.maker.half_spread_c < 0 or g.maker.size <= 0:
            errs.append("maker half_spread_c >= 0 and size > 0 required")
        for c in g.maker.pause_when:
            if c.feature not in FEATURES:
                errs.append(f"unknown feature {c.feature}")
            if c.op == "between" and c.value_hi is None:
                errs.append(f"between without value_hi on {c.feature}")
    if g.kill.min_windows < 30:
        errs.append("kill.min_windows < 30: verdict would be noise")
    if g.universe.venue == "pmus" and g.costs.taker_fee_coef <= 0:
        errs.append("PM US taker fee coefficient must be > 0")
    return errs
