from dataclasses import replace
from pathlib import Path

import orjson
import pytest

from doppel import cli
from doppel.lab import promotion, shadow_replay_export as exporter
from doppel.lab.shadow_bundle import build_shadow_bundle
from doppel.strategy.shadow_admission import FEE_GRID, SIGNATURE_DOMAIN, SIZES, admit_shadow, simulation_digest
from doppel.twin.evaluate import stamp
from test_shadow_admission import Bundle, encode, label, write


class RunFixture:
    """Keep the real registry, ledger, signing and admission path and replace tape playback."""

    def __init__(self, root: Path, monkeypatch, *, zero_activity=False):
        base = root / "base"
        base.mkdir()
        self.bundle = Bundle(base)
        b = self.bundle
        evaluation = b.replay["verdict"]["evaluation"]
        self.input_sha = evaluation["input_sha256"]
        self.data = root / "sealed"
        self.data.mkdir()
        part = self.data / "attested-input"
        part.write_bytes(b"fixture input")
        self.plan_file = root / "plan.json"
        self.spec_file = root / "run.json"
        self.out = root / "output"
        windows = [(row["start"], row["end"]) for row in b.replay["windows"]]
        monkeypatch.setattr(exporter, "git_sha", lambda: {"sha": b.commit, "dirty": False})
        monkeypatch.setattr(exporter, "evaluation_inputs", lambda *args: {"attested-input": part})
        monkeypatch.setattr(exporter, "fingerprint", lambda *args, **kwargs: (
            self.input_sha, {"attested-input": stamp(part)},
        ))
        monkeypatch.setattr(exporter, "verify_hours", lambda *args, **kwargs: None)
        monkeypatch.setattr(exporter, "_panel", lambda *args: (windows, True))
        alt = b.plan["attempts"][1]["genome_id"]
        failed = {**b.replay["verdict"], "decision": "CONTINUE"}
        if zero_activity:
            failed.update(windows_evaluated=len(windows), windows_traded=0, contracts=0,
                          taker={"attempts": 0}, maker={"placed": 0})
        b.registry.record_result(alt, failed, (b.start, b.end))
        base_rows = b.replay["windows"]
        fail_rows = [{**row, "net_c": row["net_c"] - 1} for row in base_rows]
        monkeypatch.setattr(exporter, "replay_snapshot", lambda data, lab, reg, **kwargs: (
            base_rows if reg["genome_id"] == b.genome.id else fail_rows, evaluation,
        ))
        monkeypatch.setattr(exporter, "verdict", lambda genome, rows, **kwargs: {
            k: v for k, v in (b.replay["verdict"] if genome.id == b.genome.id else failed).items()
            if k not in ("p_source", "evaluation")
        })

        def scenarios(data, lab, genome, start, end, config, grid, *, trace):
            assert tuple(grid) == tuple(windows)
            trace({"window": grid[0], "filled_qty": 25})
            return b.replay["scenarios"], {"fixture_scenarios": len(b.replay["scenarios"])}

        monkeypatch.setattr(exporter, "replay_scenarios", scenarios)
        self.attempts = []
        plan_rows = []
        run_id = label("registered run")
        for index, genome_id in enumerate((b.genome.id, alt, label("non-executable slot"))):
            name = f"variant-{index}.json"
            variant = write(root / name, {"selected_during_development": index})
            subject = label(f"wallet-{index}")
            trial_id = exporter._sha(encode([run_id, genome_id, subject, variant]))
            plan_rows.append({"trial_id": trial_id, "genome_id": genome_id, "subject_id": subject, "variant_id": variant})
            self.attempts.append({"trial_id": trial_id, "variant": {"path": name, "sha256": variant}})
        fit_sha = write(root / "fit.json", {"verdict": "NOT_IDENTIFIED"})
        policy_sha = write(root / "abstention.json", {
            "schema": exporter.POLICY_SCHEMA, "entry_policy": "always_abstain", "subject_id": plan_rows[-1]["subject_id"],
            "variant_id": plan_rows[-1]["variant_id"], "fit_evidence_sha256": fit_sha,
            "fit_evidence": {"path": "fit.json", "sha256": fit_sha},
        })
        self.attempts[-1]["policy"] = {"path": "abstention.json", "sha256": policy_sha}
        self.plan_sha = write(self.plan_file, {**b.plan, "schema": promotion.ABSTENTION_PLAN_SCHEMA, "attempts": plan_rows,
                                               "abstentions": {plan_rows[-1]["trial_id"]: policy_sha}})
        self.spec_sha = write(self.spec_file, {
            "schema": exporter.RUN_SCHEMA, "run_id": run_id, "family": "fixture", "plan_sha256": self.plan_sha,
            "commit_sha": b.commit, "scoring_sha256": evaluation["code_sha256"], "simulation_sha256": simulation_digest(b.cfg),
            "forward_range_s": [b.start, b.end], "panel_trial_id": plan_rows[0]["trial_id"],
            "window_policy_sha256": exporter._sha(encode(exporter.WINDOW_POLICY)),
            "scenario_policy_sha256": exporter._sha(encode(exporter.SCENARIO_POLICY)), "attempts": self.attempts,
        })
        self.replay = self.out / "candidates" / plan_rows[0]["trial_id"] / "replay.json"

    def args(self):
        return [self.spec_file, self.spec_sha, self.plan_file, self.plan_sha, self.data, None,
                self.bundle.registry.root, self.bundle.commit, self.out]

    def run(self):
        return exporter.export_run(*self.args())


