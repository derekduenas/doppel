"""Tests for Marginal EV-vs-Size Capacity Curve Estimator."""

from __future__ import annotations

import numpy as np

from doppel.lab.capacity import fit_capacity_curve


def test_capacity_curve_recovers_optimal_size_q_star() -> None:
    rng = np.random.default_rng(9)
    # True curve: total_net_c(q) = 3.0 * q - 0.20 * q^1.5
    # Exact analytic optimum: q_star = (2 * 3.0 / (3 * 0.20))^2 = 100.0, q_max = 225.0.
    qtys = np.linspace(10.0, 220.0, 60)
    nets = 3.0 * qtys - 0.20 * (qtys ** 1.5) + rng.normal(0.0, 2.0, len(qtys))

    est = fit_capacity_curve("btc_5m_pmus", qtys.tolist(), nets.tolist(), max_cap_qty=500.0)
    assert est.status == "READY"
    assert 85.0 <= est.q_star <= 115.0
    assert 200.0 <= est.q_max <= 250.0
    assert est.expected_net_c_at_q_star > 80.0


def test_capacity_curve_rejects_constant_size_observations() -> None:
    est = fit_capacity_curve("btc_5m_pmus", [10.0] * 10, [25.0] * 10, max_cap_qty=500.0)
    assert est.status == "INSUFFICIENT_SIZE_VARIATION"
    assert est.q_star == 0.0
    assert est.q_max == 0.0
