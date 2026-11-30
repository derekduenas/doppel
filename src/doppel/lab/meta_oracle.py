"""Phase 1 Meta-Oracle: Oracle-Relative Porting, Mistake Pruning & Orthogonal Ensembling.

Combines top orthogonal persistent operator clusters (|rho| < 0.30) weighted by
rolling out-of-sample log-loss / Brier skill into a US-portable
``doppel.shadow-probability/v2`` model, with final-60s Chainlink-vs-CF-BRTI
basis quarantine and Disagreement P&L mistake pruning.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np
import orjson

from ..strategy.shadow_probability import FEATURES as PROB_FEATURES, SCHEMA_V2, TIME_FEATURES

SCHEMA_META = "doppel.meta-oracle/v1"
DEFAULT_MAX_CORR = 0.30
DEFAULT_QUARANTINE_TTE_S = 60.0
DEFAULT_QUARANTINE_BASIS_C = 0.5
EPS_P = 1e-6


@dataclass(frozen=True)
class OperatorModel:
    operator_id: str
    intercept: float
    weights: Mapping[str, float]
    oos_probs: Sequence[float]
    oos_outcomes: Sequence[int]
    baseline_probs: Sequence[float]
    # Receive time of each out-of-sample row; required by the CLI to prove the fit ended before replay.
    oos_ts_ns: Sequence[int] = ()


def _clip_p(p: float) -> float:
    return min(1.0 - EPS_P, max(EPS_P, float(p)))


def _logit(p: float) -> float:
    q = _clip_p(p)
    return math.log(q / (1.0 - q))


def _sigmoid(z: float) -> float:
    zc = max(-500.0, min(500.0, float(z)))
    if zc >= 0.0:
        e = math.exp(-zc)
        return 1.0 / (1.0 + e)
    e = math.exp(zc)
    return e / (1.0 + e)


def log_loss(probs: Sequence[float], outcomes: Sequence[int]) -> float:
    if not probs or len(probs) != len(outcomes):
        raise ValueError("probs and outcomes must be non-empty and equal length")
    total = 0.0
    for p, y in zip(probs, outcomes, strict=True):
        q = _clip_p(p)
        total += -(math.log(q) if y == 1 else math.log(1.0 - q))
    return total / len(probs)


def brier_score(probs: Sequence[float], outcomes: Sequence[int]) -> float:
    if not probs or len(probs) != len(outcomes):
        raise ValueError("probs and outcomes must be non-empty and equal length")
    return math.fsum((_clip_p(p) - float(y)) ** 2 for p, y in zip(probs, outcomes, strict=True)) / len(probs)


def oracle_relative_prob(
    us_fair_up: float,
    residual_logit: float,
    *,
    tte_s: float,
    chainlink_up_c: float | None = None,
    cf_brti_up_c: float | None = None,
    quarantine_tte_s: float = DEFAULT_QUARANTINE_TTE_S,
    quarantine_basis_c: float = DEFAULT_QUARANTINE_BASIS_C,
) -> tuple[float, bool]:
    """Apply an Intl-inverted residual logit onto US CF-BRTI fair-v1 with boundary quarantine.

    Returns ``(p_up, quarantined)``. Inside the final ``quarantine_tte_s`` seconds,
    if ``|chainlink_up_c - cf_brti_up_c| > quarantine_basis_c`` cents, the Intl
    wallet residual is vetoed and pure US CF-BRTI ``us_fair_up`` is returned.
    """
    base_p = _clip_p(us_fair_up)
    quarantined = False
    if (
        tte_s <= quarantine_tte_s
        and chainlink_up_c is not None
        and cf_brti_up_c is not None
        and math.isfinite(chainlink_up_c)
        and math.isfinite(cf_brti_up_c)
        and abs(chainlink_up_c - cf_brti_up_c) > quarantine_basis_c
    ):
        quarantined = True
        return base_p, True
    if not math.isfinite(residual_logit):
        return base_p, False
    return _sigmoid(_logit(base_p) + residual_logit), quarantined


def prune_losing_regimes(
    wallet_only_trades: Sequence[Mapping[str, object]],
    *,
    regime_key: str = "regime",
    markout_key: str = "net_markout_c",
    min_trades: int = 10,
) -> dict:
    """Disagreement P&L Mistake Pruning: identify losing wallet-only trade regimes to drop."""
    buckets: dict[str, list[float]] = {}
    for row in wallet_only_trades:
        regime = str(row.get(regime_key, ""))
        raw_val = row.get(markout_key)
        if not regime or not isinstance(raw_val, (int, float)) or isinstance(raw_val, bool):
            continue
        val = float(raw_val)
        if math.isfinite(val):
            buckets.setdefault(regime, []).append(val)

    pruned: list[str] = []
    kept: list[str] = []
    stats: dict[str, dict] = {}
    for regime, vals in sorted(buckets.items()):
        mean_c = math.fsum(vals) / len(vals)
        drop = len(vals) >= min_trades and mean_c < 0.0
        stats[regime] = {
            "n_trades": len(vals),
            "mean_net_markout_c": round(mean_c, 4),
            "pruned": drop,
        }
        if drop:
            pruned.append(regime)
        else:
            kept.append(regime)
    return {"pruned_regimes": pruned, "kept_regimes": kept, "regimes": stats}


def _residual_corr(a: np.ndarray, b: np.ndarray) -> float:
    if len(a) != len(b):
        raise ValueError(f"misaligned OOS residual vectors: len(a)={len(a)} != len(b)={len(b)}")
    if len(a) < 2:
        return 0.0
    sa = float(np.std(a))
    sb = float(np.std(b))
    if sa <= 1e-12 or sb <= 1e-12:
        return 0.0
    r = float(np.corrcoef(a, b)[0, 1])
    return 0.0 if not math.isfinite(r) else r


def build_meta_oracle(
    candidates: Sequence[OperatorModel],
    *,
    max_corr: float = DEFAULT_MAX_CORR,
    min_logloss_skill: float = 0.0,
) -> dict:
    """Select orthogonal positive-skill operators on one half of the out-of-sample rows and weight them on
    the other half (audit H8): selecting and weighting on the same rows rewards whichever operator was
    luckiest on them. Rows are split in time order when ``oos_ts_ns`` is given, else by position. An
    operator must show positive skill on BOTH halves."""
    scored: list[tuple[float, float, OperatorModel, np.ndarray]] = []
    rejected: list[dict] = []

    def halves(c: OperatorModel):
        n = len(c.oos_probs)
        order = sorted(range(n), key=lambda i: c.oos_ts_ns[i]) if len(c.oos_ts_ns) == n else list(range(n))
        a, b = order[: n // 2], order[n // 2:]
        pick = lambda idx, xs: [xs[i] for i in idx]  # noqa: E731
        return ((pick(a, c.oos_probs), pick(a, c.oos_outcomes), pick(a, c.baseline_probs)),
                (pick(b, c.oos_probs), pick(b, c.oos_outcomes), pick(b, c.baseline_probs)))

    for cand in candidates:
        if len(cand.oos_probs) < 4:
            rejected.append({"operator_id": cand.operator_id, "reason": "too_few_oos_rows"})
            continue
        (sp, so, sb), (wp, wo, wb) = halves(cand)
        select_skill = log_loss(sb, so) - log_loss(sp, so)
        ll_skill = log_loss(wb, wo) - log_loss(wp, wo)          # weighting half: this sets the weight
        br_skill = brier_score(wb, wo) - brier_score(wp, wo)
        if select_skill <= min_logloss_skill:
            rejected.append({"operator_id": cand.operator_id, "reason": "non_positive_selection_half_skill",
                             "logloss_skill": round(select_skill, 6)})
            continue
        if ll_skill <= min_logloss_skill:
            rejected.append(
                {
                    "operator_id": cand.operator_id,
                    "reason": "non_positive_oos_logloss_skill",
                    "logloss_skill": round(ll_skill, 6),
                    "brier_skill": round(br_skill, 6),
                }
            )
            continue
        resid = np.array([_logit(p) - _logit(b) for p, b in zip(sp, sb, strict=True)], dtype=float)
        scored.append((ll_skill, br_skill, cand, resid))

    # Greedy orthogonal selection ordered by highest OOS log-loss skill.
    scored.sort(key=lambda item: (-item[0], -item[1], item[2].operator_id))
    selected: list[tuple[float, float, OperatorModel, np.ndarray]] = []
    for ll_skill, br_skill, cand, resid in scored:
        max_abs_r = 0.0
        conflict_with: str | None = None
        for _, _, prev_cand, prev_resid in selected:
            r = abs(_residual_corr(resid, prev_resid))
            if r > max_abs_r:
                max_abs_r = r
                conflict_with = prev_cand.operator_id
        if selected and max_abs_r >= max_corr:
            rejected.append(
                {
                    "operator_id": cand.operator_id,
                    "reason": "correlated_with_selected_operator",
                    "max_abs_corr": round(max_abs_r, 4),
                    "conflict_with": conflict_with,
                }
            )
            continue
        selected.append((ll_skill, br_skill, cand, resid))

    if not selected:
        return {
            "schema": SCHEMA_META,
            "status": "NO_POSITIVE_SKILL_OPERATORS",
            "selected": [],
            "rejected": rejected,
            "intercept": 0.0,
            "weights": {},
        }

    total_skill = math.fsum(item[0] for item in selected)
    comb_intercept = 0.0
    comb_weights: dict[str, float] = {}
    selected_meta: list[dict] = []

    for ll_skill, br_skill, cand, _ in selected:
        w_op = ll_skill / total_skill
        comb_intercept += w_op * float(cand.intercept)
        for feat, coef in cand.weights.items():
            comb_weights[feat] = comb_weights.get(feat, 0.0) + w_op * float(coef)
        selected_meta.append(
            {
                "operator_id": cand.operator_id,
                "ensemble_weight": round(w_op, 6),
                "logloss_skill": round(ll_skill, 6),
                "brier_skill": round(br_skill, 6),
            }
        )

    # Filter exact zeros AFTER rounding so exported shadow-probability/v2 never crashes load_probability().
    clean_weights = {
        k: r for k, v in sorted(comb_weights.items()) if (r := round(v, 8)) != 0.0
    }
    return {
        "schema": SCHEMA_META,
        "status": "READY",
        "max_corr": max_corr,
        "n_candidates": len(candidates),
        "method": "select on first half, weight on second half (time order when oos_ts_ns is given)",
        "selected": selected_meta,
        "rejected": rejected,
        "intercept": round(comb_intercept, 8),
        "weights": clean_weights,
    }


def export_shadow_probability_v2(
    meta_oracle: Mapping[str, object],
    *,
    genome_id: str,
    fit_end_ns: int,
    fit_sha256: str,
    offset_s: int | None = None,
) -> tuple[bytes, str]:
    """Serialize a Meta-Oracle result into canonical ``doppel.shadow-probability/v2`` JSON + SHA-256."""
    if meta_oracle.get("status") != "READY":
        raise ValueError("cannot export shadow-probability/v2 from a non-READY meta-oracle")
    raw_weights = meta_oracle.get("weights")
    if not isinstance(raw_weights, Mapping) or not raw_weights:
        raise ValueError("meta-oracle has no non-zero weights")
    allowed = PROB_FEATURES | TIME_FEATURES
    unsupported = sorted(set(raw_weights.keys()) - allowed)
    if unsupported:
        raise ValueError(f"unsupported shadow-probability/v2 features: {unsupported}")

    doc: dict[str, object] = {
        "schema": SCHEMA_V2,
        "genome_id": genome_id,
        "fit_end_ns": int(fit_end_ns),
        "fit_sha256": fit_sha256,
        "intercept": float(meta_oracle["intercept"]),  # type: ignore[arg-type]
        "weights": {str(k): float(v) for k, v in sorted(raw_weights.items())},
    }
    if offset_s is not None:
        doc["offset_s"] = int(offset_s)
    canonical = orjson.dumps(doc, option=orjson.OPT_SORT_KEYS) + b"\n"
    return canonical, hashlib.sha256(canonical).hexdigest()
