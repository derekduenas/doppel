"""Marginal EV-vs-Size Capacity Curve Estimator for Thin Binary Order Books.

Estimates the concave square-root market-impact curve from Shadow / Canary journals:
    E[total_net_c(q)] = alpha * q - beta * q^(3/2)
where ``alpha`` is zero-impact edge per contract (cents) and ``beta >= 0`` is the
square-root impact / adverse-selection drag coefficient. Solves analytically for:
- ``q_star``: profit-maximizing order size per window ``(2 * alpha / (3 * beta))^2``
- ``q_max`` : break-even capacity ceiling ``(alpha / beta)^2``
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

import numpy as np

SCHEMA = "doppel.capacity-curve/v1"


@dataclass(frozen=True)
class CapacityEstimate:
    market_family: str
    n_obs: int
    alpha_edge_c: float
    beta_impact_c: float
    q_star: float
    q_max: float
    expected_net_c_at_q_star: float
    status: str


def fit_capacity_curve(
    market_family: str,
    qtys: Sequence[float],
    total_net_cs: Sequence[float],
    *,
    max_cap_qty: float = 500.0,
    min_obs: int = 10,
    min_unique_sizes: int = 3,
) -> CapacityEstimate:
    """Fit concave impact curve ``total_net_c(q) = alpha * q - beta * q^1.5`` via OLS."""
    pairs = [
        (float(q), float(net))
        for q, net in zip(qtys, total_net_cs, strict=True)
        if math.isfinite(q) and q > 0.0 and math.isfinite(net)
    ]
    n = len(pairs)
    if n < min_obs:
        return CapacityEstimate(
            market_family=market_family,
            n_obs=n,
            alpha_edge_c=0.0,
            beta_impact_c=0.0,
            q_star=0.0,
            q_max=0.0,
            expected_net_c_at_q_star=0.0,
            status="INSUFFICIENT_DATA",
        )

    q_arr = np.array([p[0] for p in pairs], dtype=float)
    y_arr = np.array([p[1] for p in pairs], dtype=float)
    sq = np.sqrt(q_arr)
    unique_sizes = len({round(float(q), 6) for q in q_arr})
    if unique_sizes < min_unique_sizes or float(np.std(sq)) <= 1e-6:
        return CapacityEstimate(
            market_family=market_family,
            n_obs=n,
            alpha_edge_c=round(float(np.mean(y_arr / q_arr)), 6),
            beta_impact_c=0.0,
            q_star=0.0,
            q_max=0.0,
            expected_net_c_at_q_star=0.0,
            status="INSUFFICIENT_SIZE_VARIATION",
        )

    # Fit per-contract edge rate: y / q = alpha - beta * sqrt(q)
    rate = y_arr / q_arr
    X = np.column_stack([np.ones(n, dtype=float), -sq])
    coef, *_ = np.linalg.lstsq(X, rate, rcond=None)
    if float(coef[1]) < 0.0:
        # Refit intercept-only model when unconstrained slope is negative (zero measurable impact).
        alpha = float(np.mean(rate))
        beta = 0.0
    else:
        alpha = float(coef[0])
        beta = float(coef[1])

    if alpha <= 0.0:
        return CapacityEstimate(
            market_family=market_family,
            n_obs=n,
            alpha_edge_c=round(alpha, 6),
            beta_impact_c=round(beta, 6),
            q_star=0.0,
            q_max=0.0,
            expected_net_c_at_q_star=0.0,
            status="NEGATIVE_EDGE",
        )

    if beta <= 1e-9:
        # Cap unconstrained extrapolation to 2x max observed size (never blindly jump to max_cap_qty).
        cap_obs = min(float(max_cap_qty), 2.0 * float(np.max(q_arr)))
        q_star = cap_obs
        q_max = cap_obs
    else:
        q_star = min(float(max_cap_qty), ((2.0 * alpha) / (3.0 * beta)) ** 2)
        q_max = min(float(max_cap_qty), (alpha / beta) ** 2)

    ev_at_star = alpha * q_star - beta * (q_star ** 1.5)
    return CapacityEstimate(
        market_family=market_family,
        n_obs=n,
        alpha_edge_c=round(alpha, 6),
        beta_impact_c=round(beta, 6),
        q_star=round(q_star, 2),
        q_max=round(q_max, 2),
        expected_net_c_at_q_star=round(ev_at_star, 4),
        status="READY",
    )
