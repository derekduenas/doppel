"""Automated Operator-Upgrade Change-Point Detector.

Monitors each tracked operator cluster's live ``inversion.py`` prediction residuals
and realized markouts via Page-Hinkley / CUSUM structural-break detection:
- When residuals jump AND realized markout jumps positively -> ``REINVERT_AND_PREREGISTER``
  (the tracked operator likely shipped a v2 strategy upgrade; re-invert in hours).
- When realized markout collapses -> ``DECAY_ALERT`` (operator edge degraded).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

Action = Literal["NONE", "REINVERT_AND_PREREGISTER", "DECAY_ALERT"]


@dataclass
class OperatorUpgradeDetector:
    operator_id: str
    warmup_n: int = 30
    delta_sigma: float = 0.5
    threshold_sigma: float = 6.0
    sigma_floor: float = 0.25

    n: int = 0
    _res_hist: list[float] = field(default_factory=list)
    _mk_hist: list[float] = field(default_factory=list)
    base_res_mean: float | None = None
    base_res_sigma: float | None = None
    base_mk_mean: float | None = None
    base_mk_sigma: float | None = None

    _cusum_res_up: float = 0.0
    _cusum_mk_up: float = 0.0
    _cusum_mk_down: float = 0.0

    def observe(self, abs_residual: float, realized_markout_c: float) -> dict:
        """Ingest one settled operator window observation and return any structural-break event."""
        if not math.isfinite(abs_residual) or not math.isfinite(realized_markout_c):
            return {"operator_id": self.operator_id, "action": "NONE", "armed": self.base_res_sigma is not None}

        self.n += 1
        if self.base_res_sigma is None:
            self._res_hist.append(abs_residual)
            self._mk_hist.append(realized_markout_c)
            if len(self._res_hist) >= self.warmup_n:
                self.base_res_mean = math.fsum(self._res_hist) / len(self._res_hist)
                res_var = math.fsum((x - self.base_res_mean) ** 2 for x in self._res_hist) / max(
                    1, len(self._res_hist) - 1
                )
                self.base_res_sigma = max(self.sigma_floor, math.sqrt(res_var))

                self.base_mk_mean = math.fsum(self._mk_hist) / len(self._mk_hist)
                mk_var = math.fsum((x - self.base_mk_mean) ** 2 for x in self._mk_hist) / max(
                    1, len(self._mk_hist) - 1
                )
                self.base_mk_sigma = max(self.sigma_floor, math.sqrt(mk_var))
            return {"operator_id": self.operator_id, "action": "NONE", "armed": self.base_res_sigma is not None}

        assert self.base_res_mean is not None and self.base_mk_mean is not None and self.base_mk_sigma is not None
        z_res = (abs_residual - self.base_res_mean) / self.base_res_sigma
        z_mk = (realized_markout_c - self.base_mk_mean) / self.base_mk_sigma

        self._cusum_res_up = max(0.0, self._cusum_res_up + (z_res - self.delta_sigma))
        self._cusum_mk_up = max(0.0, self._cusum_mk_up + (z_mk - self.delta_sigma))
        self._cusum_mk_down = max(0.0, self._cusum_mk_down + (-z_mk - self.delta_sigma))

        action: Action = "NONE"
        reason: str | None = None
        if self._cusum_res_up >= self.threshold_sigma and self._cusum_mk_up >= self.threshold_sigma * 0.5:
            action = "REINVERT_AND_PREREGISTER"
            reason = "residual_and_markout_upgrade_break"
            self.base_res_mean = abs_residual
            self.base_mk_mean = realized_markout_c
            self._reset_cusums()
        elif self._cusum_mk_down >= self.threshold_sigma:
            action = "DECAY_ALERT"
            reason = "operator_markout_collapse"
            self.base_mk_mean = realized_markout_c
            self._reset_cusums()

        return {
            "operator_id": self.operator_id,
            "action": action,
            "reason": reason,
            "armed": True,
            "n": self.n,
            "cusum_res_up": round(self._cusum_res_up, 3),
            "cusum_mk_up": round(self._cusum_mk_up, 3),
            "cusum_mk_down": round(self._cusum_mk_down, 3),
        }

    def _reset_cusums(self) -> None:
        self._cusum_res_up = 0.0
        self._cusum_mk_up = 0.0
        self._cusum_mk_down = 0.0
