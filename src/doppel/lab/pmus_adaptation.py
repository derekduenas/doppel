"""Fixed Intl-to-PM US projection and a signed, one-shot holdout gate."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, replace
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import math
from pathlib import Path
import sys
import time
from typing import TYPE_CHECKING

import numpy as np

from ..strategy.genome import Costs, Genome, from_dict, to_dict, validate
from ..strategy.registry import protocol_matches
from ..strategy.shadow_admission import (
    AdmissionTrust, _canon, _hex, _json, _read, _sha, _verify_shadow, _window_key,
)
from ..strategy.shadow_probability import FEATURES, MAX_BYTES, SCHEMA, parse_probability
from ..tape.segment import atomic_write, sync_directory
from ..tape.universe import HORIZONS, pmus_slug
from ..twin.engine import SimConfig
from ..twin.evaluate import VERDICT_OPTIONS
from ..twin.features import Features, WindowRef
from ..twin.tape import WindowTape
from ..twin.verdict import block_bootstrap_ci
from .markout import TIERS
from .shadow_trial_ledger import LEDGER_SCHEMA, read_plan
from .xvenue import API_COEF, pmus_fee

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

NS = 10**9
FIT_SCHEMA = "doppel.pmus-adaptation-freeze/v1"
RESULT_SCHEMA = "doppel.pmus-adaptation-validation/v1"
DOMAIN = b"DOPPEL-PMUS-ADAPTATION-FREEZE-v1\0"
HOLDOUT_DOMAIN = b"DOPPEL-PMUS-ADAPTATION-HOLDOUT-v1\0"
FEES = ("api_live_rebated", "api_base_0695", "gateway_0095")
STREAMS = {"5m": "pmus_ws_5m", "15m": "pmus_ws_15m"}


def _decimal(value) -> Decimal:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("expected a finite venue value")
    return Decimal(str(value))


def _interval(period) -> None:
    if len(period) != 2 or any(type(v) is not int or v <= 0 for v in period) or period[0] >= period[1]:
        raise ValueError("expected a nonempty whole-second UTC interval")


@dataclass(frozen=True)
class VenueTerms:
    tick: float
    lot: float
    minimum_size: float
    latency_upper_ns: int
    venue_metadata_sha256: str
    layer5_sha256: str
    layer5b_latency_sha256: str

    def __post_init__(self) -> None:
        tick, lot, minimum = map(_decimal, (self.tick, self.lot, self.minimum_size))
        if (not 0 < tick < 1 or lot <= 0 or minimum <= 0
                or type(self.latency_upper_ns) is not int or self.latency_upper_ns <= 0
                or not all(_hex(s) for s in (self.venue_metadata_sha256, self.layer5_sha256,
                                            self.layer5b_latency_sha256))):
            raise ValueError("missing venue metadata, Layer 5 proof or measured Layer 5b latency")

    def size(self, quantity: float) -> float:
        lot = _decimal(self.lot)
        rounded = (_decimal(quantity) / lot).to_integral_value(rounding=ROUND_FLOOR) * lot
        if rounded < _decimal(self.minimum_size):
            raise ValueError("PM US lot-rounded size below venue minimum")
        return float(rounded)

    def price(self, side: str, quote: float) -> float:
        if side not in ("buy", "sell"):
            raise ValueError("PM US actions must be buy or sell")
        tick = _decimal(self.tick)
        direction = ROUND_FLOOR if side == "buy" else ROUND_CEILING
        price = (_decimal(quote) / tick).to_integral_value(rounding=direction) * tick
        if not 0 < price < 1:
            raise ValueError("no executable quote on the PM US grid")
        return float(price)


@dataclass(frozen=True)
class PmusAction:
    market: str
    side: str
    price: float
    size: float
    land_ns: int
    fees_usd: dict[str, float]


def project_action(terms: VenueTerms, *, asset: str, horizon: str, start_s: int, markets: set[str],
                   side: str, quote: float, quantity: float, decision_ns: int, passive: bool) -> PmusAction | None:
    """Project a decision using fixed, preapproved inputs."""
    if asset != "btc" or horizon not in STREAMS or type(start_s) is not int:
        raise ValueError("unmapped Intl window")
    slug = pmus_slug(asset, horizon, start_s)
    if slug not in markets:
        return None
    end_ns = (start_s + HORIZONS[horizon]) * NS
    if type(decision_ns) is not int or not start_s * NS <= decision_ns < end_ns:
        raise ValueError("PM US decision lies outside the mapped market")
    price, size = terms.price(side, quote), terms.size(quantity)
    land_ns = decision_ns + terms.latency_upper_ns
    if land_ns >= end_ns:
        return None
    fees = {tier: 0.0 if passive else pmus_fee(price, size, coef=TIERS[tier][0], rebate=TIERS[tier][1])
            for tier in FEES}
    return PmusAction(slug, side, price, size, land_ns, fees)


def adapt_genome(intl: Genome, terms: VenueTerms) -> Genome:
    if (intl.universe.venue != "intl_sim" or intl.universe.family != "updown"
            or intl.universe.assets != ("btc",) or not intl.universe.horizons
            or not set(intl.universe.horizons) <= STREAMS.keys() or validate(intl)):
        raise ValueError("expected an executable Intl BTC up/down genome")
    adapted = replace(
        intl, universe=replace(intl.universe, venue="pmus"),
        maker=replace(intl.maker, size=terms.size(intl.maker.size)) if intl.maker else None,
        taker=tuple(replace(rule, size=terms.size(rule.size)) for rule in intl.taker),
        costs=Costs(taker_fee_coef=API_COEF, maker_fee_coef=0),
        evidence={**intl.evidence, "pmus_adaptation": {
            "intl_genome_id": intl.id, "terms": asdict(terms), "action_policy": FIT_SCHEMA,
            "headline_fee": FEES[0], "reporting_fees": list(FEES),
        }},
    )
    if validate(adapted):
        raise ValueError("adaptation does not produce an executable PM US genome")
    return adapted


@dataclass(frozen=True)
class Sample:
    asset: str
    horizon: str
    start_s: int
    decision_ns: int
    book_received_ns: int
    reference_cutoff_ns: int
    settlement_received_ns: int
    stream: str
    features: dict[str, float]
    outcome: int

    @property
    def end_s(self) -> int:
        return self.start_s + HORIZONS[self.horizon]


def observe_pmus_window(genome: Genome, tape: WindowTape, ref: WindowRef, cfg: SimConfig, *,
                        offset_s: int, settlement_received_ns: int, outcome: int) -> Sample | None:
    """Use the same strictly prior book and reference cutoff as live Shadow probability."""
    from ..paper.watchdog import _book_at

    stream = STREAMS.get(tape.horizon)
    when = (tape.start + offset_s) * NS
    if (stream is None or tape.asset not in genome.universe.assets or tape.horizon not in genome.universe.horizons
            or (ref.asset, ref.start, ref.end) != (tape.asset, tape.start, tape.end)
            or offset_s <= 0 or tape.source != "ws" or tape.stream != stream
            or tape.slug != pmus_slug(tape.asset, tape.horizon, tape.start) or when >= tape.end * NS
            or tape.end != tape.start + HORIZONS[tape.horizon] or settlement_received_ns < tape.end * NS):
        return None
    book = _book_at(sorted(tape.books, key=lambda b: b.tw), sorted(tape.gaps), when, strict=True)
    if book is None or book.mid is None:
        return None
    features = Features(genome, ref, cfg.feature_config()).at(when // NS - 1, book, 0.0)
    public = {name: value for name, value in features.items() if name in FEATURES and math.isfinite(value)}
    public["mid_up_c"] = 100 * book.mid
    return Sample(tape.asset, tape.horizon, tape.start, when, book.tw, when - NS,
                  settlement_received_ns, stream, public, outcome)


def _panel(rows: Iterable[Sample], *, period, genome, offset_s, features, holdout):
    rows = sorted(rows, key=lambda row: row.start_s)
    previous = period[0]
    for row in rows:
        if (row.asset not in genome.universe.assets or row.horizon not in genome.universe.horizons
                or row.stream != (STREAMS[row.horizon] if holdout else f"clob_{row.asset}_{row.horizon}")
                or any(type(t) is not int for t in (row.start_s, row.decision_ns, row.book_received_ns,
                                                   row.reference_cutoff_ns, row.settlement_received_ns))
                or not previous <= row.start_s < row.end_s <= period[1]
                or row.decision_ns != (row.start_s + offset_s) * NS or row.decision_ns >= row.end_s * NS
                or not row.start_s * NS <= row.book_received_ns < row.decision_ns
                or row.reference_cutoff_ns != row.decision_ns - NS
                or row.settlement_received_ns < row.end_s * NS
                or (not holdout and row.settlement_received_ns > period[1] * NS)
                or type(row.outcome) is not int or row.outcome not in (0, 1)
                or not set(features) <= row.features.keys()):
            raise ValueError("window is out of scope, duplicated, unsettled, or violates the decision clock")
        for name in features:
            _decimal(row.features[name])
        previous = row.end_s
    if len(rows) < 2:
        raise ValueError("insufficient complete windows")
    return rows


def _fit(rows, features):
    """Fixed L2 logistic fit on standardized Intl development inputs."""
    values = np.asarray([[row.features[k] for k in features] for row in rows], dtype=float)
    center, scale = values.mean(axis=0), values.std(axis=0)
    scale[scale == 0] = 1
    x = np.column_stack((np.ones(len(rows)), (values - center) / scale))
    y = np.asarray([row.outcome for row in rows])
    if np.min(y) == np.max(y):
        raise ValueError("development requires both outcomes")
    penalty = np.diag([0.0] + [1.0] * len(features))
    beta = np.zeros(x.shape[1])
    for _ in range(100):
        z = x @ beta
        exp = np.exp(-np.abs(z))
        p = np.where(z >= 0, 1 / (1 + exp), exp / (1 + exp))
        step = np.linalg.solve(x.T @ ((p * (1 - p))[:, None] * x) + penalty,
                               x.T @ (p - y) + penalty @ beta)
        beta -= step
        if np.max(np.abs(step)) <= 1e-8:
            weights = beta[1:] / scale
            return float(beta[0] - center @ weights), {
                name: float(w) for name, w in zip(features, weights, strict=True) if w != 0
            }
    raise ValueError("Intl development fit did not converge")


def freeze_candidate(intl: Genome, terms: VenueTerms, development: Iterable[Sample], *,
                     dev_range: tuple[int, int], holdout_range: tuple[int, int], offset_s: int,
                     features: tuple[str, ...], destination: Path, signer: Ed25519PrivateKey) -> Genome:
    """Seal the executable and frozen development model without a holdout input."""
    _interval(dev_range)
    _interval(holdout_range)
    genome = adapt_genome(intl, terms)
    if (dev_range[1] >= holdout_range[0] or type(offset_s) is not int
            or not 0 < offset_s < min(HORIZONS[h] for h in genome.universe.horizons)
            or not features or len(set(features)) != len(features) or not set(features) <= FEATURES):
        raise ValueError("invalid disjoint ranges, fixed cutoff or public feature roster")
    features = tuple(sorted(features))
    sample = _panel(development, period=dev_range, genome=genome, offset_s=offset_s,
                    features=features, holdout=False)
    intercept, weights = _fit(sample, features)
    if not weights or not all(math.isfinite(x) for x in (intercept, *weights.values())):
        raise ValueError("no finite public-feature probability model")
    executable = _canon(to_dict(genome))
    model = _canon({"schema": SCHEMA, "genome_id": genome.id, "offset_s": offset_s,
                    "fit_end_ns": dev_range[1] * NS, "fit_sha256": _sha(_canon([asdict(row) for row in sample])),
                    "intercept": intercept, "weights": weights})
    seal = _canon({"schema": FIT_SCHEMA, "genome_id": genome.id, "genome_sha256": _sha(executable),
                   "probability_sha256": _sha(model), "dev_range": dev_range, "holdout_range": holdout_range})
    signature = signer.sign(DOMAIN + seal)
    destination.mkdir(mode=0o700)
    for name, raw in (("genome.json", executable), ("probability.json", model),
                      ("fit.json", seal), ("fit.sig", signature)):
        atomic_write(destination / name, raw, replace=False)
    sync_directory(destination.parent)
    return genome


def _read_freeze(path, public_key):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        raw = _read(path / "fit.json", MAX_BYTES)
        Ed25519PublicKey.from_public_bytes(public_key).verify(_read(path / "fit.sig", 64), DOMAIN + raw)
        doc = _json(raw)
        executable = _read(path / "genome.json", MAX_BYTES)
        if doc["schema"] != FIT_SCHEMA or _sha(executable) != doc["genome_sha256"]:
            raise ValueError("executable digest mismatch")
        genome = from_dict(_json(executable))
        if genome.id != doc["genome_id"] or genome.universe.venue != "pmus" or validate(genome):
            raise ValueError("invalid executable genome")
        dev_range, holdout_range = doc["dev_range"], doc["holdout_range"]
        _interval(dev_range)
        _interval(holdout_range)
        model_raw = _read(path / "probability.json", MAX_BYTES)
        model_sha = _sha(model_raw)
        if model_sha != doc["probability_sha256"]:
            raise ValueError("probability model SHA-256 mismatch")
        model_doc = _json(model_raw)
        if model_doc["fit_end_ns"] != dev_range[1] * NS:
            raise ValueError("fitting receipt does not match the sealed development interval")
        model = parse_probability(model_doc, model_sha, genome, before_ns=holdout_range[0] * NS)
        return genome, model, doc, _sha(raw)
    except (InvalidSignature, OSError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("missing, unsigned or hash-mismatched PM US freeze") from exc


def score_probability(model, genome, observations: Iterable[Sample], period: tuple[int, int]) -> dict:
    """One log-loss gain per ordered window using the existing window bootstrap."""
    rows = _panel(observations, period=period, genome=genome, offset_s=model.offset_s,
                  features=tuple({name for name, _ in model.weights} | {"mid_up_c"}), holdout=True)
    gains = []
    for row in rows:
        model_p, mid = model.predict(row.features), row.features["mid_up_c"] / 100
        if model_p is None or not 0 < mid < 1:
            raise ValueError("missing held-out probability or executable midpoint")
        p = min(max(model_p, 1e-15), 1 - 1e-15)
        gains.append(math.log(p) - math.log(mid) if row.outcome else math.log1p(-p) - math.log1p(-mid))
    lo, hi = block_bootstrap_ci(gains, **{k: VERDICT_OPTIONS[k] for k in ("block", "n_boot", "seed")})
    return {"mean": math.fsum(gains) / len(gains), "ci95": [lo, hi],
            "windows": [[row.start_s, row.end_s] for row in rows],
            "observations_sha256": _sha(_canon([asdict(row) for row in rows]))}


@dataclass(frozen=True)
class HeldOutReplay:
    observations: Iterable[Sample]
    bundle: Path
    simulation_sha256: str


def _evaluator_v2():
    try:
        from .. import evaluator_v2
    except ImportError as exc:
        raise ValueError("the separately reviewed evaluator v2 is required") from exc
    binding = evaluator_v2.protocol_binding()
    if binding["name"] != "received-raw-opening" or binding["version"] != 2:
        raise ValueError("wrong evaluator v2 binding")
    return binding


def holdout_binding(approved, approval_sha, replay, trust, simulation_sha) -> dict:
    """Every authorization fact shared by holdout signing and admission."""
    from ..paper.watchdog import coverage_policy

    evaluation = replay["verdict"]["evaluation"]
    files = approved["files"]
    if (not _hex(approval_sha) or approved.get("trial_ledger_schema") != LEDGER_SCHEMA
            or evaluation.get("pmus_action_policy") != FIT_SCHEMA
            or not _hex(evaluation.get("pmus_adaptation_freeze_sha256"))
            or not _hex(evaluation.get("pmus_observations_sha256"))
            or not _hex(evaluation.get("pmus_replay_started_sha256"))
            or evaluation.get("pmus_probability_sha256") != files["probability.json"]
            or evaluation.get("pmus_executable_sha256") != files["genome.json"]):
        raise ValueError("evaluator v2 did not bind the adapted genome and scorer")
    return {"schema": RESULT_SCHEMA, "genome_id": approved["genome_id"],
            "commit_sha": trust.commit_sha, "scoring_sha256": approved["scoring_sha256"],
            "trial_id": approved["candidate_trial_id"], "plan_sha256": trust.plan_sha256,
            "trial_ledger_sha256": files["trials.json"], "trial_head_sha256": approved["trial_head_sha256"],
            "n_trials": approved["n_trials"], "registry_result_sha256": approved["registry_result_sha256"],
            "approval_sha256": approval_sha, "replay_sha256": files["replay.json"],
            "simulation_sha256": simulation_sha, "genome_sha256": files["genome.json"],
            "probability_sha256": files["probability.json"],
            "freeze_sha256": evaluation["pmus_adaptation_freeze_sha256"],
            "observations_sha256": evaluation["pmus_observations_sha256"],
            "input_sha256": evaluation["input_sha256"],
            "replay_started_sha256": evaluation["pmus_replay_started_sha256"],
            "holdout_range": evaluation["range"], "watchdog_policy": coverage_policy()}


def validate_holdout(freeze: Path, trust: AdmissionTrust, journal: Path, *,
                     plan_file: Path, family: str, trial_id: str,
                     read_holdout: Callable[[Genome, tuple[int, int]], HeldOutReplay],
                     signer: Ed25519PrivateKey | None = None) -> dict:
    """Validate a sealed PM US holdout once. This does not issue admission receipts."""
    genome, model, seal, seal_sha = _read_freeze(freeze, trust.public_key)
    period = tuple(seal["holdout_range"])
    plan = read_plan(plan_file, trust.plan_sha256, family, period[0])
    if not any(row["trial_id"] == trial_id and row["genome_id"] == genome.id for row in plan["attempts"]):
        raise ValueError("attempt is missing from the independently sealed trial inventory")
    binding = _evaluator_v2()
    if signer is not None and signer.public_key().public_bytes_raw() != trust.public_key:
        raise ValueError("holdout signer differs from the independently pinned operator key")
    journal.mkdir(parents=True, exist_ok=True, mode=0o700)
    attempt = journal / genome.id
    attempt.mkdir(mode=0o700)
    sync_directory(journal)
    base = {"schema": RESULT_SCHEMA, "genome_id": genome.id, "trial_id": trial_id,
            "plan_sha256": trust.plan_sha256, "freeze_sha256": seal_sha,
            "probability_sha256": model.sha256, "holdout_range": period, "started_ns": time.time_ns()}
    started = _canon(base)
    atomic_write(attempt / "started.json", started, replace=False)
    try:
        replay = read_holdout(genome, period)
        score = score_probability(model, genome, replay.observations, period)
        approved, approval_sha, evidence, _, _, _, stats = _verify_shadow(
            genome, replay.bundle, trust, replay.simulation_sha256, scoring_sha256=binding["code_sha256"])
        evaluation = evidence["replay.json"]["verdict"]["evaluation"]
        if (not protocol_matches(binding, evaluation) or approved["candidate_trial_id"] != trial_id
                or approved["files"]["probability.json"] != model.sha256
                or approved["files"]["genome.json"] != seal["genome_sha256"]
                or evaluation["range"] != list(period)
                or evaluation.get("pmus_adaptation_freeze_sha256") != seal_sha
                or evaluation.get("pmus_observations_sha256") != score["observations_sha256"]
                or score["windows"] != [list(_window_key(row)) for row in evidence["replay.json"]["windows"]
                                       if row["eligible"]]):
            raise ValueError("signed v2 replay, scorer and holdout windows must match")
        lower, _ = score["ci95"]
        status = "MEASURED_PASS" if lower is not None and lower > 0 else "MEASURED_FAIL"
        result = {**base, "status": status, "probability": score, "n_trials": stats["trial_count"],
                  "trial_ledger_sha256": approved["files"]["trials.json"]}
        if signer is not None:
            result.update(holdout_binding(approved, approval_sha, evidence["replay.json"], trust,
                                          replay.simulation_sha256))
            result.update(started_sha256=_sha(started), finished_ns=time.time_ns())
    except Exception as exc:
        atomic_write(attempt / "result.json", _canon({**base, "status": "MEASURED_FAIL",
                                                     "reason": str(exc)}), replace=False)
        raise
    raw = _canon(result)
    atomic_write(attempt / "result.json", raw, replace=False)
    if signer is not None:
        signature = signer.sign(HOLDOUT_DOMAIN + raw)
        atomic_write(attempt / "result.sig", signature, replace=False)
        atomic_write(replay.bundle / "holdout.json", raw, replace=False)
        atomic_write(replay.bundle / "holdout.sig", signature, replace=False)
    return result


def finalize_exported_holdout(freeze: Path, trust: AdmissionTrust, journal: Path, *, bundle: Path,
                              candidate: Path, replay_claim: Path, family: str, trial_id: str,
                              signer: Ed25519PrivateKey) -> dict:
    """Convert verified exported observations into a signed holdout receipt without reopening tape."""
    from ..evaluator_v2 import REPLAY_CLAIM
    from .shadow_replay_export import load_exported_holdout

    def read_holdout(genome, period):
        replay = _json(_read(bundle / "replay.json"))
        evaluation = replay["verdict"]["evaluation"]
        raw_claim = _read(replay_claim, 4096)
        claim = _json(raw_claim)
        expected = {"schema": REPLAY_CLAIM, "genome_id": genome.id,
                    "freeze_sha256": evaluation["pmus_adaptation_freeze_sha256"],
                    "holdout_range": list(period), "evaluator_sha256": evaluation["code_sha256"],
                    "run_spec_sha256": replay["run_spec_sha256"], "plan_sha256": trust.plan_sha256,
                    "trial_id": trial_id}
        if claim != expected or _sha(raw_claim) != evaluation["pmus_replay_started_sha256"]:
            raise ValueError("missing or mismatched one-shot replay claim")
        return load_exported_holdout(candidate, bundle)

    return validate_holdout(freeze, trust, journal, plan_file=bundle / "plan.json", family=family,
                            trial_id=trial_id, read_holdout=read_holdout, signer=signer)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="doppel promote holdout", description=finalize_exported_holdout.__doc__)
    for name in ("freeze", "registry-root", "journal", "bundle", "candidate", "replay-claim", "signing-key"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("public-key-hex", "commit-sha", "plan-sha256", "family", "trial-id"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--active-genome", action="append", default=[])
    args = parser.parse_args(argv)
    try:
        from .shadow_bundle import _local_signing_key

        trust = AdmissionTrust(bytes.fromhex(args.public_key_hex), args.registry_root, args.commit_sha,
                               args.plan_sha256, tuple(args.active_genome))
        signer = _local_signing_key(args.signing_key, trust.public_key)
        result = finalize_exported_holdout(args.freeze, trust, args.journal, bundle=args.bundle,
                                          candidate=args.candidate, replay_claim=args.replay_claim,
                                          family=args.family, trial_id=args.trial_id, signer=signer)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, ImportError) as exc:
        print(f"REFUSED {exc}", file=sys.stderr)
        return 2
    print(_canon(result).decode())
    return 0 if result["status"] == "MEASURED_PASS" else 2
