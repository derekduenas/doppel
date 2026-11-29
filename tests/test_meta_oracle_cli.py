"""End-to-end test for Cohort -> Operator-Graph -> Donor Radar -> Meta-Oracle v2 CLI."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import orjson

from doppel.lab.meta_oracle_cli import main as cli_main
from doppel.strategy.genome import Genome, MakerRule, Source, Universe
from doppel.strategy.shadow_probability import SCHEMA_V2, load_probability


def test_meta_oracle_cli_emits_verified_probability_v2_and_donor_radar(tmp_path: Path) -> None:
    rng = np.random.default_rng(11)
    n = 300
    s1 = rng.normal(0.0, 1.0, n)
    s2 = rng.normal(0.0, 1.0, n)
    true_p = 1.0 / (1.0 + np.exp(-(0.85 * s1 + 0.65 * s2)))
    y = (rng.uniform(0.0, 1.0, n) < true_p).astype(int).tolist()
    base = [0.5] * n

    markouts = [
        {
            "wallet": "0xDONOR_1" if i % 2 == 0 else "0xDONOR_2",
            "window": f"btc-5m-{i}",
            "window_start_s": 1_700_000_000 + i * 300,
            "qty": 50.0,
            "markout_2s_c": -2.2 + float(rng.normal(0.0, 0.3)),
            "markout_10s_c": -2.8 + float(rng.normal(0.0, 0.3)),
        }
        for i in range(60)
    ]

    bundle = {
        "wallets": ["0xDONOR_1", "0xDONOR_2", "0xWHALE_1", "0xWHALE_2"],
        "funding_transfers": [
            {"src": "0xDONOR_1", "dst": "0xDONOR_2", "amount_usd": 300.0, "ts_ns": 100}
        ],
        "window_markouts": markouts,
        "wallet_only_trades": [{"regime": "whipsaw", "net_markout_c": -1.2}] * 12,
        "operator_models": [
            {
                "operator_id": "op_whale_1",
                "intercept": 0.0,
                "weights": {"brti_move_5s": 0.4, "tau_s": -0.001},
                "oos_probs": (1.0 / (1.0 + np.exp(-0.85 * s1))).tolist(),
                "oos_outcomes": y,
                "baseline_probs": base,
            },
            {
                "operator_id": "op_whale_2",
                "intercept": 0.02,
                "weights": {"spread_c": -0.15, "tte_s": 0.001},
                "oos_probs": (1.0 / (1.0 + np.exp(-0.65 * s2))).tolist(),
                "oos_outcomes": y,
                "baseline_probs": base,
            },
        ],
    }

    genome = Genome(
        name="cli-meta-test",
        universe=Universe(venue="pmus"),
        mode="maker",
        source=Source(kind="manual"),
        maker=MakerRule(),
    )
    in_path = tmp_path / "cohort_bundle.json"
    in_path.write_bytes(orjson.dumps(bundle))
    out_dir = tmp_path / "out"

    rc = cli_main(
        [
            "--input",
            str(in_path),
            "--out",
            str(out_dir),
            "--genome-id",
            genome.id,
            "--fit-end-ns",
            "1700000000000000000",
            "--offset-s",
            "120",
        ]
    )
    assert rc == 0

    manifest = orjson.loads((out_dir / "manifest.json").read_bytes())
    assert manifest["n_clusters"] == 3  # 2 donors merged + 2 whales
    assert manifest["n_donors"] == 1
    assert manifest["meta_oracle_status"] == "READY"
    prob_sha = manifest["probability_sha256"]
    assert prob_sha is not None

    # Verify load_probability loads the exact emitted probability.json with zero errors.
    loaded = load_probability(
        out_dir / "probability.json",
        prob_sha,
        genome,
        before_ns=1_700_000_100_000_000_000,
    )
    assert loaded.schema == SCHEMA_V2
    assert loaded.offset_s == 120
    p = loaded.predict_at({"brti_move_5s": 1.0, "spread_c": 2.0}, 120.5, 179.5)
    assert p is not None and 0.0 < p < 1.0
