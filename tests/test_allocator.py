"""Tests for Capital Ladder, Contextual Bandit Allocator, Netting & Perps Delta-Hedging."""

from __future__ import annotations

from doppel.strategy.allocator import (
    MIN_OBS,
    apply_ladder_transition,
    ContextualBanditAllocator,
    GenomeLadderState,
    GenomeOrderIntent,
    MarketContext,
    compute_perp_delta_hedge,
    evaluate_ladder_transition,
    net_order_intents,
)


def test_capital_ladder_requires_owner_arm_and_demotes_on_watchdog_kill() -> None:
    st = GenomeLadderState(
        genome_id="g1",
        tier="SHADOW",
        admitted=True,
        e_value=25.0,
        n_settled_windows=120,
        watchdog_state="HEALTHY",
        owner_armed=False,
    )
    # Cannot cross Shadow -> Canary without explicit owner cryptographic arming.
    assert evaluate_ladder_transition(st) == "SHADOW"

    st.owner_armed = True
    assert evaluate_ladder_transition(st) == "CANARY"

    st.tier = "CANARY"
    st.watchdog_state = "KILL_DEMOTE_SHADOW"
    assert evaluate_ladder_transition(st) == "DEMOTED"


def test_contextual_bandit_adapts_to_regime_and_respects_throttle_and_budget() -> None:
    alloc = ContextualBanditAllocator(discount=0.99, kelly_fraction=0.25, seed=1)
    ctx_vol = MarketContext(vol_regime="high", tte_regime="final_60s")
    ctx_calm = MarketContext(vol_regime="low", tte_regime="mid")

    for _ in range(80):  # >= MIN_OBS effective observations per arm (discount 0.95 caps n_eff at 20 -> use 0.99)
        alloc.observe("g_fast", ctx_vol, 3.0)
        alloc.observe("g_slow", ctx_vol, -1.0)
        alloc.observe("g_slow", ctx_calm, 2.5)

    g_fast = GenomeLadderState("g_fast", tier="SCALED", watchdog_state="HEALTHY", owner_armed=True, posterior_uncertainty=0.1)
    g_slow = GenomeLadderState("g_slow", tier="SCALED", watchdog_state="WARN_THROTTLE_50", owner_armed=True, posterior_uncertainty=0.1)
    g_unarmed = GenomeLadderState("g_unarmed", tier="FULL", watchdog_state="HEALTHY", owner_armed=False)

    high_vol_usd = alloc.allocate_usd([g_fast, g_slow, g_unarmed], ctx_vol, total_budget_usd=400.0, deterministic=True)
    assert high_vol_usd["g_fast"] > 0.0
    assert high_vol_usd["g_slow"] == 0.0  # negative edge in high_vol
    assert high_vol_usd["g_unarmed"] == 0.0  # never allocates to unarmed genome
    assert sum(high_vol_usd.values()) <= 400.0

    calm_usd = alloc.allocate_usd([g_fast, g_slow], ctx_calm, total_budget_usd=1000.0, deterministic=True)
    assert calm_usd["g_slow"] <= 250.0  # WARN_THROTTLE_50 halves SCALED cap (500 -> 250)


def test_internal_cross_genome_netting_eliminates_opposing_external_flow() -> None:
    netted = net_order_intents(
        [
            GenomeOrderIntent("g1", "btc-5m-100", signed_qty=30.0, limit_c=52.0),
            GenomeOrderIntent("g2", "btc-5m-100", signed_qty=-20.0, limit_c=51.0),
            GenomeOrderIntent("g3", "btc-5m-100", signed_qty=-10.0, limit_c=51.0),
        ]
    )
    assert len(netted) == 1
    assert netted[0].net_signed_qty == 0.0
    assert netted[0].internal_matched_qty == 30.0
    assert netted[0].contributors == ("g1", "g2", "g3")


