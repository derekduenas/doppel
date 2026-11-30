"""DOPPEL v4 Capital Ladder, Regime-Aware Contextual Bandit Allocator, Netting & Delta-Hedging.

Unifies continuous promote/demote governance with real-time capital routing:
- Capital Ladder: DISCOVER -> SHADOW ($0) -> CANARY ($50/win) -> SCALED -> FULL -> DEMOTED
  hard-gated by anytime-valid e-values, Watchdog state, and explicit owner arming.
- Regime-Aware Contextual Bandit: Discounted Thompson Sampling across market regimes
  (volatility, liquidity, TTE, cross-venue basis) with uncertainty-scaled fractional Kelly.
- Internal Cross-Genome Order Netting: crosses opposing intents across genomes internally
  before emitting net residual orders to the Rust OMS (0% fee on internal matches).
- Automated Perps Delta-Hedging: computes Coinbase/Kalshi BTC-perp hedge when Scaled/Full
  net binary delta exceeds risk caps.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal, Mapping, Sequence

import numpy as np

Tier = Literal["DISCOVER", "SHADOW", "CANARY", "SCALED", "FULL", "DEMOTED"]
WatchdogState = Literal["UNARMED", "HEALTHY", "WARN_THROTTLE_50", "KILL_DEMOTE_SHADOW"]

TIER_CAP_USD: dict[Tier, float] = {
    "DISCOVER": 0.0,
    "SHADOW": 0.0,
    "CANARY": 50.0,
    "SCALED": 500.0,
    "FULL": 2500.0,
    "DEMOTED": 0.0,
}

DEFAULT_E_PROMOTE = 20.0  # alpha = 0.05 anytime-valid e-value threshold
DEFAULT_DISCOUNT = 0.98   # non-stationary exponential discount per observation
# Audit H7 (2026-11-30). A binary contract held to settlement pays 0 or 100 cents, so one window's
# per-contract return has a standard deviation of tens of cents. The posterior variance may never be
# assumed below MIN_VAR_C2 (30 c standard deviation), and an arm needs MIN_OBS effective observations
# in the CURRENT market context before it receives any capital. Nothing unobserved is funded.
MIN_VAR_C2 = 900.0
MIN_OBS = 30.0


@dataclass(frozen=True)
class MarketContext:
    vol_regime: Literal["low", "normal", "high"] = "normal"
    liquidity_regime: Literal["thin", "normal", "deep"] = "normal"
    tte_regime: Literal["early", "mid", "final_60s"] = "mid"
    basis_regime: Literal["tight", "wide"] = "tight"

    def key(self) -> str:
        return f"{self.vol_regime}|{self.liquidity_regime}|{self.tte_regime}|{self.basis_regime}"


@dataclass
class GenomeLadderState:
    genome_id: str
    tier: Tier = "SHADOW"
    e_value: float = 1.0
    n_settled_windows: int = 0
    watchdog_state: WatchdogState = "UNARMED"
    owner_armed: bool = False
    posterior_uncertainty: float = 0.25  # from NPE/SBI posterior width in [0, 1]
    tier_entry_windows: int = 0  # n_settled_windows recorded when entering current tier
    # e-value of the results earned IN the current tier (reset to 1 on every tier change). Promotion out
    # of a live tier must be earned with that tier's own results, not with Shadow evidence (audit H7).
    tier_e_value: float = 1.0
    # True only when admit_shadow() accepted this genome's signed evidence bundle.
    admitted: bool = False


def evaluate_ladder_transition(
    st: GenomeLadderState,
    *,
    e_promote: float = DEFAULT_E_PROMOTE,
    min_shadow_windows: int = 100,
    min_canary_windows: int = 100,
    min_scaled_windows: int = 200,
) -> Tier:
    """Compute the next Capital Ladder tier under hard e-value, Watchdog, and per-tier window gates."""
    if st.watchdog_state == "KILL_DEMOTE_SHADOW":
        return "DEMOTED"

    if st.tier == "DISCOVER":
        return "SHADOW" if st.admitted else "DISCOVER"

    if st.tier == "DEMOTED":
        # Re-entry requires fresh Shadow proof (explicit reset by pipeline).
        return "DEMOTED"

    windows_in_tier = max(0, st.n_settled_windows - st.tier_entry_windows)

    if st.tier == "SHADOW":
        if (
            st.owner_armed
            and st.watchdog_state == "HEALTHY"
            and st.e_value >= e_promote
            and windows_in_tier >= min_shadow_windows
        ):
            return "CANARY"
        return "SHADOW"

    if st.tier == "CANARY":
        if not st.owner_armed:
            return "SHADOW"
        if (
            st.watchdog_state == "HEALTHY"
            and st.tier_e_value >= e_promote
            and windows_in_tier >= min_canary_windows
        ):
            return "SCALED"
        return "CANARY"

    if st.tier == "SCALED":
        if not st.owner_armed:
            return "SHADOW"
        if (
            st.watchdog_state == "HEALTHY"
            and st.tier_e_value >= e_promote
            and windows_in_tier >= min_scaled_windows
        ):
            return "FULL"
        return "SCALED"

    # FULL
    return "SHADOW" if not st.owner_armed else "FULL"


def apply_ladder_transition(
    st: GenomeLadderState,
    *,
    e_promote: float = DEFAULT_E_PROMOTE,
    min_shadow_windows: int = 100,
    min_canary_windows: int = 100,
    min_scaled_windows: int = 200,
) -> Tier:
    """Apply tier transition idempotently, recording ``tier_entry_windows`` on tier change."""
    nxt = evaluate_ladder_transition(
        st,
        e_promote=e_promote,
        min_shadow_windows=min_shadow_windows,
        min_canary_windows=min_canary_windows,
        min_scaled_windows=min_scaled_windows,
    )
    if nxt != st.tier:
        st.tier = nxt
        st.tier_e_value = 1.0
        st.tier_entry_windows = st.n_settled_windows
    return nxt


@dataclass
class _ArmPosterior:
    """Discounted Normal-Inverse-Gamma / Gaussian posterior for non-stationary returns."""

    n_eff: float = 1.0
    mean: float = 0.0
    m2: float = 1.0  # prior variance scale


@dataclass
class ContextualBanditAllocator:
    """Regime-aware Discounted Thompson Sampling allocator with uncertainty-scaled Kelly."""

    discount: float = DEFAULT_DISCOUNT
    kelly_fraction: float = 0.25
    seed: int = 20261129
    posteriors: dict[tuple[str, str], _ArmPosterior] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._rng = np.random.default_rng(self.seed)

    def observe(self, genome_id: str, ctx: MarketContext, net_return_c: float) -> None:
        if not math.isfinite(net_return_c):
            return
        key = (genome_id, ctx.key())
        arm = self.posteriors.get(key)
        if arm is None:
            arm = _ArmPosterior()
            self.posteriors[key] = arm
        # Exponentially discount past observations to adapt rapidly to regime shifts.
        n_prev = arm.n_eff * self.discount
        n_new = n_prev + 1.0
        delta = net_return_c - arm.mean
        mean_new = arm.mean + delta / n_new
        m2_new = arm.m2 * self.discount + delta * (net_return_c - mean_new)
        arm.n_eff = n_new
        arm.mean = mean_new
        arm.m2 = max(m2_new, 1e-4)

    def allocate_usd(
        self,
        genomes: Sequence[GenomeLadderState],
        ctx: MarketContext,
        total_budget_usd: float,
        *,
        deterministic: bool = False,
    ) -> dict[str, float]:
        """Compute live USD allocation per genome for the current market context."""
        if not math.isfinite(total_budget_usd) or total_budget_usd <= 0.0:
            return {g.genome_id: 0.0 for g in genomes}

        raw_scores: dict[str, float] = {}
        caps: dict[str, float] = {}
        ckey = ctx.key()

        for g in genomes:
            cap = TIER_CAP_USD[g.tier]
            if not g.owner_armed or g.watchdog_state in ("UNARMED", "KILL_DEMOTE_SHADOW") or cap <= 0.0:
                caps[g.genome_id] = 0.0
                raw_scores[g.genome_id] = 0.0
                continue
            if g.watchdog_state == "WARN_THROTTLE_50":
                cap *= 0.5
            caps[g.genome_id] = cap

            arm = self.posteriors.get((g.genome_id, ckey))
            if arm is None or arm.n_eff < MIN_OBS:
                # Unobserved, or too few observations in this context: no capital (audit H7).
                raw_scores[g.genome_id] = 0.0
                continue
            var = max(arm.m2 / max(arm.n_eff, 1.0), MIN_VAR_C2)
            se = math.sqrt(var / max(arm.n_eff, 1.0))
            sampled_edge = arm.mean if deterministic else float(self._rng.normal(arm.mean, se))

            if sampled_edge <= 0.0:
                raw_scores[g.genome_id] = 0.0
                continue

            # Uncertainty-scaled fractional Kelly in dimensionless return units (mu_f / var_f = 100 * mu_c / var_c).
            conf_scale = max(0.1, 1.0 - min(1.0, max(0.0, g.posterior_uncertainty)))
            mu_f = sampled_edge / 100.0
            var_f = var / 10_000.0
            kelly = self.kelly_fraction * (mu_f / var_f) * conf_scale
            raw_scores[g.genome_id] = min(cap, max(0.0, kelly * cap))

        total_desired = math.fsum(raw_scores.values())
        if total_desired <= 0.0:
            return {g.genome_id: 0.0 for g in genomes}
        scale = min(1.0, total_budget_usd / total_desired)
        return {gid: round(min(caps[gid], score * scale), 2) for gid, score in raw_scores.items()}


@dataclass(frozen=True)
class GenomeOrderIntent:
    genome_id: str
    market: str
    signed_qty: float  # +qty = BuyUp, -qty = SellUp
    limit_c: float


@dataclass(frozen=True)
class NettedMarketOrder:
    market: str
    net_signed_qty: float
    internal_matched_qty: float
    limit_c: float
    contributors: tuple[str, ...]


def net_order_intents(intents: Sequence[GenomeOrderIntent]) -> list[NettedMarketOrder]:
    """Internally net ONLY price-compatible (buy.limit_c >= sell.limit_c) opposing intents per market."""
    by_market: dict[str, list[GenomeOrderIntent]] = {}
    for intent in intents:
        if math.isfinite(intent.signed_qty) and abs(intent.signed_qty) > 1e-9:
            by_market.setdefault(intent.market, []).append(intent)

    out: list[NettedMarketOrder] = []
    for market, group in sorted(by_market.items()):
        # Sort bids highest-limit first, asks lowest-limit first, and cross greedily ONLY when buy >= sell.
        bids = [[i.limit_c, i.signed_qty] for i in group if i.signed_qty > 0.0]
        asks = [[i.limit_c, -i.signed_qty] for i in group if i.signed_qty < 0.0]
        bids.sort(key=lambda x: -x[0])
        asks.sort(key=lambda x: x[0])

        internal_matched = 0.0
        bi, ai = 0, 0
        while bi < len(bids) and ai < len(asks):
            if bids[bi][0] + 1e-9 < asks[ai][0]:
                break
            m = min(bids[bi][1], asks[ai][1])
            internal_matched += m
            bids[bi][1] -= m
            asks[ai][1] -= m
            if bids[bi][1] <= 1e-9:
                bi += 1
            if asks[ai][1] <= 1e-9:
                ai += 1

        rem_buy = math.fsum(q for _, q in bids if q > 1e-9)
        rem_sell = math.fsum(q for _, q in asks if q > 1e-9)
        net_qty = rem_buy - rem_sell
        if rem_buy > 1e-9 and rem_sell <= 1e-9:
            limit_c = min(px for px, q in bids if q > 1e-9)
        elif rem_sell > 1e-9 and rem_buy <= 1e-9:
            limit_c = max(px for px, q in asks if q > 1e-9)
        elif net_qty > 1e-9:
            limit_c = min(px for px, q in bids if q > 1e-9)
        elif net_qty < -1e-9:
            limit_c = max(px for px, q in asks if q > 1e-9)
        else:
            limit_c = math.fsum(i.limit_c for i in group) / len(group)
        out.append(
            NettedMarketOrder(
                market=market,
                net_signed_qty=round(net_qty, 6),
                internal_matched_qty=round(internal_matched, 6),
                limit_c=round(limit_c, 4),
                contributors=tuple(sorted({i.genome_id for i in group})),
            )
        )
    return out


def compute_perp_delta_hedge(
    tier: Tier,
    net_binary_delta_btc: float,
    existing_perp_btc: float,
    *,
    max_unhedged_delta_btc: float = 0.02,
    min_hedge_order_btc: float = 0.005,
) -> float:
    """Compute signed BTC perp hedge order size (Coinbase/Kalshi perps) for Scaled/Full tiers.

    Returns 0.0 for Shadow/Canary tiers (no perp hedging overhead below Scaled) or when
    net residual BTC delta is within ``max_unhedged_delta_btc``.
    """
    if tier not in ("SCALED", "FULL"):
        return 0.0
    if not math.isfinite(net_binary_delta_btc) or not math.isfinite(existing_perp_btc):
        return 0.0
    residual = net_binary_delta_btc + existing_perp_btc
    if abs(residual) <= max_unhedged_delta_btc:
        return 0.0
    target_hedge = -residual
    if abs(target_hedge) < min_hedge_order_btc:
        return 0.0
    return round(target_hedge, 6)
