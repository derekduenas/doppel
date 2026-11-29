"""Export sealed forward replay evidence and the complete Shadow trial inventory."""

from __future__ import annotations

import argparse
from dataclasses import asdict, replace
import hashlib
import os
import sys
import tempfile
import time
from pathlib import Path

import orjson

from ..paper.epoch import _book_complete
from ..strategy.genome import Genome, from_dict
from ..strategy.registry import Registry, git_sha
from ..strategy.shadow_admission import (
    MAX_ARTIFACT_BYTES, _canon, _hex, _json, _num, _read, _sha, simulation_digest,
)
from ..tape.segment import atomic_write, sync_directory
from ..twin.cli import code_sha256
from ..twin.engine import SimConfig, exclusion
from ..twin.evaluate import VERDICT_OPTIONS, evaluation_inputs, fingerprint, replay_snapshot, stamp, verify_hours
from ..twin.features import RefStore
from ..twin.flowfeat import rtds_hours_present, uses_intl
from ..twin.tape import NS, iter_windows
from ..twin.verdict import verdict
from .promotion import ABSTENTION_PLAN_SCHEMA, ABSTENTION_PROOF_SCHEMA, PBO_S
from .pmus_adaptation import HeldOutReplay, Sample
from .pmus_execution import AdaptedExecution
from .shadow_scenarios import replay_scenarios
from .shadow_trial_ledger import REPLAY_ABSTENTION, TrialLedger, read_plan, registered_no_entry

RUN_SCHEMA = "doppel.shadow-replay-run-spec/v1"
V2_RUN_SCHEMA = "doppel.shadow-replay-run-spec/v2"
POLICY_SCHEMA = "doppel.shadow-fixed-abstention/v1"
ABSTENTION_MAX_BOOK_AGE_NS = 3 * NS
WINDOW_POLICY = {
    "schema": "doppel.shadow-window-policy/v2",
    "no_entry": "complete_contiguous_panel_with_observed_decisions_and_no_attempts",
    "eligibility": "canonical_twin_on_preregistered_panel_trial",
    "missing_returns": "reject_unaligned",
    "abstention_max_book_age_ns": ABSTENTION_MAX_BOOK_AGE_NS,
}
SCENARIO_POLICY = {
    "schema": "doppel.shadow-scenario-policy/v2",
    "settlement": "received_boundary_revisions",
    "order_fee_cap": "half_even_cumulative_exact",
    "fees": {"api_live_rebated": [0.0695, 0.70], "api_base_0695": [0.0695, 0.0], "maker_0": [0.0, 0.0]},
    "sizes": [25, 100, 500],
    "depth": "full_sealed_l2",
    "maker": "pessimistic_l2_fifo",
    "completion": "full_requested_entry_or_quote",
}
V2_WINDOW_POLICY = {**WINDOW_POLICY, "eligibility": "evaluator_v2_on_preregistered_panel_trial"}
V2_SCENARIO_POLICY = {**SCENARIO_POLICY, "settlement": "evaluator_v2_boundary_history",
                      "adaptation": "signed_pmus_fixed_transforms",
                      "fees": {**SCENARIO_POLICY["fees"], "gateway_0095": [0.095, 0.0]}}


def _digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _local_reference(root: Path, reference: object, expected: str) -> bytes:
    if not isinstance(reference, dict) or reference.get("sha256") != expected:
        raise ValueError("reference differs from the preregistered digest")
    name = reference.get("path")
    if not isinstance(name, str) or not name or Path(name).is_absolute() or ".." in Path(name).parts:
        raise ValueError("evidence requires a relative path under the run spec directory")
    path = root / name
    if not path.resolve().is_relative_to(root):
        raise ValueError("evidence path escapes the run spec directory")
    raw = _read(path)
    if _sha(raw) != expected:
        raise ValueError("trial source file hash mismatch")
    return raw