def test_export_promote_sign_admit_with_failed_and_abstained_variants(tmp_path, monkeypatch):
    run = RunFixture(tmp_path, monkeypatch)
    b = run.bundle
    assert cli.main(["promote", "replay-export", "--run-spec", str(run.spec_file), "--run-spec-sha256", run.spec_sha,
                     "--plan", str(run.plan_file), "--plan-sha256", run.plan_sha, "--data", str(run.data),
                     "--registry-root", str(b.registry.root), "--commit-sha", b.commit, "--out", str(run.out)]) == 0
    receipt_path = run.out / "run-receipt.json"
    receipt = orjson.loads(receipt_path.read_bytes())
    assert receipt["status"] == "READY"
    assert receipt["dispositions"] == {"PASS": 1, "FAIL": 1, "ABSTAIN": 1, "ERROR": 0}
    ledger_path = run.out / "trials.json"
    ledger = orjson.loads(ledger_path.read_bytes())
    assert ledger["trials"][-1]["abstention"]["input_sha256"] == run.input_sha
    assert ledger["trials"][-1]["returns_c"] == [0.0] * 48
    replay = orjson.loads(run.replay.read_bytes())
    assert replay["verdict"] == b.replay["verdict"]
    assert {(row["fee_tier"], row["size"]) for row in replay["scenarios"]} == {
        (name, size) for name in FEE_GRID for size in SIZES
    }
    assert replay["scenario_trace_sha256"] == exporter._digest(run.replay.with_name("scenario-trace.jsonl"))
    before = receipt_path.read_bytes(), ledger_path.read_bytes(), run.replay.read_bytes()
    assert run.run() == receipt
    assert (receipt_path.read_bytes(), ledger_path.read_bytes(), run.replay.read_bytes()) == before

    report_dir = tmp_path / "promotion"
    assert promotion.main(["--results", str(run.replay), "--trials", str(ledger_path), "--out", str(report_dir)]) == 0
    (report_dir / "plan.json").write_bytes(run.plan_file.read_bytes())
    gates = tmp_path / "gates"
    gates.mkdir()
    write(gates / "gates.json", {"gates": {name: b.gates["gates"][name] for name in (
        "paper_replay_slippage", "residual_correlation",
    )}})
    write(gates / "maker.json", {**b.maker, "replay_sha256": exporter._digest(run.replay)})
    write(gates / "probability.json", {
        "schema": "doppel.shadow-probability/v1", "genome_id": b.genome.id, "offset_s": 60,
        "fit_end_ns": (b.start - 60) * 10**9, "fit_sha256": label("development calibration"),
        "intercept": 0, "weights": {"fair_up": 1},
    })
    trust = replace(b.trust, plan_sha256=run.plan_sha)
    bundle = build_shadow_bundle(report_dir, run.replay, ledger_path, gates / "gates.json", genome=b.genome,
                                 trust=trust, validity_ns=(b.approval["valid_from_ns"], b.approval["valid_until_ns"]))
    signed = tmp_path / "operator-signed"
    bundle.write(signed, b.private.sign(SIGNATURE_DOMAIN + bundle.approval))
    admitted = admit_shadow(b.genome, signed, trust, tmp_path / "receipts",
                            simulation_sha256=simulation_digest(b.cfg), require_probability=True)
    assert admitted["state"] == "SHADOW_ACTIVE" and admitted["n_trials"] == 3
    assert admitted["replay_sha256"] == exporter._digest(run.replay)
    assert admitted["gates"]["verified_abstentions"] == 1

    run.replay.with_name("scenario-trace.jsonl").write_bytes(b"changed")
    with pytest.raises(ValueError, match="differs from its checkpoint"):
        run.run()