def test_perp_delta_hedge_activates_only_above_canary_and_cap() -> None:
    assert compute_perp_delta_hedge("CANARY", 0.10, 0.0) == 0.0
    assert compute_perp_delta_hedge("SCALED", 0.01, 0.0, max_unhedged_delta_btc=0.02) == 0.0
    assert compute_perp_delta_hedge("SCALED", 0.05, -0.01, max_unhedged_delta_btc=0.02) == -0.04
    assert compute_perp_delta_hedge("FULL", -0.08, 0.0, max_unhedged_delta_btc=0.02) == 0.08


def test_ladder_idempotency_and_price_compatible_netting() -> None:
    from doppel.strategy.allocator import apply_ladder_transition

    # Repeating the same 200-window receipt must advance at most ONE tier (SHADOW -> CANARY), never to FULL!
    st = GenomeLadderState("g1", tier="SHADOW", e_value=100.0, n_settled_windows=200, watchdog_state="HEALTHY", owner_armed=True)
    assert apply_ladder_transition(st) == "CANARY"
    assert apply_ladder_transition(st) == "CANARY"
    assert apply_ladder_transition(st) == "CANARY"

    # A 40c buyer and a 60c seller must NEVER internally cross at 50c!
    non_cross = net_order_intents(
        [
            GenomeOrderIntent("b1", "btc-5m-100", signed_qty=10.0, limit_c=40.0),
            GenomeOrderIntent("s1", "btc-5m-100", signed_qty=-10.0, limit_c=60.0),
        ]
    )
    assert non_cross[0].internal_matched_qty == 0.0


def test_h7_unobserved_genome_or_context_gets_nothing() -> None:
    alloc = ContextualBanditAllocator(discount=0.99)
    full = GenomeLadderState("new", tier="FULL", watchdog_state="HEALTHY", owner_armed=True)
    assert alloc.allocate_usd([full], MarketContext(), 10_000.0, deterministic=True) == {"new": 0.0}
    for _ in range(3):
        alloc.observe("new", MarketContext(), 0.05)
    assert alloc.allocate_usd([full], MarketContext(), 10_000.0, deterministic=True) == {"new": 0.0}
    for _ in range(200):
        alloc.observe("new", MarketContext(), 0.05)
    assert alloc.posteriors[("new", MarketContext().key())].n_eff >= MIN_OBS
    unseen = MarketContext(vol_regime="high", liquidity_regime="thin", tte_regime="final_60s", basis_regime="wide")
    assert alloc.allocate_usd([full], unseen, 10_000.0, deterministic=True) == {"new": 0.0}


def test_h7_tiny_edge_with_binary_variance_is_sized_small() -> None:
    alloc = ContextualBanditAllocator(discount=0.99)
    for _ in range(300):
        alloc.observe("g", MarketContext(), 0.05)
    full = GenomeLadderState("g", tier="FULL", watchdog_state="HEALTHY", owner_armed=True, posterior_uncertainty=0.25)
    usd = alloc.allocate_usd([full], MarketContext(), 10_000.0, deterministic=True)["g"]
    assert 0.0 < usd < 25.0, usd   # was the full $2,500 cap before the variance floor


def test_h7_live_tiers_must_reearn_their_e_value_and_shadow_needs_admission() -> None:
    st = GenomeLadderState("g", tier="DISCOVER", e_value=100.0, n_settled_windows=0, watchdog_state="HEALTHY", owner_armed=True)
    assert apply_ladder_transition(st) == "DISCOVER"            # not admitted
    st.admitted = True
    assert apply_ladder_transition(st) == "SHADOW"
    st.n_settled_windows = 100
    assert apply_ladder_transition(st) == "CANARY"
    st.n_settled_windows = 400                                    # many windows, but no live e-value yet
    assert apply_ladder_transition(st) == "CANARY"
    st.tier_e_value = 25.0
    assert apply_ladder_transition(st) == "SCALED" and st.tier_e_value == 1.0