def _run_spec(path: Path, spec_sha: str, plan_sha: str, commit: str) -> dict:
    raw = _read(path)
    if not _hex(spec_sha) or _sha(raw) != spec_sha:
        raise ValueError("run spec differs from its independently pinned SHA-256")
    spec = _json(raw)
    v2 = spec.get("schema") == V2_RUN_SCHEMA
    if v2:
        from ..evaluator_v2 import code_sha256 as evaluator_sha256
    else:
        evaluator_sha256 = code_sha256
    span = spec.get("forward_range_s")
    release = git_sha()
    if (spec.get("schema") not in (RUN_SCHEMA, V2_RUN_SCHEMA) or not _hex(spec.get("run_id"))
            or not isinstance(spec.get("family"), str) or not spec["family"].strip()
            or not _hex(plan_sha) or spec.get("plan_sha256") != plan_sha
            or not _hex(commit, 40) or release != {"sha": commit, "dirty": False}
            or spec.get("commit_sha") != commit or spec.get("scoring_sha256") != evaluator_sha256()
            or not _hex(spec.get("simulation_sha256"))
            or spec.get("window_policy_sha256") != _sha(_canon(V2_WINDOW_POLICY if v2 else WINDOW_POLICY))
            or spec.get("scenario_policy_sha256") != _sha(_canon(V2_SCENARIO_POLICY if v2 else SCENARIO_POLICY))
            or not isinstance(span, list) or len(span) != 2 or any(type(t) is not int for t in span)
            or not 0 < span[0] < span[1] <= time.time()):
        raise ValueError("run spec release, protocol, policies or closed forward interval differ")
    return spec


def _attempts(spec: dict, plan: dict) -> list[dict]:
    attempts = spec.get("attempts")
    if not isinstance(attempts, list) or len(attempts) != len(plan["attempts"]):
        raise ValueError("run spec must cover every planned trial")
    for item, identity in zip(attempts, plan["attempts"], strict=True):
        digest = _sha(_canon([spec["run_id"], identity["genome_id"], identity["subject_id"], identity["variant_id"]]))
        fields = {"trial_id", "variant"}
        if identity["trial_id"] in plan["abstentions"]:
            fields.add("policy")
        elif spec["schema"] == V2_RUN_SCHEMA and isinstance(item, dict) and "freeze" in item:
            fields.add("freeze")
        if (not isinstance(item, dict) or set(item) != fields
                or item.get("trial_id") != identity["trial_id"] or identity["trial_id"] != digest):
            raise ValueError("run spec does not match the ordered, unique trial identities")
    return attempts


def _registration(registry: Registry, records: list[dict], spec: dict, genome_id: str) -> tuple[Genome, dict, dict, SimConfig]:
    reg = registry.registration(genome_id)
    bound = registry.protocol_binding(genome_id)
    binding_record = next((r for r in records if r.get("kind") == "protocol" and genome_id in r["genome_ids"]), None)
    if reg is None or bound is None or binding_record is None or reg["family"] != spec["family"]:
        raise ValueError("trial has no preregistered family and evaluation protocol")
    span = [reg["eval_window"]["start_s"], reg["eval_window"]["end_s"]]
    config = SimConfig(**bound["params"]["simulation"])
    if (span != spec["forward_range_s"] or reg["tw"] >= span[0] * NS or binding_record["tw"] >= span[0] * NS
            or bound["code_sha256"] != spec["scoring_sha256"]
            or simulation_digest(config) != spec["simulation_sha256"]):
        raise ValueError("trial registration differs from the sealed interval or simulation")
    genome = from_dict(reg["genome"])
    if genome.universe.venue != "pmus" or len(genome.universe.assets) != 1 or len(genome.universe.horizons) != 1:
        raise ValueError("canonical replay requires a single PM US asset and horizon")
    return genome, reg, bound, config


def _v2_receipt_history(store, ref):
    from ..evaluator_v2 import boundaries

    history = boundaries(store, ref.asset, ref.start, ref.end)
    if not history:
        return replace(ref, settle=None), []
    return (replace(ref, ptb=history[0].opening, settle=history[0].closing),
            [(item.receipt_ns, item.outcome) for item in history])


