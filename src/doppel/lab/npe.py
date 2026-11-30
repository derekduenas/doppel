"""Amortized Neural Posterior Estimation (NPE) for Sub-Millisecond Wallet Strategy Recovery.

Trains once on simulated ``(theta, summary_stats)`` trajectories (from ``doppel-core`` /
``lab/simulator.py``) and infers posterior ``(mean, std, uncertainty_score)`` for any new
wallet in ``<1 ms`` — feeding directly into ``GenomeLadderState.posterior_uncertainty``
for uncertainty-scaled fractional Kelly sizing in ``strategy/allocator.py``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Sequence

import numpy as np

SCHEMA = "doppel.amortized-npe/v1"


@dataclass(frozen=True)
class PosteriorEstimate:
    param_names: tuple[str, ...]
    mean: dict[str, float]
    std: dict[str, float]
    # Normalized uncertainty in [0, 1] relative to prior width (0 = exact recovery, 1 = prior-wide).
    uncertainty_score: float


_LOG_CHI2_1_BIAS = 1.2703628454614782  # -(EulerGamma + log(2)), corrects E[log(chi^2_1)] Jensen bias


@dataclass
class AmortizedPosteriorEstimator:
    """Fast amortized heteroscedastic posterior estimator (zero GPU, <1 ms inference).

    Maps standardized summary statistics ``s`` through a nonlinear basis ``phi(s)``
    (linear + quadratic + standardized interactions) to predict both the posterior mean
    ``E[theta | s]`` and local posterior standard deviation ``Std[theta | s]``.
    """

    param_names: tuple[str, ...]
    l2_mean: float = 1e-2
    l2_var: float = 1e-1
    _s_mu: np.ndarray | None = field(default=None, init=False, repr=False)
    _s_sd: np.ndarray | None = field(default=None, init=False, repr=False)
    _prior_sd: np.ndarray | None = field(default=None, init=False, repr=False)
    _w_mean: np.ndarray | None = field(default=None, init=False, repr=False)
    _w_logvar: np.ndarray | None = field(default=None, init=False, repr=False)

    @staticmethod
    def _basis(z: np.ndarray) -> np.ndarray:
        """Nonlinear feature expansion: [1, z, z^2, tanh(z)] with OOD clipping."""
        zc = np.clip(z, -10.0, 10.0)
        return np.hstack([np.ones((zc.shape[0], 1), dtype=float), zc, zc * zc, np.tanh(zc)])

    def fit(self, thetas: np.ndarray, summaries: np.ndarray) -> dict:
        """Amortize posterior inference over ``(N, P)`` parameters and ``(N, D)`` summary stats."""
        th = np.asarray(thetas, dtype=float)
        sm = np.asarray(summaries, dtype=float)
        if th.ndim != 2 or sm.ndim != 2 or th.shape[0] != sm.shape[0] or th.shape[0] < 10:
            raise ValueError("thetas (N, P) and summaries (N, D) must be aligned with N >= 10")
        if th.shape[1] != len(self.param_names):
            raise ValueError("theta column count must match param_names")

        s_mu = sm.mean(axis=0)
        s_sd = sm.std(axis=0)
        s_sd[s_sd < 1e-9] = 1.0
        z = (sm - s_mu) / s_sd
        phi = self._basis(z)

        # Ridge regression for posterior mean E[theta | s].
        k = phi.shape[1]
        reg_m = np.eye(k, dtype=float) * self.l2_mean
        reg_m[0, 0] = 0.0
        w_mean = np.linalg.solve(phi.T @ phi + reg_m, phi.T @ th)

        # Out-of-fold 5-fold cross-fitted squared residuals -> prevents fake posterior contraction on noise.
        n_obs = phi.shape[0]
        n_folds = min(5, max(2, n_obs // 4))
        oof_pred = np.empty_like(th)
        for fold in range(n_folds):
            val_mask = (np.arange(n_obs) % n_folds) == fold
            tr_mask = ~val_mask
            phi_tr, th_tr = phi[tr_mask], th[tr_mask]
            w_f = np.linalg.solve(phi_tr.T @ phi_tr + reg_m, phi_tr.T @ th_tr)
            oof_pred[val_mask] = phi[val_mask] @ w_f

        resid2 = np.maximum((th - oof_pred) ** 2, 1e-8)
        log_r2 = np.log(resid2)
        reg_v = np.eye(k, dtype=float) * self.l2_var
        reg_v[0, 0] = 0.0
        w_logvar = np.linalg.solve(phi.T @ phi + reg_v, phi.T @ log_r2)

        prior_sd = np.maximum(th.std(axis=0), 1e-6)
        self._s_mu = s_mu
        self._s_sd = s_sd
        self._prior_sd = prior_sd
        self._w_mean = w_mean
        self._w_logvar = w_logvar

        # Posterior contraction diagnostic (1 - avg(post_sd / prior_sd)) with log-chi2_1 bias correction.
        post_sd = np.sqrt(np.exp(np.clip(phi @ w_logvar + _LOG_CHI2_1_BIAS, -16.0, 16.0)))
        contraction = float(1.0 - np.mean(np.minimum(post_sd / prior_sd, 1.0)))
        return {
            "schema": SCHEMA,
            "n_simulations": int(th.shape[0]),
            "n_params": int(th.shape[1]),
            "n_summary_dims": int(sm.shape[1]),
            "mean_posterior_contraction": round(contraction, 4),
        }

    def infer(self, summary: Sequence[float]) -> PosteriorEstimate:
        """Infer posterior ``(mean, std, uncertainty_score)`` for one observed wallet in <1 ms."""
        if (
            self._s_mu is None
            or self._s_sd is None
            or self._prior_sd is None
            or self._w_mean is None
            or self._w_logvar is None
        ):
            raise RuntimeError("estimator must be fitted before calling infer()")
        s = np.asarray(summary, dtype=float).reshape(1, -1)
        if s.shape[1] != len(self._s_mu):
            raise ValueError(f"summary dim mismatch: got {s.shape[1]}, expected {len(self._s_mu)}")
        if not np.all(np.isfinite(s)):
            raise ValueError("summary contains non-finite values")
        z = (s - self._s_mu) / self._s_sd
        phi = self._basis(z)
        mu = (phi @ self._w_mean)[0]
        sd = np.sqrt(np.exp(np.clip((phi @ self._w_logvar)[0] + _LOG_CHI2_1_BIAS, -16.0, 16.0)))
        rel = np.clip(sd / self._prior_sd, 0.0, 1.0)
        uncertainty = float(np.mean(rel))
        if not math.isfinite(uncertainty):
            uncertainty = 1.0
        return PosteriorEstimate(
            param_names=self.param_names,
            mean={name: round(float(mu[i]), 6) for i, name in enumerate(self.param_names)},
            std={name: round(float(sd[i]), 6) for i, name in enumerate(self.param_names)},
            uncertainty_score=round(uncertainty, 4),
        )
