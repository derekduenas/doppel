"""Version 2 of the received-raw-opening evaluator, with receipt-time settlement."""
from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field, replace
import hashlib
from pathlib import Path

from .lab.pmus_adaptation import FIT_SCHEMA, Sample, _read_freeze, observe_pmus_window
from .lab.pmus_execution import AdaptedExecution, settlement_boundaries
from .lab.shadow_scenarios import ScenarioSim
from .strategy.genome import Genome, from_dict
from .strategy.registry import PROTOCOL_KEYS, protocol_digest
from .strategy.shadow_admission import _canon, _json, _read, _sha
from .twin import evaluate as v1
from .twin.cli import code_sha256 as v1_code_sha256
from .twin.engine import SimConfig, WindowSim, exclusion, window_head
from .twin.features import Features, RefStore, WindowRef, opening_parity
from .twin.flowfeat import FlowFeatures, ScoreCache, rtds_hours_present, uses_intl
from .twin.tape import NS, WindowTape, iter_windows
from .twin.verdict import verdict

NAME = v1.RECEIVED_RAW_OPENING
VERSION = 2
DAY = 86400
REPLAY_CLAIM = "doppel.pmus-replay-start/v1"
REPLAY_RESERVATION = "doppel.pmus-replay-reservation/v1"


@dataclass(frozen=True)
class Boundary:
    receipt_ns: int
    opening: float
    closing: float

    @property
    def outcome(self) -> int:
        return int(self.closing >= self.opening)


@dataclass
class Replay:
    windows: list[dict] = field(default_factory=list)
    cash_events: list[tuple[str, int, float]] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    observations: list[Sample] = field(default_factory=list)


def verify_adaptation(genome: Genome, freeze: Path, public_key: bytes, period: tuple[int, int]) -> tuple:
    executable, scorer, manifest, freeze_sha = _read_freeze(freeze, public_key)
    if executable.id != genome.id or tuple(manifest["holdout_range"]) != period:
        raise ValueError("signed PM US freeze differs from the registered executable or holdout")
    return scorer, manifest, freeze_sha


def boundaries(store: RefStore, asset: str, start: int, end: int) -> tuple[Boundary, ...]:
    """Reconstruct the first resolving observation and later valid revisions in receive order."""
    history = store._bounds.get(asset, {})
    return tuple(Boundary(*row) for row in settlement_boundaries(
        history.get(start - 1, ()), history.get(end - 1, ()), end * NS))


class ReceiptWindow(WindowSim):
    """Reuse v1 fills and only change result availability and post-close markouts."""

    history: tuple[Boundary, ...]

    def _mid_c(self, t: int, outcome: int) -> float | None:
        if t < self.E_ns:
            return super()._mid_c(t, outcome)
        index = bisect_right(self.history, t, key=lambda b: b.receipt_ns)
        return 100.0 * self.history[index - 1].outcome if index else None

    def _result(self) -> dict:
        if self.history:
            return super()._result()
        return {**window_head(self.wt, self.ref, self.cfg.fair_lag_s, self.cfg.opening),
                "eligible": False, "excluded": "unsettled", "status": "UNMEASURED",
                "stood_down": self.stood_down, "decisions": self.decisions, "n_fills": len(self.fills),
                "contracts": round(sum(f["qty"] for f in self.fills), 6),
                "first_fill_ns": self.first_fill_ns, "final_inventory": round(self.inv, 6),
                "net_usd": None, "net_c": None}


class AdaptedReceiptWindow(ScenarioSim, ReceiptWindow):
    """Use the same executable fixed transforms as paper and the capacity grid."""

    def _result(self) -> dict:
        if not self.history:
            return ReceiptWindow._result(self)
        return super()._result()


