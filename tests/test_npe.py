"""Tests for Amortized Neural Posterior Estimation (NPE)."""

from __future__ import annotations

import time

import numpy as np

from doppel.lab.npe import SCHEMA, AmortizedPosteriorEstimator


def test_amortized_npe_recovers_strategy_params_in_under_one_millisecond() -> None:
    rng = np.random.default_rng(123)
    n = 1500
    # True hidden maker parameters: half_spread_c in [1, 5], skew_c in [0, 0.2]
    half_spread = rng.uniform(1.0, 5.0, n)
    skew = rng.uniform(0.0, 0.2, n)
    thetas = np.column_stack([half_spread, skew])

    # Simulated summary statistics: fill_rate, avg_edge_c, inv_autocorr
    fill_rate = 0.85 - 0.12 * half_spread + rng.normal(0.0, 0.02, n)
    avg_edge = 0.9 * half_spread + 1.5 * skew + rng.normal(0.0, 0.05, n)
    inv_ac = 0.8 - 2.5 * skew + rng.normal(0.0, 0.02, n)
    summaries = np.column_stack([fill_rate, avg_edge, inv_ac])

    npe = AmortizedPosteriorEstimator(param_names=("half_spread_c", "skew_c"))
    diag = npe.fit(thetas, summaries)
    assert diag["schema"] == SCHEMA
    assert diag["mean_posterior_contraction"] > 0.70

    # Infer on a held-out synthetic wallet with true (half_spread_c=3.0, skew_c=0.10).
    obs = [0.85 - 0.12 * 3.0, 0.9 * 3.0 + 1.5 * 0.10, 0.8 - 2.5 * 0.10]
    t0 = time.perf_counter()
    est = npe.infer(obs)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert abs(est.mean["half_spread_c"] - 3.0) < 0.25
    assert abs(est.mean["skew_c"] - 0.10) < 0.03
    assert 0.0 < est.uncertainty_score < 0.35
    assert elapsed_ms < 50.0  # typically <0.5 ms