@pytest.mark.parametrize("tamper", ["partial_panel", "wrong_abstention_policy", "missing_variant"])
def test_unobserved_or_unpinned_trial_is_recorded_and_blocks_promotion(tmp_path, monkeypatch, tamper):
    run = RunFixture(tmp_path, monkeypatch)
    if tamper == "partial_panel":
        windows = [(w["start"], w["end"]) for w in run.bundle.replay["windows"]]
        monkeypatch.setattr(exporter, "_panel", lambda *args: (windows, False))
    elif tamper == "wrong_abstention_policy":
        (tmp_path / "abstention.json").write_bytes(b"another policy")
    else:
        (tmp_path / "variant-1.json").unlink()
    receipt = run.run()
    assert receipt["status"] == "REJECT_INCOMPLETE_LEDGER"
    ledger_path = run.out / "trials.json"
    ledger = orjson.loads(ledger_path.read_bytes())
    assert len(ledger["trials"]) == 3
    row, = [r for r in ledger["trials"] if r["disposition"] == "ERROR"]
    assert row["returns_c"] is None and "abstention" not in row
    assert promotion.main(["--results", str(run.replay), "--trials", str(ledger_path),
                           "--out", str(tmp_path / "promotion")]) == 2


def test_run_spec_digest_is_required_before_trials_begin(tmp_path, monkeypatch):
    run = RunFixture(tmp_path, monkeypatch)
    args = run.args()
    args[1] = "0" * 64
    with pytest.raises(ValueError, match="independently pinned"):
        exporter.export_run(*args)
    assert not run.out.exists()


