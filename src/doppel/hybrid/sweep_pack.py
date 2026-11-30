"""Hypothesis pack of three hybrid genomes (GenomeV2): sweep-and-reload, BRTI endgame, flow fade + ratchet.

STATUS: hypotheses only. The constants were typed in by hand from a cohort-triage table; nothing here was
fitted, preregistered or tested, and the reconstruction pipeline for real wallets has not passed the
Layer 5 exam. These genomes carry ``evidence["hypothesis_only"] = True``: they must not be paper-traded, sealed or
described as calibrated until a preregistration covers them (audit H8, M10). Renamed from
``predatory_pack`` with neutral names.
"""

from __future__ import annotations

from dataclasses import replace

from ..strategy.genome import Condition, Costs, Exit, KillRule, Risk, Source, TakerRule, Universe
from .genome_v2 import FairModelV2, GenomeV2, MakerRuleV2, validate_v2

# Actual rebated PM US API taker fee coefficient (vs legacy 0.095 unrebated retail cap).
PMUS_REBATED_TAKER_FEE_COEF = 0.02085

# Wallets named in evidence/2026-11-28-cohort-triage (ranks 3, 4, 5, 7). Typed by hand, not fitted.
TRIAGE_WALLETS: tuple[str, ...] = (
    "0xc53375ff94e96100f2b30a4b5775db35218d69a9",  # #3: t10=9.14, Vol #3, 48% taker
    "0xa43e8d963111c38bccfdcec8c82bd15cb7066936",  # #4: t10=8.75, +1.31c, 67% taker
    "0x129246beaac356e104c397f0985c11b7469be5a6",  # #5: t10=8.54, +1.45c, 67% taker
    "0xeebde7a0e019a63e6b476eb425505b7b3e6eba30",  # #7: t10=6.77, Vol #1, 85% taker
)


