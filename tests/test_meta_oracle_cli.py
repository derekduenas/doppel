"""End-to-end test for Cohort -> Operator-Graph -> Donor Radar -> Meta-Oracle v2 CLI."""

from __future__ import annotations

from pathlib import Path

import pytest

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
                "oos_ts_ns": [1_600_000_000_000_000_000 + i for i in range(len(y))],
            },
            {
                "operator_id": "op_whale_2",
                "intercept": 0.02,
                "weights": {"spread_c": -0.15, "tte_s": 0.001},
                "oos_probs": (1.0 / (1.0 + np.exp(-0.65 * s2))).tolist(),
                "oos_outcomes": y,
                "baseline_probs": base,
                "oos_ts_ns": [1_600_000_000_000_000_000 + i for i in range(len(y))],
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
            "1700100000000000000",   # after the last markout window (1_700_017_700 s), as the CLI now checks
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
        before_ns=1_700_200_000_000_000_000,   # replay starts after the fit cutoff
    )
    assert loaded.schema == SCHEMA_V2
    assert loaded.offset_s == 120
    p = loaded.predict_at({"brti_move_5s": 1.0, "spread_c": 2.0}, 120.5, 179.5)
    assert p is not None and 0.0 < p < 1.0


def _tiny_bundle(ts_ns):
    rng = np.random.default_rng(3)
    y = rng.integers(0, 2, 40).tolist()
    p = [0.8 if v else 0.2 for v in y]
    return {"wallets": [], "operator_models": [{"operator_id": "op_x", "intercept": 0.1, "weights": {"fair_up": 1.0},
            "oos_probs": p, "oos_outcomes": y, "baseline_probs": [0.5] * 40, "oos_ts_ns": ts_ns(40)}]}


def test_h8_rows_after_the_claimed_cutoff_are_refused(tmp_path: Path) -> None:
    from doppel.lab.meta_oracle_cli import run_meta_oracle_pipeline
    future = _tiny_bundle(lambda n: [1_900_000_000 * 10**9 + i for i in range(n)])
    with pytest.raises(ValueError, match="after fit_end_ns"):
        run_meta_oracle_pipeline(future, tmp_path / "o", genome_id="ab" * 32, fit_end_ns=1)
    missing = _tiny_bundle(lambda n: [])
    with pytest.raises(ValueError, match="oos_ts_ns"):
        run_meta_oracle_pipeline(missing, tmp_path / "o", genome_id="ab" * 32, fit_end_ns=2 * 10**18)


def test_h8_fit_hash_is_the_training_input_hash(tmp_path: Path) -> None:
    import hashlib
    from doppel.lab.meta_oracle_cli import _canonical_json, run_meta_oracle_pipeline
    b = _tiny_bundle(lambda n: [10**18 + i for i in range(n)])
    man = run_meta_oracle_pipeline(b, tmp_path / "o", genome_id="ab" * 32, fit_end_ns=2 * 10**18)
    doc = orjson.loads((tmp_path / "o" / "probability.json").read_bytes())
    assert doc["fit_sha256"] == man["fit_input_sha256"] == hashlib.sha256(_canonical_json(b)).hexdigest()
    assert doc["fit_sha256"] != man["files"]["meta_oracle.json"]