def _panel(data: Path, genome: Genome, start: int, end: int, cfg: SimConfig, *,
           evaluator_v2: bool = False) -> tuple[list[tuple[int, int]], bool]:
    """Fix the common eligibility grid from source observations before running any policy."""
    store = RefStore(data)
    asset = genome.universe.assets[0]
    store.load_boundaries(asset, start - 1, end)
    windows = []
    complete = True
    policy = AdaptedExecution.for_genome(genome) if evaluator_v2 else None
    cfg = policy.cfg(cfg) if policy is not None else cfg
    for window in iter_windows(data, genome.universe.assets, genome.universe.horizons, start, end, cfg.depth_levels):
        if policy is not None and not policy.matches(window):
            continue
        ref = store.window_ref(asset, window.start, window.end, genome.fair.vol_window_s)
        if evaluator_v2:
            ref, _ = _v2_receipt_history(store, ref)
        if uses_intl(genome) and not rtds_hours_present(data, window.start - 120, window.end):
            window.stats["rtds_missing"] = True
        if exclusion(genome, window, ref, cfg.min_trade_coverage, cfg.max_inferred_share,
                     cfg.max_unidentified_share) is None:
            windows.append((window.start, window.end))
            complete = complete and _book_complete(window, ABSTENTION_MAX_BOOK_AGE_NS)
    if len(windows) < 2 * PBO_S or any(left[1] > right[0] for left, right in zip(windows, windows[1:])):
        raise ValueError("preregistered panel does not contain at least 32 nonoverlapping eligible windows")
    span = windows[0][1] - windows[0][0]
    complete = complete and windows == [(t, t + span) for t in range(start, end, span)]
    return windows, complete


def _publish(path: Path, raw: bytes, *, bounded: bool = False) -> str:
    if bounded and len(raw) > MAX_ARTIFACT_BYTES:
        raise ValueError("evidence exceeds the admission artifact size limit")
    try:
        atomic_write(path, raw, replace=False)
    except FileExistsError:
        if path.is_symlink() or path.read_bytes() != raw:
            raise ValueError(f"previous {path.name} differs from the reproduced artifact") from None
    return _sha(raw)


def _candidate(data: Path, lab: Path | None, genome: Genome, start: int, end: int, cfg: SimConfig,
               windows: list[tuple[int, int]], output: Path, replay: dict, *,
               evaluator_v2: bool = False, observations: list | None = None) -> dict:
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    probability = {}
    if observations is not None:
        raw = _canon([asdict(row) for row in observations])
        if _sha(raw) != replay["verdict"]["evaluation"]["pmus_observations_sha256"]:
            raise ValueError("holdout observations differ from the v2 replay")
        probability["pmus_observations_sha256"] = _publish(output / "probability-observations.json", raw, bounded=True)
    with tempfile.NamedTemporaryFile(dir=output) as trace:
        def append_trace(row: dict) -> None:
            trace.write(_canon(row) + b"\n")

        scenarios, diagnostics = replay_scenarios(
            data, lab, genome, start, end, cfg, windows, trace=append_trace,
            **({"receipt_history": _v2_receipt_history} if evaluator_v2 else {}),
        )
        trace.flush()
        os.fsync(trace.fileno())
        trace_sha = _digest(Path(trace.name))
        target = output / "scenario-trace.jsonl"
        try:
            os.link(trace.name, target, follow_symlinks=False)
        except FileExistsError:
            if target.is_symlink() or _digest(target) != trace_sha:
                raise ValueError("previous trace differs from the reproduced artifact") from None
        sync_directory(output)
    diag_sha = _publish(output / "scenarios.json", _canon(diagnostics) + b"\n")
    replay = {**replay, "scenarios": scenarios, "scenario_trace_sha256": trace_sha,
              "scenario_diagnostics_sha256": diag_sha}
    replay_sha = _publish(output / "replay.json", _canon(replay) + b"\n", bounded=True)
    return {"replay_sha256": replay_sha, "scenario_trace_sha256": trace_sha,
            "scenario_diagnostics_sha256": diag_sha, **probability}


def _recorded_result(records: list[dict], genome_id: str, expected: dict, span: list[int]) -> dict:
    result = next((r for r in records if r.get("kind") == "result" and r.get("genome_id") == genome_id
                   and r.get("binding") is True), None)
    if (result is None or result.get("protocol_unbound") is not False
            or result.get("data_range") != span or result.get("verdict") != expected):
        raise ValueError("the first binding registry result does not reproduce from the sealed replay")
    return result