def build_sweep_genome_pack(meta_probability_sha256: str) -> list[GenomeV2]:
    """Construct the three hypothesis GenomeV2 genomes (``evidence["hypothesis_only"] = True``).

    Requires a valid 64-hex SHA-256 of a sealed ``ShadowProbability`` v2 artifact
    so Meta-Oracle bindings are cryptographically pinned.
    """
    rebated_costs = Costs(
        taker_fee_coef=PMUS_REBATED_TAKER_FEE_COEF,
        maker_fee_coef=0.0,
        fee_rounding="pmus_cent_half_even",
    )
    meta_fair = FairModelV2(
        name="meta-oracle-v2",
        vol_window_s=300,
        note="sealed meta-oracle-v2 + Kalshi/perp fusion spine",
        probability_sha256=meta_probability_sha256,
        w_meta=1.0,
        w_kalshi=0.35,
        w_perp=0.15,
    )
    brti_fair = FairModelV2(
        name="fair-v1",
        vol_window_s=180,
        note="deterministic final-40s BRTI accrued-average endgame spine",
    )
    source = Source(
        kind="compose",
        wallets=TRIAGE_WALLETS,
        mechanism="sweep_hybrid_hypothesis",
    )

    # 1. Hybrid Sweep-and-Reload (Meta-Oracle v2 + 0% maker reload + Liquidity Rewards).
    sweep_reload = GenomeV2(
        name="hyp-sweep-reload-meta",
        universe=Universe(
            venue="pmus",
            assets=("btc", "eth", "sol"),
            horizons=("5m", "15m"),
            tau_min_s=5,
            tte_min_s=8,
        ),
        mode="hybrid",
        source=source,
        fair=meta_fair,
        taker=(
            TakerRule(
                side="up",
                when=(
                    Condition(feature="edge_buy_up_c", op=">=", value=1.25),
                    Condition(feature="tte_s", op=">=", value=8.0),
                    Condition(feature="depth_top_up", op=">=", value=10.0),
                ),
                size=25.0,
                limit_slippage_c=1.0,
                cooldown_s=2,
                max_entries_per_window=6,
            ),
            TakerRule(
                side="down",
                when=(
                    Condition(feature="edge_buy_down_c", op=">=", value=1.25),
                    Condition(feature="tte_s", op=">=", value=8.0),
                    Condition(feature="depth_top_down", op=">=", value=10.0),
                ),
                size=25.0,
                limit_slippage_c=1.0,
                cooldown_s=2,
                max_entries_per_window=6,
            ),
        ),
        maker=MakerRuleV2(
            quote_ref="meta_oracle",
            half_spread_c=1.25,
            size=25.0,
            sides="both",
            skew_c_per_contract=0.05,
            requote_threshold_c=0.5,
            max_quote_age_s=15,
            min_edge_vs_fair_c=0.5,
            spread_mode="logit",
            liquidity_reward_optimize=True,
            cancel_on_toxic_lead_c=1.25,
        ),
        exit=Exit(hold_to_settlement=True),
        risk=Risk(
            max_inventory=150.0,
            max_notional_per_window=125.0,
            max_loss_per_day=250.0,
            max_open_windows=6,
        ),
        costs=rebated_costs,
        kill=KillRule(min_windows=50, max_drawdown_usd=250.0),
        evidence={"cohort_triage_ranks": [3, 4, 5, 7], "taker_fee_coef": PMUS_REBATED_TAKER_FEE_COEF},
        notes="Hybrid IOC sweep + 0% maker reload + Liquidity Rewards optimizer",
    )

    # 2. Final-40s Deterministic BRTI Endgame Lock (3x size when >=20/60 BRTI samples accrued).
    endgame_lock = GenomeV2(
        name="hyp-endgame-brti-3x",
        universe=Universe(
            venue="pmus",
            assets=("btc", "eth", "sol"),
            horizons=("5m", "15m"),
            tau_min_s=240,
            tte_min_s=4,
        ),
        mode="taker",
        source=source,
        fair=brti_fair,
        taker=(
            TakerRule(
                side="up",
                when=(
                    Condition(feature="tte_s", op="between", value=4.0, value_hi=40.0),
                    Condition(feature="edge_buy_up_c", op=">=", value=1.50),
                    Condition(feature="fair_up", op=">=", value=0.65),
                ),
                size=75.0,
                limit_slippage_c=1.0,
                cooldown_s=3,
                max_entries_per_window=4,
            ),
            TakerRule(
                side="down",
                when=(
                    Condition(feature="tte_s", op="between", value=4.0, value_hi=40.0),
                    Condition(feature="edge_buy_down_c", op=">=", value=1.50),
                    Condition(feature="fair_up", op="<=", value=0.35),
                ),
                size=75.0,
                limit_slippage_c=1.0,
                cooldown_s=3,
                max_entries_per_window=4,
            ),
        ),
        maker=None,
        exit=Exit(hold_to_settlement=True),
        risk=Risk(
            max_inventory=250.0,
            max_notional_per_window=200.0,
            max_loss_per_day=300.0,
            max_open_windows=6,
        ),
        costs=rebated_costs,
        kill=KillRule(min_windows=50, max_drawdown_usd=300.0),
        evidence={"endgame_window_s": 40, "size_multiplier": 3.0},
        notes="Final-40s deterministic BRTI accrued-average sniper scaling 3x",
    )

    # 3. Donor Radar Counter-Sweep + Complete-Set $1.00 Ratchet.
    donor_ratchet = GenomeV2(
        name="hyp-flow-fade-ratchet",
        universe=Universe(
            venue="pmus",
            assets=("btc", "eth", "sol"),
            horizons=("5m", "15m"),
            tau_min_s=10,
            tte_min_s=12,
        ),
        mode="hybrid",
        source=source,
        fair=meta_fair,
        taker=(
            TakerRule(
                side="up",
                when=(
                    Condition(feature="edge_buy_up_c", op=">=", value=1.50),
                    Condition(feature="spread_c", op=">=", value=2.0),
                ),
                size=35.0,
                limit_slippage_c=1.0,
                cooldown_s=3,
                max_entries_per_window=5,
            ),
            TakerRule(
                side="down",
                when=(
                    Condition(feature="edge_buy_down_c", op=">=", value=1.50),
                    Condition(feature="spread_c", op=">=", value=2.0),
                ),
                size=35.0,
                limit_slippage_c=1.0,
                cooldown_s=3,
                max_entries_per_window=5,
            ),
        ),
        maker=MakerRuleV2(
            quote_ref="meta_oracle",
            half_spread_c=1.0,
            size=30.0,
            sides="both",
            skew_c_per_contract=0.08,
            requote_threshold_c=0.5,
            max_quote_age_s=12,
            min_edge_vs_fair_c=0.4,
            spread_mode="logit",
            liquidity_reward_optimize=True,
            cancel_on_toxic_lead_c=1.0,
        ),
        exit=Exit(hold_to_settlement=True),
        risk=Risk(
            max_inventory=200.0,
            max_notional_per_window=160.0,
            max_loss_per_day=250.0,
            max_open_windows=6,
        ),
        costs=rebated_costs,
        kill=KillRule(min_windows=50, max_drawdown_usd=250.0),
        evidence={"donor_qualifying_cohort_v2": 564, "ratchet_target_c": 100.0},
        notes="Fades Donor Radar dislocations and ratchets opposite side to lock $1.00 complete sets",
    )

    pack = [replace(g, evidence={**g.evidence, "hypothesis_only": True}) for g in (sweep_reload, endgame_lock, donor_ratchet)]
    for g in pack:
        errs = validate_v2(g)
        if errs:
            raise ValueError(f"hypothesis genome {g.name} failed validation: {errs}")
    return pack