def test_v2_export_claims_before_input_and_binds_first_result_and_observations(tmp_path, monkeypatch):
    from dataclasses import asdict
    from doppel import evaluator_v2 as v2
    from doppel.strategy.genome import from_dict
    from doppel.strategy.registry import Registry

    base = tmp_path / "base"
    base.mkdir()
    b = Bundle(base, evaluator_v2=True)
    other = from_dict(b.registry.registration(b.plan["attempts"][1]["genome_id"])["genome"])
    registry = Registry(tmp_path / "registry-v2", now=lambda: b.start - 60,
                        code={"sha": b.commit, "dirty": False})
    protocol = v2.protocol()
    for genome in (b.genome, other):
        registry.register(genome, "fixture", "synthetic v2 exporter", (b.start, b.end), evaluation_protocol=protocol)
    registry.bind_protocol(v2.protocol_binding(), family="fixture")

    observed = exporter._sha(encode([asdict(row) for row in b.observations]))
    fit_sha = exporter._digest(b.freeze / "fit.json")
    claims = tmp_path / "replay-journal"
    claim = claims / b.genome.id / "replay.started.json"
    paths = tmp_path / "synthetic-input"
    paths.write_bytes(b"synthetic input binding")
    input_sha = exporter._digest(paths)
    seen = []
    fail_candidate_preflight = True

    def input_files(*args):
        assert claim.with_name("replay.reserved.json").is_file()
        if "candidate" not in seen:
            assert not claim.exists()
        seen.append("input")
        return {"synthetic-input": paths}
    monkeypatch.setattr(exporter, "git_sha", lambda: {"sha": b.commit, "dirty": False})
    monkeypatch.setattr(exporter, "evaluation_inputs", input_files)
    monkeypatch.setattr(exporter, "fingerprint", lambda *args, **kwargs: (
        input_sha, {"synthetic-input": stamp(paths)},
    ))
    monkeypatch.setattr(exporter, "verify_hours", lambda *args, **kwargs: None)
    rows = b.replay["windows"]
    windows = [(w["start"], w["end"]) for w in rows]
    monkeypatch.setattr(exporter, "_panel", lambda *args, **kwargs: (windows, True))
    def playback(data, lab, reg, *, binding, **proofs):
        is_adapted = reg["genome_id"] == b.genome.id
        binding_fields = {"range": [b.start, b.end], "input_sha256": input_sha, "protocol_unbound": False}
        if is_adapted:
            assert proofs["claim"] == claim and proofs["freeze"] == b.freeze
            if fail_candidate_preflight:
                raise ValueError("candidate snapshot unavailable before read")
            v2.consume_replay_claim(claim, exporter._json(claim.with_name("replay.reserved.json").read_bytes()))
            seen.append("candidate")
            binding_fields.update(pmus_observations_sha256=observed,
                                  pmus_replay_started_sha256=exporter._digest(claim))
        return v2.Replay(windows=rows, observations=b.observations if is_adapted else []), {**protocol, **binding_fields}
    monkeypatch.setattr(v2, "replay_snapshot", playback)
    monkeypatch.setattr(exporter, "verdict", lambda genome, *args, **kwargs: {
        "decision": "PASS" if genome.id == b.genome.id else "CONTINUE", "p_value": 0.01,
    })
    def scenarios(data, lab, genome, start, end, cfg, panel, *, trace, receipt_history):
        assert panel == windows and receipt_history is exporter._v2_receipt_history
        trace({"start": panel[0][0], "filled_qty": 25})
        return b.replay["scenarios"], {"synthetic": True}
    monkeypatch.setattr(exporter, "replay_scenarios", scenarios)

    attempts, registrations = [], []
    run_id = label("v2 exporter run")
    for i, g in enumerate((other, b.genome)):
        path = tmp_path / f"variant-{i}.json"
        variant = write(path, {"i": i})
        subject = label(f"v2 wallet {i}")
        trial = exporter._sha(encode([run_id, g.id, subject, variant]))
        registrations.append({"trial_id": trial, "genome_id": g.id, "subject_id": subject, "variant_id": variant})
        attempt = {"trial_id": trial, "variant": {"path": path.name, "sha256": variant}}
        if g.id == b.genome.id:
            attempt["freeze"] = {"path": "base/freeze", "sha256": fit_sha}
        attempts.append(attempt)
    plan_file, spec_file, out = tmp_path / "plan.json", tmp_path / "spec.json", tmp_path / "export"
    plan_sha = write(plan_file, {**b.plan, "schema": promotion.ABSTENTION_PLAN_SCHEMA,
                                "attempts": registrations, "abstentions": {}})
    spec_sha = write(spec_file, {"schema": exporter.V2_RUN_SCHEMA, "run_id": run_id, "family": "fixture",
                                 "plan_sha256": plan_sha, "commit_sha": b.commit, "scoring_sha256": v2.code_sha256(),
                                 "simulation_sha256": simulation_digest(b.cfg), "forward_range_s": [b.start, b.end],
                                 "panel_trial_id": registrations[1]["trial_id"],
                                 "window_policy_sha256": exporter._sha(encode(exporter.V2_WINDOW_POLICY)),
                                 "scenario_policy_sha256": exporter._sha(encode(exporter.V2_SCENARIO_POLICY)),
                                 "attempts": attempts})
    args = (spec_file, spec_sha, plan_file, plan_sha, tmp_path, None, registry.root, b.commit, out)
    keys = {"public_key": b.private.public_key().public_bytes_raw(), "replay_journal": claims}
    def missing_hour(*args, **kwargs):
        raise ValueError("missing sealed hour")
    monkeypatch.setattr(exporter, "verify_hours", missing_hour)
    with pytest.raises(ValueError, match="missing sealed hour"):
        exporter.export_run(*args, **keys)
    assert not claim.exists()
    monkeypatch.setattr(exporter, "verify_hours", lambda *args, **kwargs: None)
    with pytest.raises(ValueError, match="candidate snapshot unavailable before read"):
        exporter.export_run(*args, **keys)
    assert not claim.exists()
    assert sum(r["kind"] == "result" for r in registry.records()) == 1
    fail_candidate_preflight = False
    receipt = exporter.export_run(*args, **keys)
    assert receipt["status"] == "READY" and receipt["dispositions"]["PASS"] == 1
    recorded = next(row for row in registry.records() if row["kind"] == "result" and row["genome_id"] == b.genome.id)
    assert recorded["binding"] and recorded["verdict"]["evaluation"]["pmus_replay_started_sha256"] == exporter._digest(claim)
    candidate = out / "candidates" / registrations[1]["trial_id"]
    panel = exporter.load_exported_holdout(candidate, candidate)
    assert panel.observations == b.observations
    before = len(seen)
    with pytest.raises(ValueError, match="already complete"):
        exporter.export_run(*args, **keys)
    assert len(seen) == before