def load_exported_holdout(candidate: Path, bundle: Path) -> HeldOutReplay:
    """Load materialized v2 observations for one-shot scoring without opening market tape."""
    raw_replay = _read(candidate / "replay.json")
    if raw_replay != _read(bundle / "replay.json"):
        raise ValueError("published holdout replay differs from the signed bundle input")
    evaluation = _json(raw_replay)["verdict"]["evaluation"]
    raw = _read(candidate / "probability-observations.json")
    if _sha(raw) != evaluation["pmus_observations_sha256"]:
        raise ValueError("materialized holdout observations differ from the v2 replay")
    rows = orjson.loads(raw)
    if not isinstance(rows, list) or _canon(rows) != raw:
        raise ValueError("expected the canonical v2 observation panel")
    return HeldOutReplay([Sample(**row) for row in rows], bundle, _sha(_canon(evaluation["simulation"])))


def _abstention(root: Path, source: dict, policy_sha: str, input_sha: str, windows: list[tuple[int, int]],
                complete: bool, identity: dict) -> dict:
    policy = _json(_local_reference(root, source["policy"], policy_sha))
    if (policy.get("schema") != POLICY_SCHEMA or policy.get("entry_policy") != "always_abstain"
            or policy.get("subject_id") != identity["subject_id"] or policy.get("variant_id") != identity["variant_id"]
            or not _hex(policy.get("fit_evidence_sha256")) or not complete):
        raise ValueError("abstention lacks a pinned no-entry policy or a fully observed forward panel")
    _local_reference(root, policy.get("fit_evidence"), policy["fit_evidence_sha256"])
    return {"schema": ABSTENTION_PROOF_SCHEMA, "policy_sha256": policy_sha, "input_sha256": input_sha,
            "windows_sha256": _sha(_canon(windows)), "observed_windows": len(windows), "entry_attempts": 0}


def verified_no_entry(rows: list[dict]) -> bool:
    """Only observed decision windows, with neither taker nor maker entry activity."""
    for row in rows:
        if (row.get("eligible") is not True or row.get("stood_down") is not False
                or type(row.get("decisions")) is not int or row["decisions"] <= 0
                or row.get("n_fills") != 0 or row.get("net_c") != 0):
            return False
        for field, counters in (("taker", ("attempts", "no_book", "risk_blocked", "empty_side")),
                                ("maker", ("placed", "post_only_rejects", "no_book_rejects", "closed", "self_cross", "no_fair"))):
            stats = row.get(field) or {}
            if any(type(stats.get(k)) is not int or stats[k] != 0 for k in counters):
                return False
    return bool(rows)


def _window_rows(rows: list[dict], grid: list[tuple[int, int]]) -> tuple[list[dict], list[float]]:
    output, eligible, returns = [], [], []
    for row in rows:
        keys = ("slug", "asset", "horizon", "start", "end", "eligible", "excluded")
        output.append({key: row.get(key) for key in keys})
        if row["eligible"]:
            net = row["net_c"]
            if not _num(net):
                raise ValueError("canonical replay has an invalid eligible window return")
            eligible.append((row["start"], row["end"]))
            returns.append(net)
            output[-1]["net_c"] = net
    if eligible != grid:
        raise ValueError("trial's canonical eligible windows differ from the preregistered panel")
    return output, returns


def _refusal(exc: Exception, roots: dict[str, Path]) -> str:
    message = str(exc)
    for name, path in sorted(roots.items(), key=lambda item: -len(str(item[1]))):
        message = message.replace(str(path), name)
    return f"{type(exc).__name__}: {message}"[:1000]


