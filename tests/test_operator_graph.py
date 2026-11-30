"""Tests for Layer 0-1 Operator-Graph Sybil Clustering and Donor Radar."""

from __future__ import annotations

import numpy as np

from doppel.lab.operator_graph import (
    SCHEMA_DONOR,
    SCHEMA_GRAPH,
    FundingTransfer,
    OrderFingerprint,
    TradeStamp,
    WindowMarkout,
    build_donor_radar,
    cluster_operators,
    rate_winsorized_newey_west_t,
)


def _stamps(wallet, offsets_ns, base=300_000_000_000):
    return [TradeStamp(wallet=wallet, window=f"btc-5m-{i}", ts_ns=base * (i + 1) + off) for i, off in enumerate(offsets_ns)]


def test_strong_links_merge_alone_weak_links_need_two_kinds_and_hubs_never_link() -> None:
    hub = "0xEXCHANGE_HOT_WALLET"
    w1, w2, w3, w4, w5 = "0xAAA1", "0xAAA2", "0xBBB1", "0xCCC1", "0xDDD1"
    rng = np.random.default_rng(5)
    offs = [int(x) for x in rng.integers(0, 200_000_000_000, 6)]     # w4/w5: synchronized at varying times
    ladder = (5.0, 10.0, 25.0)
    graph = cluster_operators(
        [w1, w2, w3, w4, w5],
        funding_transfers=[
            FundingTransfer(src="0xFUNDER_PRIVATE", dst=w1, amount_usd=500.0, ts_ns=1_000),
            FundingTransfer(src="0xFUNDER_PRIVATE", dst=w2, amount_usd=500.0, ts_ns=2_000),
            FundingTransfer(src=hub, dst=w1, amount_usd=1000.0, ts_ns=3_000),
            FundingTransfer(src=hub, dst=w4, amount_usd=1000.0, ts_ns=4_000),
        ],
        fingerprints=[
            OrderFingerprint(maker=w2, signer="0xSIGNER_BOT"),
            OrderFingerprint(maker=w3, signer="0xSIGNER_BOT"),
            OrderFingerprint(maker=w4, signer="0xS4", fee_rate_bps=0, signature_type=1, size_ladder=ladder),
            OrderFingerprint(maker=w5, signer="0xS5", fee_rate_bps=0, signature_type=1, size_ladder=ladder),
        ],
        trade_stamps=_stamps(w4, offs, base=300_000_000_000) + _stamps(w5, [o + 250_000_000 for o in offs], base=300_000_000_000),
        exclude_hubs=[hub],
    )
    op = graph["wallet_to_operator"]
    assert op["0xaaa2"] == op["0xbbb1"]                 # shared signer: strong, merges alone
    assert op["0xaaa1"] != op["0xaaa2"]                 # shared funder alone: weak, no merge
    assert op["0xccc1"] == op["0xddd1"]                 # sync timing + matching size ladder: two weak kinds
    assert op["0xaaa1"] != op["0xccc1"]                 # a common exchange hub links nothing
    assert graph["n_clusters"] == 3


def test_sync_timing_alone_does_not_merge() -> None:
    rng = np.random.default_rng(6)
    offs = [int(x) for x in rng.integers(0, 200_000_000_000, 6)]
    g = cluster_operators(["0xA", "0xB"], trade_stamps=_stamps("0xA", offs, 300_000_000_000) + _stamps("0xB", offs, 300_000_000_000))
    assert g["n_clusters"] == 2 and any(e["kind"] == "sync_timing" for e in g["edges"])


def test_bots_that_both_trade_at_every_window_open_are_not_synchronized() -> None:
    # Same schedule, independent operators: both trade within a second of every window's open.
    g = cluster_operators(["0xA", "0xB"], trade_stamps=_stamps("0xA", [0] * 8) + _stamps("0xB", [400_000_000] * 8))
    assert not any(e["kind"] == "sync_timing" for e in g["edges"])


def test_rate_winsorization_prevents_single_whale_window_from_flattering_donor_t() -> None:
    # 40 windows: 37 slightly positive (+0.2c, qty=10), 3 huge-loss windows (-20c, qty=1000).
    # Rate-winsorizing the 3 lowest rates clips them to +0.2c -> mean stays positive (NOT a donor!).
    rows = [(i * 300, f"w-{i}", 10.0, 0.2) for i in range(37)] + [
        ((37 + j) * 300, f"w-{37 + j}", 1000.0, -20.0) for j in range(3)
    ]
    mu, t, n = rate_winsorized_newey_west_t(rows, winsor_k=3, tail="lower")
    assert n == 40
    assert mu is not None and mu > 0.0
    assert t is None or t > 0.0


def test_build_donor_radar_detects_persistent_donor_cluster_and_excludes_sharp_or_one_half() -> None:
    rng = np.random.default_rng(42)
    graph = cluster_operators(
        ["0xDONOR_A", "0xDONOR_B", "0xSHARP", "0xONEHALF"],
        funding_transfers=[
            FundingTransfer(src="0xDONOR_A", dst="0xDONOR_B", amount_usd=200.0, ts_ns=100),
        ],
    )
    markouts: list[WindowMarkout] = []
    # Split persistent donor across 2 wallets (30 windows each = 60 combined windows).
    for i in range(60):
        wallet = "0xDONOR_A" if i % 2 == 0 else "0xDONOR_B"
        noise = float(rng.normal(0.0, 0.4))
        markouts.append(
            WindowMarkout(
                wallet=wallet,
                window=f"btc-5m-{i}",
                window_start_s=1_700_000_000 + i * 300,
                qty=50.0,
                markout_2s_c=-2.0 + noise,
                markout_10s_c=-2.5 + noise,
                markout_60s_c=-3.0 + noise,
            )
        )
    # Sharp winner (positive markout).
    for i in range(60):
        noise = float(rng.normal(0.0, 0.4))
        markouts.append(
            WindowMarkout(
                wallet="0xSHARP",
                window=f"btc-5m-{i}",
                window_start_s=1_700_000_000 + i * 300,
                qty=50.0,
                markout_2s_c=1.8 + noise,
                markout_10s_c=2.2 + noise,
            )
        )
    # One-half loser (negative first half, positive second half -> must be excluded).
    for i in range(60):
        base = -3.0 if i < 30 else 0.5
        markouts.append(
            WindowMarkout(
                wallet="0xONEHALF",
                window=f"btc-5m-{i}",
                window_start_s=1_700_000_000 + i * 300,
                qty=50.0,
                markout_2s_c=base,
                markout_10s_c=base,
            )
        )

    radar = build_donor_radar(markouts, operator_graph=graph, min_windows=50, t_threshold=-2.5)
    assert radar["schema"] == SCHEMA_DONOR
    assert radar["n_donors"] == 1
    assert radar["donor_addresses"] == ["0xdonor_a", "0xdonor_b"]
    assert radar["donors"][0]["t_2s"] <= -2.5
    assert radar["donors"][0]["t_10s"] <= -2.5