def run_windows(genome: Genome, items: Iterable[tuple[WindowTape, WindowRef, tuple[Boundary, ...]]],
                cfg: SimConfig = SimConfig(),
                features_factory: Callable[[Genome, WindowRef, SimConfig], Features] | None = None,
                *, scorer_offset_s: int | None = None) -> Replay:
    replay = Replay()
    policy = AdaptedExecution.for_genome(genome)
    if (policy is None) != (scorer_offset_s is None):
        raise ValueError("an adapted replay requires the frozen scorer cutoff")
    if policy is not None:
        cfg = replace(policy.cfg(cfg), markouts_s=tuple(sorted(set(cfg.markouts_s) | {2, 10})))
    cash: list[tuple[int, int, float]] = []
    spans: list[tuple[int, int | None]] = []
    for tape, ref, history in items:
        close = tape.end * NS
        if any(b.receipt_ns < close for b in history) or any(
            a.receipt_ns >= b.receipt_ns for a, b in zip(history, history[1:])
        ):
            raise ValueError("settlement observations must be ordered and received at or after close")
        if policy is not None and not policy.matches(tape):
            replay.windows.append({**window_head(tape, ref, cfg.fair_lag_s, cfg.opening),
                                   "eligible": False, "excluded": "no_mapped_pmus_contract"})
            continue
        first = history[0] if history else None
        resolved = replace(ref, ptb=first.opening, settle=first.closing) if first else None
        if not first:
            ref = replace(ref, settle=None)
        # Tape quality is independent of whether the payout has arrived.
        grade = resolved or replace(ref, ptb=ref.ptb if ref.ptb is not None else 0.0, settle=0.0)
        why = exclusion(genome, tape, grade, cfg.min_trade_coverage, cfg.max_inferred_share,
                        cfg.max_unidentified_share)
        if why == "stale_rest_diagnostic" and first and resolved is not None:
            features = features_factory(genome, resolved, cfg) if features_factory else None
            sim = ReceiptWindow(genome, tape, resolved, cfg, features=features)
            sim.history = history
            replay.windows.append({**sim.run(), "eligible": False, "excluded": why})
            continue
        if why is not None:
            replay.windows.append({**window_head(tape, resolved or ref, cfg.fair_lag_s, cfg.opening),
                                   "eligible": False, "excluded": why})
            continue

        now = tape.start * NS
        day = tape.start // DAY
        cash = [(tw, d, net) for tw, d, net in cash if d >= day]
        spans = [(a, b) for a, b in spans if b is None or b > now]
        realized = sum(net for tw, d, net in cash if tw <= now and d == day)
        stood_down = realized <= -genome.risk.max_loss_per_day + 1e-12

        def can_open(t: int) -> bool:
            return sum(a <= t and (b is None or t < b) for a, b in spans) < genome.risk.max_open_windows

        use_ref = resolved or ref
        features = features_factory(genome, use_ref, cfg) if features_factory else None
        sim_cls = AdaptedReceiptWindow if policy is not None else ReceiptWindow
        sim = sim_cls(genome, tape, use_ref, cfg, features=features, can_open=can_open, stood_down=stood_down)
        sim.history = history
        if isinstance(sim, AdaptedReceiptWindow):
            sim.outcomes = [(b.receipt_ns, b.outcome) for b in history]
        result = sim.run()
        replay.windows.append(result)
        if result["first_fill_ns"] is not None:
            spans.append((result["first_fill_ns"], first.receipt_ns if first else None))
        if first is None:
            replay.unresolved.append(tape.slug)
            continue
        if scorer_offset_s is not None:
            sample = observe_pmus_window(genome, tape, ref, cfg, offset_s=scorer_offset_s,
                                         settlement_received_ns=first.receipt_ns, outcome=first.outcome)
            if sample is not None:
                replay.observations.append(sample)
        net = result["net_usd"]
        # At exact close retain the v1 convention that an epoch ending at midnight
        # belongs to its market day. A delayed receipt belongs to its receipt day.
        first_day = (tape.end - 1) // DAY if first.receipt_ns == close else first.receipt_ns // (DAY * NS)
        cash.append((first.receipt_ns, first_day, net))
        replay.cash_events.append((tape.slug, first.receipt_ns, net))
        previous = first.outcome
        for revision in history[1:]:
            delta = round(sim.inv * (revision.outcome - previous), 6)
            if delta:
                cash.append((revision.receipt_ns, revision.receipt_ns // (DAY * NS), delta))
                replay.cash_events.append((tape.slug, revision.receipt_ns, delta))
            previous = revision.outcome
    replay.cash_events.sort(key=lambda event: event[1])
    return replay


def code_sha256() -> str:
    digest = hashlib.sha256(bytes.fromhex(v1_code_sha256()))
    root = Path(__file__).parent
    for relative in ("evaluator_v2.py", "lab/pmus_adaptation.py", "lab/pmus_execution.py",
                     "lab/shadow_scenarios.py", "lab/markout.py", "lab/xvenue.py",
                     "paper/watchdog.py", "strategy/shadow_probability.py"):
        digest.update(relative.encode() + b"\0" + (root / relative).read_bytes())
    return digest.hexdigest()


def protocol() -> dict:
    previous = v1.protocol(NAME)
    params = {key: value for key, value in previous.items() if key not in ("code_sha256", "protocol")}
    params["opening"] = {**params["opening"], "choice": "first known source for the whole window; tie: published"}
    params["settlement"] = {"release": "first_resolving_receipt_ns", "corrections": "new_cash_events",
                             "missing": "unmeasured_and_keep_exposure"}
    params["adapted_pmus"] = {"action_policy": FIT_SCHEMA, "settled_marks_s": [2, 10],
                              "execution": "full_l2_book_walk_vwap", "headline_fee": "api_live_rebated",
                              "book_depth": "full_l2", "latency_source": "signed_layer5b_upper_ns"}
    return {"code_sha256": code_sha256(), **params,
            "protocol": {"name": NAME, "version": VERSION, "params_sha256": protocol_digest(params)}}


def protocol_binding() -> dict:
    spec = protocol()
    return {**spec["protocol"], "code_sha256": spec["code_sha256"],
            "params": {key: value for key, value in spec.items() if key not in ("code_sha256", "protocol")}}


def consume_replay_claim(claim: Path, reservation: dict) -> str:
    """Persist the unique start before the first candidate-specific holdout read."""
    from .tape.segment import atomic_write

    raw = _canon({**reservation, "schema": REPLAY_CLAIM})
    atomic_write(claim, raw, replace=False)
    return _sha(raw)


def replay_snapshot(data: Path, lab: Path | None, registration: dict,
                    *, binding: dict | None = None, freeze: Path | None = None,
                    public_key: bytes | None = None, claim: Path | None = None) -> tuple[Replay, dict]:
    """Evaluate a sealed snapshot under the separately versioned registry binding."""
    genome = from_dict(registration["genome"])
    if genome.universe.venue != "pmus":
        raise ValueError("evaluator v2 supports PM US only")
    dates = registration["eval_window"]
    start, end = dates["start_s"], dates["end_s"]
    if not float(start).is_integer() or not float(end).is_integer() or start >= end:
        raise ValueError("v2 evaluation requires a nonempty whole-second interval")
    start, end = int(start), int(end)
    spec = protocol()
    installed = protocol_binding()
    if binding is not None and any(binding.get(k) != installed[k] for k in PROTOCOL_KEYS):
        raise ValueError("evaluation is not bound to the installed v2 evaluator")
    registered = registration.get("evaluation_protocol")
    if registered is not None and registered != spec:
        raise ValueError("installed v2 evaluator differs from the preregistered protocol")
    scorer = None
    adapted = AdaptedExecution.for_genome(genome)
    proofs = {}
    if adapted is not None:
        if binding is None or freeze is None or public_key is None or claim is None:
            raise ValueError("adapted v2 replay needs the signed freeze and durable pre-read claim")
        scorer, manifest, freeze_sha = verify_adaptation(genome, freeze, public_key, (start, end))
        reservation = _json(_read(claim.with_name("replay.reserved.json"), 4096))
        expected = {"schema": REPLAY_RESERVATION, "genome_id": genome.id, "freeze_sha256": freeze_sha,
                    "holdout_range": [start, end], "evaluator_sha256": spec["code_sha256"]}
        if claim.name != "replay.started.json" or any(reservation.get(key) != value for key, value in expected.items()):
            raise ValueError("durable replay reservation does not match the signed freeze and evaluator")
        proofs.update({"pmus_adaptation_freeze_sha256": freeze_sha,
                       "pmus_probability_sha256": scorer.sha256,
                       "pmus_executable_sha256": manifest["genome_sha256"],
                       "pmus_action_policy": FIT_SCHEMA})
    elif any(value is not None for value in (freeze, public_key, claim)):
        raise ValueError("adaptation evidence must refer to an adapted executable")
    if uses_intl(genome) and lab is None:
        raise ValueError("v2 evaluator needs the sealed token map for flow features")
    tokens = lab / "tokens.jsonl" if lab is not None and uses_intl(genome) else None
    paths = v1.evaluation_inputs(data, tokens)
    digests: dict[str, str] = {}
    input_sha, stamps = v1.fingerprint(data, paths, require_binding=True, file_digests=digests)
    v1.verify_hours(data, genome.universe.horizons, start, end, paths, segment_digests=digests)

    cfg = SimConfig(opening="received_raw")
    effective_cfg = adapted.cfg(cfg) if adapted is not None else cfg
    if adapted is not None:
        proofs["pmus_execution_assumptions"] = adapted.assumptions()
    if adapted is not None:
        proofs["pmus_replay_started_sha256"] = consume_replay_claim(claim, reservation)
    store = RefStore(data)
    for asset in genome.universe.assets:
        store.load_boundaries(asset, start - 1, end)
    cache = ScoreCache(data, lab) if tokens is not None and lab is not None else None

    def features(g: Genome, ref: WindowRef, c: SimConfig) -> Features:
        assert cache is not None
        return FlowFeatures(g, ref, c.feature_config(), data, cache, 0)

    def items():
        for tape in iter_windows(data, genome.universe.assets, genome.universe.horizons, start, end,
                                 effective_cfg.depth_levels):
            if cache is not None and not rtds_hours_present(data, tape.start - 120, tape.end):
                tape.stats["rtds_missing"] = True
            yield (tape, store.window_ref(tape.asset, tape.start, tape.end, genome.fair.vol_window_s),
                   boundaries(store, tape.asset, tape.start, tape.end))

    result = run_windows(genome, items(), effective_cfg, features if cache is not None else None,
                         scorer_offset_s=scorer.offset_s if scorer is not None else None)
    if scorer is not None:
        proofs["pmus_observations_sha256"] = _sha(_canon([asdict(row) for row in result.observations]))
    if (v1.evaluation_inputs(data, tokens) != paths or any(v1.stamp(p) != stamps[k] for k, p in paths.items())
            or code_sha256() != spec["code_sha256"]):
        raise ValueError("evaluation input or evaluator changed during replay")
    parity = opening_parity([((w.get("opening") or {}).get("computed"), w.get("ptb")) for w in result.windows],
                            **v1.OPENING_PARITY)
    if not parity["pass"] and not result.unresolved:
        raise ValueError(f"computed opening fails parity with published boundaries: {parity}")
    evidence = {**spec, "input_sha256": input_sha, "files": len(paths), "range": [start, end],
                **({"tokens_sha256": digests["lab/tokens.jsonl"]} if tokens is not None else {}),
                "protocol_unbound": binding is None, "protocol_preregistered": registered is not None,
                "opening_parity": parity, "unsettled_windows": result.unresolved,
                "receipt_cash_events": result.cash_events, **proofs}
    return result, evidence


def evaluate(data: Path, lab: Path | None, registration: dict, *, binding: dict | None = None) -> dict:
    result, evidence = replay_snapshot(data, lab, registration, binding=binding)
    if result.unresolved:
        return {"decision": "UNMEASURED", "p_value": None, "evaluation": evidence}
    summary = verdict(from_dict(registration["genome"]), result.windows, **v1.VERDICT_OPTIONS)
    if summary["p_value"] is None:
        raise ValueError("the v2 replay has too few evaluated windows for a p-value")
    return {**summary, "p_source": "twin-replay", "evaluation": evidence}


def main(argv: list[str] | None = None) -> int:
    """Read-only evaluator entry point for a genome already bound to protocol v2."""
    import argparse
    import orjson
    from .strategy.registry import Registry

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--lab", type=Path)
    parser.add_argument("--registry-root", type=Path, required=True)
    parser.add_argument("--genome", required=True)
    args = parser.parse_args(argv)
    registry = Registry(args.registry_root)
    registration = registry.registration(args.genome)
    binding = registry.protocol_binding(args.genome)
    if registration is None or binding is None or registry.verify():
        parser.error("the genome needs a valid local registration and evaluator v2 binding")
    result = evaluate(args.data, args.lab, registration, binding=binding)
    print(orjson.dumps(result, option=orjson.OPT_INDENT_2).decode())
    return 1 if result["decision"] == "UNMEASURED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