def _reserve_v2(spec, spec_sha, root, registry, records, plan, attempts, public_key, journal):
    """Verify each signed freeze and persist a retryable, content-bound reservation."""
    from .. import evaluator_v2 as v2

    if journal is None or public_key is None or len(public_key) != 32:
        raise ValueError("v2 export requires the independently controlled replay journal and operator key")
    root = root.resolve()
    range_s = spec["forward_range_s"]
    seals = {}
    for identity, source in zip(plan["attempts"], attempts, strict=True):
        if identity["trial_id"] in plan["abstentions"]:
            continue
        genome, _, bound, _ = _registration(registry, records, spec, identity["genome_id"])
        if bound != v2.protocol_binding():
            raise ValueError("v2 trial is not bound to the installed evaluator")
        if genome.id in seals:
            raise ValueError("duplicate v2 attempt for one genome")
        reference = source.get("freeze")
        if AdaptedExecution.for_genome(genome) is None:
            if reference is not None:
                raise ValueError("unadapted trial cannot use a PM US freeze")
            seals[genome.id] = None
            continue
        if not isinstance(reference, dict) or set(reference) != {"path", "sha256"}:
            raise ValueError("adapted v2 trial requires a pinned signed freeze directory")
        name = reference["path"]
        if not isinstance(name, str) or not name or Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError("signed freeze must be under the sealed run-spec directory")
        freeze = (root / name).resolve()
        if not freeze.is_relative_to(root):
            raise ValueError("signed freeze escapes the sealed run-spec directory")
        _, _, digest = v2.verify_adaptation(genome, freeze, public_key, tuple(range_s))
        if digest != reference["sha256"]:
            raise ValueError("signed freeze differs from the preregistered trial input")
        seals[genome.id] = (freeze, digest, identity["trial_id"])

    journal.mkdir(parents=True, exist_ok=True, mode=0o700)
    sources = {}
    for genome_id, sealed in seals.items():
        if sealed is None:
            continue
        freeze, digest, trial_id = sealed
        destination = journal / genome_id
        if destination.is_symlink():
            raise ValueError("v2 replay journal entries cannot be symbolic links")
        destination.mkdir(mode=0o700, exist_ok=True)
        sync_directory(journal)
        claim = destination / "replay.started.json"
        reservation = {"schema": v2.REPLAY_RESERVATION, "genome_id": genome_id,
                       "freeze_sha256": digest, "holdout_range": range_s,
                       "evaluator_sha256": spec["scoring_sha256"], "run_spec_sha256": spec_sha,
                       "plan_sha256": spec["plan_sha256"], "trial_id": trial_id}
        reserved = destination / "replay.reserved.json"
        raw = _canon(reservation)
        try:
            atomic_write(reserved, raw, replace=False)
        except FileExistsError:
            if _read(reserved, 4096) != raw:
                raise ValueError("v2 replay reservation belongs to a different sealed run") from None
        if os.path.lexists(claim) and _read(claim, 4096) != _canon({**reservation, "schema": v2.REPLAY_CLAIM}):
            raise ValueError("v2 replay start differs from its sealed reservation")
        sources[genome_id] = {"public_key": public_key, "freeze": freeze, "claim": claim}
    return sources