def test_evaluator_consumes_claim_at_first_candidate_read(tmp_path, monkeypatch):
    from doppel import evaluator_v2 as v2

    b = Bundle(tmp_path, evaluator_v2=True)
    registration = b.registry.registration(b.genome.id)
    claim = tmp_path / "replay.started.json"
    # The admission fixture already published a synthetic start. Use an isolated
    # evaluator claim directory for this boundary test.
    directory = tmp_path / "evaluator-claim"
    directory.mkdir()
    claim = directory / claim.name
    reserved = {**exporter._json((tmp_path / "replay.started.json").read_bytes()), "schema": v2.REPLAY_RESERVATION}
    claim.with_name("replay.reserved.json").write_bytes(exporter._canon(reserved))
    monkeypatch.setattr(v2.v1, "evaluation_inputs", lambda *args: {})
    monkeypatch.setattr(v2.v1, "fingerprint", lambda *args, **kwargs: ("0" * 64, {}))
    def missing(*args, **kwargs):
        assert not claim.exists()
        raise ValueError("incomplete sealed snapshot")
    monkeypatch.setattr(v2.v1, "verify_hours", missing)
    args = (tmp_path, None, registration)
    kwargs = {"binding": v2.protocol_binding(), "freeze": b.freeze,
              "public_key": b.private.public_key().public_bytes_raw(), "claim": claim}
    with pytest.raises(ValueError, match="incomplete sealed snapshot"):
        v2.replay_snapshot(*args, **kwargs)
    assert not claim.exists()

    monkeypatch.setattr(v2.v1, "verify_hours", lambda *args, **kwargs: None)
    def first_read(*args):
        assert claim.exists()
        raise OSError("candidate read interrupted")
    monkeypatch.setattr(v2, "RefStore", first_read)
    with pytest.raises(OSError, match="candidate read interrupted"):
        v2.replay_snapshot(*args, **kwargs)
    assert exporter._json(claim.read_bytes()) == {**reserved, "schema": v2.REPLAY_CLAIM}
    with pytest.raises(FileExistsError):
        v2.replay_snapshot(*args, **kwargs)