def export_run(run_spec: Path, run_spec_sha256: str, plan_file: Path, plan_sha256: str,
               data: Path, lab: Path | None, registry_root: Path, commit_sha: str, out: Path, *,
               public_key: bytes | None = None, replay_journal: Path | None = None) -> dict:
    """Replay a preregistered family and publish only exact, hash-bound evidence."""
    spec = _run_spec(run_spec, run_spec_sha256, plan_sha256, commit_sha)
    v2 = spec["schema"] == V2_RUN_SCHEMA
    if v2:
        from .. import evaluator_v2 as v2_module
        if (out / "trials.json").exists():
            raise ValueError("v2 replay run is already complete")
    elif public_key is not None or replay_journal is not None:
        raise ValueError("v1 replay does not take v2 approval or one-shot settings")
    start, end = spec["forward_range_s"]
    plan = read_plan(plan_file, plan_sha256, spec["family"], start)
    if plan["schema"] != ABSTENTION_PLAN_SCHEMA:
        raise ValueError("the exporter requires a v2 preregistered trial plan")
    attempts = _attempts(spec, plan)
    registry = Registry(registry_root)
    registry_bytes = _read(registry.path)
    if errors := registry.verify():
        raise ValueError(f"registry integrity failed: {errors[0]}")
    records = registry.records()
    family = {r["genome_id"] for r in records if r.get("kind") == "register" and r.get("family") == spec["family"]}
    executable = {r["genome_id"] for r in plan["attempts"] if r["trial_id"] not in plan["abstentions"]}
    abstained = {r["genome_id"] for r in plan["attempts"] if r["trial_id"] in plan["abstentions"]}
    if not family or not family <= executable or abstained & family:
        raise ValueError("planned executable trials must cover the complete registered family")
    panel = next((r for r in plan["attempts"] if r["trial_id"] == spec.get("panel_trial_id")
                  and r["trial_id"] not in plan["abstentions"]), None)
    if panel is None:
        raise ValueError("run spec requires a preregistered executable panel trial")
    panel_genome, _, _, panel_cfg = _registration(registry, records, spec, panel["genome_id"])
    intl = uses_intl(panel_genome)
    if intl and lab is None:
        raise ValueError("frozen lab token map required for this panel")
    v2_sources = (_reserve_v2(spec, run_spec_sha256, run_spec.parent, registry, records, plan, attempts,
                              public_key, replay_journal) if v2 else {})
    tokens = lab / "tokens.jsonl" if intl and lab is not None else None
    paths = evaluation_inputs(data, tokens)
    digests: dict[str, str] = {}
    input_sha, stamps = fingerprint(data, paths, require_binding=True, file_digests=digests)
    verify_hours(data, panel_genome.universe.horizons, start, end, paths, segment_digests=digests)
    windows, complete = _panel(data, panel_genome, start, end, panel_cfg,
                               **({"evaluator_v2": True} if v2 else {}))
    registry_sha = _sha(registry_bytes)
    # Canonical result publication extends the chain during v2. Keep the ledger
    # context stable across those appends while pinning the preregistrations.
    prereg_sha = _sha(_canon([r for r in records if r["kind"] != "result"])) if v2 else registry_sha
    context = _sha(_canon([run_spec_sha256, plan_sha256, input_sha, prereg_sha]))

    def check_sources() -> None:
        if (_digest(registry.path) != registry_sha
                or (v2_module.code_sha256() if v2 else code_sha256()) != spec["scoring_sha256"]
                or evaluation_inputs(data, tokens) != paths or any(stamp(path) != stamps[key] for key, path in paths.items())):
            raise ValueError("sealed sources changed during replay")

    def record(identity: dict, source: dict) -> tuple[str, list[float] | None, str, dict]:
        nonlocal registry_sha
        evidence = {"input_sha256": input_sha, "variant_sha256": identity["variant_id"]}
        trial = identity["trial_id"]
        roots = {"TAPE": data.resolve(), "OUTPUT": out.resolve(), "SPEC": run_spec.parent.resolve(),
                 "REGISTRY": registry_root.resolve()}
        proof = v2_sources.get(identity["genome_id"])
        if v2 and ((proof and os.path.lexists(proof["claim"])) or any(
                r.get("kind") == "result" and r.get("binding") is True
                and r.get("genome_id") == identity["genome_id"] for r in records)):
            return "ERROR", None, "interrupted or previously consumed holdout; replay forbidden", evidence
        try:
            _local_reference(run_spec.parent.resolve(), source["variant"], identity["variant_id"])
            if trial in plan["abstentions"]:
                proof = _abstention(run_spec.parent.resolve(), source, plan["abstentions"][trial], input_sha,
                                    windows, complete, identity)
                return "ABSTAIN", [0.0] * len(windows), "verified_fixed_no_entry", {**evidence, "abstention": proof}
            genome, reg, bound, config = _registration(registry, records, spec, identity["genome_id"])
            if (genome.universe.assets != panel_genome.universe.assets
                    or genome.universe.horizons != panel_genome.universe.horizons or uses_intl(genome) != intl):
                raise ValueError("trial differs from the common market universe or snapshot source set")
            observations = None
            if v2:
                resolved, evaluation = v2_module.replay_snapshot(data, lab, reg, binding=bound,
                                                                 **(proof or {}))
                if resolved.unresolved:
                    raise ValueError("v2 holdout has unsettled receipt-clock windows")
                rows = resolved.windows
                if genome.id in v2_sources:
                    observations = resolved.observations
            else:
                rows, evaluation = replay_snapshot(data, lab, reg, binding=bound)
            if evaluation.get("input_sha256") != input_sha:
                raise ValueError("canonical evaluator used different sealed inputs")
            window_rows, returns = _window_rows(rows, windows)
            reconstructed = {**verdict(genome, rows, **VERDICT_OPTIONS), "p_source": "twin-replay", "evaluation": evaluation}
            if v2:
                check_sources()
                result = registry.record_result(genome.id, reconstructed, (start, end))
                current = _read(registry.path)
                if (not result.get("binding") or registry.records() != [*records, result] or registry.verify()
                        or _read(registry.path) != current):
                    raise ValueError("registry changed while publishing the one-shot v2 result")
                registry_sha = _sha(current)
                records.append(result)
            else:
                result = _recorded_result(records, genome.id, reconstructed, spec["forward_range_s"])
        except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
            if proof and not os.path.lexists(proof["claim"]):
                raise
            return "ERROR", None, _refusal(exc, roots), evidence
        evidence["registry_result_sha256"] = result["hash"]
        if complete and registered_no_entry(reconstructed, len(windows)) and verified_no_entry(rows):
            proof = {"schema": REPLAY_ABSTENTION, "input_sha256": input_sha, "genome_id": genome.id,
                     "panel": [[w["start"], w["end"], w["decisions"], 0, 0] for w in rows]}
            return "ABSTAIN", returns, "verified_replay_no_entry", {**evidence, "abstention": proof}
        if reconstructed["decision"] != "PASS":
            return "FAIL", returns, reconstructed["decision"], evidence

        replay = {"schema": "doppel.shadow-replay/v1", "genome_id": genome.id, "trial_id": trial,
                  "commit_sha": commit_sha, "run_spec_sha256": run_spec_sha256,
                  "verdict": result["verdict"], "windows": window_rows}
        try:
            candidate = _candidate(data, lab, genome, start, end, config, windows, out / "candidates" / trial, replay,
                                   **({"evaluator_v2": True, "observations": observations} if v2 else {}))
        except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
            return "PASS", returns, f"scenario_unavailable: {_refusal(exc, roots)}", evidence
        return "PASS", returns, "binding_pass", {**evidence, **candidate}

    with TrialLedger(out, plan, plan_sha256, windows, context) as ledger:
        check_sources()
        done = len(ledger.rows)
        for identity, source in zip(plan["attempts"][done:], attempts[done:], strict=True):
            ledger.begin(identity)
            disposition, returns, reason, evidence = record(identity, source)
            check_sources()
            ledger.finish(identity, disposition=disposition, returns_c=returns, reason=reason, evidence=evidence)
        rows = ledger.rows
        candidates = []
        for row in rows:
            if "replay_sha256" in row:
                dest = out / "candidates" / row["trial_id"]
                proofs = [("replay.json", "replay_sha256"), ("scenarios.json", "scenario_diagnostics_sha256"),
                          ("scenario-trace.jsonl", "scenario_trace_sha256")]
                if "pmus_observations_sha256" in row:
                    proofs.append(("probability-observations.json", "pmus_observations_sha256"))
                for filename, field in proofs:
                    path = dest / filename
                    if path.is_symlink() or _digest(path) != row[field]:
                        raise ValueError(f"completed trial output differs from its checkpoint: {filename}")
                candidates.append({"trial_id": row["trial_id"], "replay_sha256": row["replay_sha256"]})
        closed = ledger.publish()
        status = ("REJECT_INCOMPLETE_LEDGER" if any(row["disposition"] == "ERROR" for row in rows)
                  else "READY" if candidates else "NO_CANDIDATE")
        receipt = {"schema": "doppel.shadow-replay-run-receipt/v1", "status": status, "run_spec_sha256": run_spec_sha256,
                   "plan_sha256": plan_sha256, "commit_sha": commit_sha, "scoring_sha256": spec["scoring_sha256"],
                   "registry_sha256": registry_sha, "input_sha256": input_sha, "n_trials": len(rows),
                   "windows": len(windows), "trial_head_sha256": closed["trials"][-1]["sha256"],
                   "trial_ledger_sha256": _digest(out / "trials.json"), "candidates": candidates,
                   "dispositions": {name: sum(row["disposition"] == name for row in rows)
                                    for name in ("PASS", "FAIL", "ABSTAIN", "ERROR")}}
        _publish(out / "run-receipt.json", _canon(receipt) + b"\n", bounded=True)
    return receipt


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="doppel promote replay-export", description=__doc__)
    for name in ("run-spec", "plan", "data", "registry-root", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--lab", type=Path)
    parser.add_argument("--replay-journal", type=Path)
    parser.add_argument("--public-key-hex")
    for name in ("run-spec-sha256", "plan-sha256", "commit-sha"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args(argv)
    try:
        receipt = export_run(args.run_spec, args.run_spec_sha256, args.plan, args.plan_sha256, args.data,
                             args.lab, args.registry_root, args.commit_sha, args.out, replay_journal=args.replay_journal,
                             public_key=bytes.fromhex(args.public_key_hex) if args.public_key_hex is not None else None)
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        print(f"REFUSED {exc}", file=sys.stderr)
        return 2
    print(_canon(receipt).decode())
    return 2 if receipt["status"] == "REJECT_INCOMPLETE_LEDGER" else 0
