from dataclasses import asdict, replace
import hashlib
import os
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import orjson
import pytest

from doppel import cli
from doppel.lab import promotion
from doppel.lab.shadow_bundle import _local_signature, build_shadow_bundle
from doppel.strategy.genome import Condition, Genome, MakerRule, Source, TakerRule, Universe, to_dict
from doppel.strategy.registry import Registry
from doppel.strategy.shadow_admission import (
    COMMON_GATES, MAKER_GATES, AdmissionRejected, AdmissionTrust, FEE_GRID, SIGNATURE_DOMAIN, SIZES,
    _statistics, admit_shadow, simulation_digest,
)
from doppel.twin.engine import SimConfig
from doppel.twin.evaluate import RECEIVED_RAW_OPENING, VERDICT_OPTIONS, protocol, protocol_binding
from doppel.twin.verdict import block_bootstrap_p


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(doc):
    return orjson.dumps(doc, option=orjson.OPT_SORT_KEYS)


def label(s):
    return digest(s.encode())


def write(path, doc):
    raw = encode(doc)
    path.write_bytes(raw)
    return digest(raw)


def _abstention_control():
    control = {"trial_id": label("no-entry trial"), "genome_id": label("no-entry identity"),
               "subject_id": label("control wallet"), "variant_id": label("no-entry variant")}
    return control, label("preregistered fixed no-entry policy")


class Bundle:
    def __init__(self, root, taker=False, maker_kind="maker", offshore_guard=False, *, evaluator_v2=False,
                 execution_assumptions=None):
        self.root = root
        self.bundle = root / "bundle"
        self.bundle.mkdir()
        self.private = Ed25519PrivateKey.generate()
        self.commit = "e" * 40
        self.cfg = SimConfig(opening="received_raw")
        self.evaluator_v2 = evaluator_v2
        self.start = 1700000100
        self.end = self.start + 300 * 48
        clock = [self.start - 60]
        reg = Registry(root / "registry-root", now=lambda: clock[0], code={"sha": self.commit, "dirty": False})
        kwargs = {"taker": (TakerRule(side="up", when=(Condition("edge_buy_up_c", ">", 1),), size=25),),
                  "evidence": {"taker_trigger_source": "fair"}} if taker else {
                      "maker": MakerRule(half_spread_c=1),
                      "evidence": {"archetype": maker_kind, **({"cancel_guard_sources": ["binance"]} if offshore_guard else {})}}
        self.genome = Genome(name="fixture candidate", universe=Universe(venue="pmus"), source=Source(kind="manual"),
                             mode="taker" if taker else "maker", **kwargs)
        if evaluator_v2:
            from doppel.lab.pmus_adaptation import VenueTerms, freeze_candidate

            terms = VenueTerms(0.01, 1, 2, 800_000_000, label("terms"), label("Layer 5"), label("latency"))
            self.freeze = root / "freeze"
            end = self.start - 300
            start = end - 300 * 20
            intl = replace(self.genome, universe=Universe(venue="intl_sim"))
            self.genome = freeze_candidate(intl, terms, _samples(start, end, "clob_btc_5m"), dev_range=(start, end),
                                           holdout_range=(self.start, self.end), offset_s=30,
                                           features=("fair_up",), destination=self.freeze, signer=self.private)
            self.observations = list(_samples(self.start, self.end, "pmus_ws_5m"))
        other = Genome(name="fixture alternative", mode="maker", universe=Universe(venue="pmus"),
                       source=Source(kind="manual"), maker=MakerRule(half_spread_c=1.1))
        identities = [{"trial_id": label(str(i)), "genome_id": g.id, "subject_id": label("wallet"),
                       "variant_id": label(g.name)} for i, g in enumerate((self.genome, other))]
        self.plan = {"schema": "doppel.shadow-trial-plan/v1", "family": "fixture",
                     "frozen_ns": (self.start - 180) * 10**9, "attempts": identities}
        for g in (self.genome, other):
            reg.register(g, "fixture", "held-out fixture", (self.start, self.end))
        bound = protocol_binding(RECEIVED_RAW_OPENING)
        evaluation = protocol(RECEIVED_RAW_OPENING)
        if evaluator_v2:
            from doppel import evaluator_v2 as v2
            from doppel.lab.pmus_adaptation import FIT_SCHEMA
            from doppel.lab.pmus_execution import AdaptedExecution

            bound = v2.protocol_binding()
            self.claim = root / "replay.started.json"
            self.candidate = root / "candidate"
            self.candidate.mkdir()
            observations_sha = write(self.candidate / "probability-observations.json",
                                     [asdict(row) for row in self.observations])
            control, policy = _abstention_control()
            plan_v2 = {**self.plan, "schema": promotion.ABSTENTION_PLAN_SCHEMA,
                       "attempts": [*identities, control], "abstentions": {control["trial_id"]: policy}}
            freeze_sha = digest((self.freeze / "fit.json").read_bytes())
            self.run_spec_sha = label("run spec")
            claim_sha = write(self.claim, {"schema": v2.REPLAY_CLAIM, "genome_id": self.genome.id,
                              "freeze_sha256": freeze_sha, "holdout_range": [self.start, self.end],
                              "evaluator_sha256": bound["code_sha256"], "run_spec_sha256": self.run_spec_sha,
                              "plan_sha256": digest(encode(plan_v2)), "trial_id": identities[0]["trial_id"]})
            evaluation = {**v2.protocol(),
                          "pmus_adaptation_freeze_sha256": freeze_sha, "pmus_action_policy": FIT_SCHEMA,
                          "pmus_observations_sha256": observations_sha,
                          "pmus_probability_sha256": digest((self.freeze / "probability.json").read_bytes()),
                          "pmus_executable_sha256": digest((self.freeze / "genome.json").read_bytes()),
                          "pmus_replay_started_sha256": claim_sha,
                          "pmus_execution_assumptions": (AdaptedExecution.for_genome(self.genome).assumptions()
                                                         if execution_assumptions is None else execution_assumptions)}
        reg.bind_protocol(bound, family="fixture")
        windows = [(i, i + 300) for i in range(self.start, self.end, 300)]
        returns = [4.0 + ((i * 37) % 17 - 8) / 4 for i in range(len(windows))]
        prices = [r - 1 for r in returns]
        p = block_bootstrap_p(returns, VERDICT_OPTIONS["block"], VERDICT_OPTIONS["n_boot"], VERDICT_OPTIONS["seed"])
        assert p is not None
        evaluation = {**evaluation, "range": [self.start, self.end],
                      "input_sha256": label("sealed input"), "protocol_unbound": False}
        verdict = {"decision": "PASS", "p_source": "twin-replay", "p_value": round(p, 6), "evaluation": evaluation}
        clock[0] = self.end + 1
        result = reg.record_result(self.genome.id, verdict, (self.start, self.end))
        self.replay = {"schema": "doppel.shadow-replay/v1", "commit_sha": self.commit, "genome_id": self.genome.id,
                       "verdict": verdict, "windows": [{"slug": str(a), "start": a, "end": b, "eligible": True, "net_c": r}
                                                        for (a, b), r in zip(windows, returns)],
                       "scenarios": [{"fee_tier": name, "coefficient": fee, "size": size,
                                      "execution": "l2_book_walk_vwap", "attempted": 15, "filled": 9, "net_c": 6}
                                     for name, fee in FEE_GRID.items() for size in SIZES]}
        if evaluator_v2:
            self.replay["run_spec_sha256"] = self.run_spec_sha
        plan_sha = digest(encode(self.plan))
        self.trials = {"schema": "doppel.shadow-trial-ledger/v1", "plan_sha256": plan_sha,
                       "windows": windows, "trials": []}
        prev = "0" * 64
        for seq, (identity, values) in enumerate(zip(identities, (returns, prices))):
            row = {**identity, "seq": seq, "previous_sha256": prev, "returns_c": values}
            row["sha256"] = prev = digest(encode(row))
            self.trials["trials"].append(row)
        self.kind = "taker_fair" if taker else maker_kind
        self.gates = {"schema": "doppel.shadow-gates/v2", "genome_id": self.genome.id, "archetype": self.kind,
                      "gates": {name: {"status": "MEASURED_PASS"} for name in COMMON_GATES}}
        self.maker = {"schema": "doppel.shadow-maker/v1", "genome_id": self.genome.id, "archetype": self.kind,
                      "replay_sha256": digest(encode(self.replay)), "input_sha256": evaluation["input_sha256"],
                      "queue": {"model": "pessimistic_l2_fifo", "source_sha256": label("native queue"),
                                "windows": 48, "quote_observations": 100, "known_queue_observations": 95,
                                "fills": 60, "verified_fills": 60, "fill_windows": 48, "feed_gap_windows": 0,
                                "min_trade_coverage": .95, "max_inferred_share": .2, "max_unidentified_share": .1},
                      "markouts": {h: {"value": .1, "observations": 48, "windows": 48,
                                       "source_sha256": label("markout_" + h)} for h in ("2s", "10s")},
                      "stress": {"method": "delayed_cancel", "source_sha256": label("delayed cancel replay"),
                                 "plan_sha256": label("frozen stress plan"), "windows": 48,
                                 "base_cancel_latency_ms": self.cfg.latency_ms, "extra_cancel_latency_ms": 200,
                                 "net_c_per_window": .2, "ci_low_c_per_window": .05}}
        if evaluator_v2:
            self.maker["stress"].update(base_cancel_latency_ms=terms.latency_upper_ns / 1e6, book_depth="full_l2")
        self.offshore = {}
        if taker:
            streams = {"binance": "lead_binance_spot_l2", "hyperliquid": "lead_hyperliquid_l2"}
            for role, stream in streams.items():
                self.offshore[role + ".json"] = {
                    "schema": "doppel.layer5b-source/v1", "role": role, "clock": "local_receive_ns",
                    "segments": [{"stream": stream, "path": f"{stream}/20231114/22.dtape.zst",
                                  "sha256": label(stream), "covered_range_ns": [self.start * 10**9, self.end * 10**9]}]}

        src = self.gates["gates"]
        for name in ("markout_2s", "markout_10s", "paper_replay_slippage"):
            src[name].update(value=0.1, observations=48, source_sha256=label(name))
        src["residual_correlation"].update(values={}, observations=0, source_sha256=label("verified empty roster"))
        na = {"status": "NOT_APPLICABLE_ARCHETYPE"}
        src["taker_timing"] = {"status": "MEASURED_PASS", "trigger_source": "fair"} if taker else dict(na)
        src["offshore_receipts"] = {"status": "MEASURED_PASS"} if taker else dict(na)
        for name in MAKER_GATES:
            src[name] = dict(na) if taker else {"status": "MEASURED_PASS"}
        self.timing = {"schema": "doppel.layer5b-score/v1", "source_kind": "recorded", "status": "MEASURED_PASS",
                       "software_status": "PASS", "plan_sha256": label("timing preregistration"),
                       "forecast_sha256": label("forecast"),
                       "peak_rss_bytes": {"forecast": 10**8, "score": 10**8, "limit": 1_500_000_000, "under_limit": True},
                       "source_receipts_sha256": {k: label(k) for k in ("books", "brti", "binance", "hyperliquid")},
                       "subjects": {
                           f"scripted_{name}_taker": {"status": "PASS", "model_status": "FIT", "trigger_source": name,
                                                       "precision": 1.0, "recall": 1.0, "f1": 1.0, "predicted": 20,
                                                       "truth": 20, "truth_markets": 10, "matched": 20, "zero_leakage": True,
                                                       "median_timing_delta_ns": -100,
                                                       "median_absolute_delta_ns": 100}
                           for name in ("lead", "fair")
                       }}
        self.timing["subjects"]["random_taker_control"] = {
            "status": "ABSTAIN", "model_status": "ABSTAIN", "predicted": 0, "truth": 8, "matched": 0,
            "zero_leakage": True,
        }
        now = time.time_ns()
        self.approval = {"schema": "doppel.shadow-approval/v2", "commit_sha": self.commit, "genome_id": self.genome.id,
                         "archetype": self.kind, "statistics": _statistics(0, [returns, prices]),
                         "scoring_sha256": bound["code_sha256"], "registry_result_sha256": result["hash"],
                         "valid_from_ns": now - 10**9, "valid_until_ns": now + 60 * 10**9, "n_trials": 2,
                         "trial_head_sha256": prev, "candidate_trial_id": identities[0]["trial_id"]}
        st = self.approval["statistics"]
        self.report_statistics = {"dsr": {"dsr": st["dsr"]}, "pbo": {"pbo": st["pbo"]},
                                  "fdr": {"bh_q": st["fdr_q"], "bh_survives": st["bh_survives"]},
                                  "hac": {"t": st["hac_t"], "p_one_sided": st["hac_p"]},
                                  "bootstrap": {"p_one_sided": st["bootstrap_p"]}}
        self.trust = AdmissionTrust(self.private.public_key().public_bytes_raw(), reg.root, self.commit, plan_sha, ())
        self.registry = reg
        self.seal()
        if evaluator_v2:
            self.enable_abstention()
            (self.candidate / "replay.json").write_bytes((self.bundle / "replay.json").read_bytes())

    def enable_abstention(self):
        windows = self.trials["windows"]
        measured = self.trials["trials"]
        measured[0].update(disposition="PASS", reason="candidate reached its preregistered target")
        measured[1].update(disposition="FAIL", reason="alternative missed its preregistered target")
        control, policy = _abstention_control()
        self.plan["attempts"].append(control)
        self.plan.update(schema=promotion.ABSTENTION_PLAN_SCHEMA, abstentions={control["trial_id"]: policy})
        plan_hash = digest(encode(self.plan))
        self.trust = replace(self.trust, plan_sha256=plan_hash)
        self.trials.update(schema=promotion.ABSTENTION_LEDGER_SCHEMA, plan_sha256=plan_hash)
        measured.append({**control, "disposition": "ABSTAIN", "returns_c": [0] * len(windows),
                         "reason": "fixed no-entry policy on a fully observed panel",
                         "abstention": {"schema": promotion.ABSTENTION_PROOF_SCHEMA,
                                        "policy_sha256": policy, "observed_windows": len(windows),
                                        "entry_attempts": 0, "windows_sha256": digest(encode(windows)),
                                        "input_sha256": self.replay["verdict"]["evaluation"]["input_sha256"]}})
        self.replay["trial_id"] = measured[0]["trial_id"]
        measured[0]["replay_sha256"] = digest(encode(self.replay))
        self.approval.update(trial_ledger_schema=promotion.ABSTENTION_LEDGER_SCHEMA, n_trials=len(measured))
        self.approval["statistics"] = _statistics(0, [r["returns_c"] for r in measured], abstentions={2})
        s = self.approval["statistics"]
        self.report_statistics["dsr"]["dsr"] = s["dsr"]
        self.report_statistics["pbo"]["pbo"] = s["pbo"]
        self.report_statistics["fdr"].update(bh_q=s["fdr_q"], bh_survives=s["bh_survives"])
        self.rehash_trials()
        self.seal()

    def rehash_trials(self):
        previous = "0" * 64
        for seq, row in enumerate(self.trials["trials"]):
            row.pop("sha256", None)
            row.update(seq=seq, previous_sha256=previous)
            previous = row["sha256"] = digest(encode(row))
        self.approval["trial_head_sha256"] = previous

    def seal(self):
        src = self.gates["gates"]
        replay_hash = digest(encode(self.replay))
        report = {"sources": {"canonical.json": replay_hash, "trials.json": digest(encode(self.trials))},
                  "trials": {"n_trials": self.approval["n_trials"]},
                  "candidates": [{"input": "canonical.json", "genome": {"id": self.genome.id},
                                  "decision": "PROMOTE", "base_decision": "PASS", "windows": 48,
                                  **self.report_statistics}]}
        if "trial_ledger_schema" in self.approval:
            report["trials"]["ledger_schema"] = self.approval["trial_ledger_schema"]
            report["pbo"] = {"verified_abstentions": self.approval["statistics"]["verified_abstentions"]}
        files = {"genome.json": to_dict(self.genome),
                 "probability.json": {"schema": "doppel.shadow-probability/v1", "genome_id": self.genome.id,
                                      "offset_s": 30, "fit_end_ns": (self.start - 1) * 10**9,
                                      "fit_sha256": label("training"), "weights": {"fair_up": 1}, "intercept": 0},
                 "plan.json": self.plan, "trials.json": self.trials, "replay.json": self.replay,
                 "gates.json": self.gates, "promotion.json": report, **self.offshore}
        if self.evaluator_v2:
            files["probability.json"] = orjson.loads((self.freeze / "probability.json").read_bytes())
        if self.genome.mode == "taker":
            hashes = {role: digest(encode(doc)) for name, doc in self.offshore.items()
                      for role in [name.removesuffix(".json")]}
            self.timing["source_receipts_sha256"].update(hashes)
            src["offshore_receipts"]["sources_sha256"] = hashes
            src["taker_timing"]["source_sha256"] = digest(encode(self.timing))
            forecasts, executions = [], []
            for i, (a, b) in enumerate(self.trials["windows"]):
                ts = (a + 30) * 10**9
                event = {"market_id": str(a), "side": "BUY_UP", "window_ns": [a * 10**9, b * 10**9]}
                forecasts.append({**event, "ts_ns": ts, "latest_input_receipt_ns": ts - 1})
                executions.append({**event, "earliest_ns": ts, "latest_ns": ts + 999999,
                                   "print_receipt_ns": ts + 20_000_000, "clock": "validated_venue_execution",
                                   "execution_id": label(str(i))})
            files["wallet-timing.json"] = {"schema": "doppel.wallet-timing/v1", "genome_id": self.genome.id,
                "subject_id": label("wallet"), "replay_sha256": replay_hash,
                "input_sha256": self.replay["verdict"]["evaluation"]["input_sha256"],
                "plan_sha256": digest(encode(self.plan)), "execution_source_sha256": label("venue prints"),
                "fit_end_ns": (self.start - 1) * 10**9, "forecasts": forecasts, "executions": executions,
                "forecast_sha256": digest(encode(forecasts))}
            files["layer5b.json"] = self.timing
            names = ("markout_2s", "markout_10s", "paper_replay_slippage", "residual_correlation")
            doc = {"schema": "doppel.shadow-taker-measurements/v1", "genome_id": self.genome.id,
                   "replay_sha256": replay_hash,
                   "measurements": {name: {k: v for k, v in src[name].items() if k not in ("status", "source_sha256")}
                                    for name in names}}
            for name in names:
                src[name]["source_sha256"] = digest(encode(doc))
            files["taker-measurements.json"] = doc
        else:
            self.maker["replay_sha256"] = replay_hash
            for name in MAKER_GATES:
                src[name]["source_sha256"] = digest(encode(self.maker))
            files["maker.json"] = self.maker
        self.approval["files"] = {name: write(self.bundle / name, obj) for name, obj in files.items()}
        self.sign()

    def sign(self):
        write(self.bundle / "approval.json", self.approval)
        signature = self.private.sign(SIGNATURE_DOMAIN + encode(self.approval))
        (self.bundle / "approval.sig").write_bytes(signature)

    def admit(self, **kwargs):
        digest_arg = kwargs.pop("simulation_sha256", simulation_digest(self.cfg))
        return admit_shadow(self.genome, self.bundle, kwargs.pop("trust", self.trust), self.root / "admissions",
                            simulation_sha256=digest_arg, evaluator_v2=kwargs.pop("evaluator_v2", self.evaluator_v2))

    def reject(self, code, **kwargs):
        with pytest.raises(AdmissionRejected) as exc:
            self.admit(**kwargs)
        assert exc.value.code == code
        assert not (self.root / "admissions" / self.genome.id / "admission_receipt.json").exists()


def _samples(start, end, stream):
    from doppel.lab.pmus_adaptation import NS, Sample

    for index, sec in enumerate(range(start, end, 300)):
        when = (sec + 30) * NS
        outcome = index % 2
        yield Sample("btc", "5m", sec, when, when - 1, when - NS, (sec + 300) * NS,
                     stream, {"fair_up": 0.85 if outcome else 0.15, "mid_up_c": 50.0}, outcome)


def _sign_pmus_holdout(fixture):
    from doppel.lab.pmus_adaptation import finalize_exported_holdout

    return finalize_exported_holdout(fixture.freeze, fixture.trust, fixture.root / "attempts", bundle=fixture.bundle,
                                     candidate=fixture.candidate, replay_claim=fixture.claim,
                                     family="fixture", trial_id=fixture.approval["candidate_trial_id"],
                                     signer=fixture.private)


def test_v2_admission_uses_the_signed_one_shot_holdout_and_watchdog_policy(tmp_path, monkeypatch):
    from doppel.paper import shadow

    b = Bundle(tmp_path, evaluator_v2=True)
    b.reject("REJECT_NONCANONICAL_REPLAY", evaluator_v2=False)
    original = b.bundle
    bound = build_shadow_bundle(original, original / "replay.json", original / "trials.json", original / "gates.json",
                                genome=b.genome, trust=b.trust, evaluator_v2=True,
                                validity_ns=(b.approval["valid_from_ns"], b.approval["valid_until_ns"]))
    b.bundle = tmp_path / "signed-v2-bundle"
    bound.write(b.bundle, b.private.sign(SIGNATURE_DOMAIN + bound.approval))
    result = _sign_pmus_holdout(b)
    assert result["probability"]["ci95"][0] > 0
    assert result["status"] == "MEASURED_PASS"
    receipt = b.admit()
    assert receipt["state"] == "SHADOW_ACTIVE"
    assert receipt["evaluator_version"] == 2
    assert receipt["pmus_execution_assumptions"] == {"book_depth": "full_l2", "latency_upper_ns": 800_000_000}
    assert receipt["pmus_holdout_sha256"] == digest(encode(result))
    assert receipt["watchdog_policy"]["min_covered_markets"] == 95
    assert receipt["watchdog_policy"]["markets_per_block"] == 100
    assert receipt["watchdog_policy_sha256"] == digest(encode(receipt["watchdog_policy"]))

    tape, journal = tmp_path / "synthetic-tape", tmp_path / "journal"
    (journal / ".shadow-demotions").mkdir(parents=True)
    operator = {"schema": "doppel-shadow-operator/2", "public_key_hex": b.trust.public_key.hex(),
                "plan_sha256": b.trust.plan_sha256, "active_genomes": [], "data_root": str(tape),
                "journal_root": str(journal), "reference_root": None,
                "evaluator_code_sha256": receipt["scoring_sha256"]}
    monkeypatch.setattr(shadow, "RELEASE_ROOT", b.trust.registry_root)
    monkeypatch.setattr(shadow, "_owner_file", lambda path: encode(operator) if path == shadow.APPROVAL
                        else b.trust.commit_sha.encode())
    session = shadow.authorize(b.genome, b.bundle, tape, journal / b.genome.id, None, b.cfg)
    assert session.journal_binding()["pmus_holdout_sha256"] == receipt["pmus_holdout_sha256"]
    assert session.journal_binding()["watchdog_policy_sha256"] == receipt["watchdog_policy_sha256"]
    with pytest.raises(FileExistsError):
        _sign_pmus_holdout(b)


@pytest.mark.parametrize("damage", ["missing", "tampered", "zero-ci", "negative-ci", "other-replay", "other-watchdog"])
def test_v2_admission_refuses_invalid_one_shot_evidence(tmp_path, damage):
    from doppel.lab.pmus_adaptation import HOLDOUT_DOMAIN

    b = Bundle(tmp_path, evaluator_v2=True)
    if damage != "missing":
        result = _sign_pmus_holdout(b)
        path = b.bundle / "holdout.json"
        if damage == "tampered":
            path.write_bytes(path.read_bytes() + b" ")
        else:
            if damage in ("zero-ci", "negative-ci"):
                result["probability"]["ci95"][0] = 0 if damage == "zero-ci" else -0.1
            elif damage == "other-replay":
                result["replay_sha256"] = label("another replay")
            else:
                result["watchdog_policy"]["min_covered_markets"] = 94
            raw = encode(result)
            path.write_bytes(raw)
            (b.bundle / "holdout.sig").write_bytes(b.private.sign(HOLDOUT_DOMAIN + raw))
    b.reject("REJECT_PMUS_HOLDOUT")


@pytest.mark.parametrize(("field", "value"), [("base_cancel_latency_ms", 250), ("book_depth", 10)])
def test_v2_rejects_stress_using_base_simulation_settings(tmp_path, field, value):
    b = Bundle(tmp_path, evaluator_v2=True)
    b.maker["stress"][field] = value
    b.seal()
    b.reject("REJECT_MAKER_EVIDENCE")


@pytest.mark.parametrize("assumptions", [{}, {"book_depth": "full_l2", "latency_upper_ns": 250_000_000}])
def test_v2_rejects_registry_replay_with_wrong_execution_assumptions(tmp_path, assumptions):
    b = Bundle(tmp_path, evaluator_v2=True, execution_assumptions=assumptions)
    b.reject("REJECT_NONCANONICAL_REPLAY")


def test_valid_bundle_issues_immutable_receipt(tmp_path):
    b = Bundle(tmp_path)
    receipt = b.admit()
    assert receipt["state"] == "SHADOW_ACTIVE" and receipt["n_trials"] == 2
    assert receipt["genome_id"] == b.genome.id and receipt["replay_sha256"] == b.approval["files"]["replay.json"]
    assert receipt["receipt_sha256"] == digest(encode({k: v for k, v in receipt.items() if k != "receipt_sha256"}))
    assert receipt["gates"]["dsr"] >= 0.95 and receipt["gates"]["pbo"] < 0.15
    file = tmp_path / "admissions" / b.genome.id / "admission_receipt.json"
    assert orjson.loads(file.read_bytes()) == receipt
    assert b.admit() == receipt
    old = file.read_bytes()
    b.approval["valid_until_ns"] += 10**9
    b.sign()
    with pytest.raises(AdmissionRejected, match="REJECT_RECEIPT_CONFLICT"):
        b.admit()
    assert file.read_bytes() == old


def test_submitted_pass_cannot_fill_missing_or_truncated_ledger(tmp_path):
    b = Bundle(tmp_path)
    (b.bundle / "trials.json").unlink()
    b.reject("REJECT_INCOMPLETE_LEDGER")
    b.trials["trials"].pop()
    b.seal()  # a signed, self-consistent file still lacks a trial pinned before unblinding
    b.reject("REJECT_INCOMPLETE_LEDGER")
    b.approval["n_trials"] = 1
    b.plan["attempts"].pop()
    b.seal()
    b.reject("REJECT_INCOMPLETE_LEDGER")


def test_exact_trial_identity_window_alignment_and_chain_are_required(tmp_path):
    b = Bundle(tmp_path)
    b.trials["windows"][1], b.trials["windows"][2] = b.trials["windows"][2], b.trials["windows"][1]
    b.seal()
    b.reject("REJECT_INCOMPLETE_LEDGER")
    b.trials["windows"][1], b.trials["windows"][2] = b.trials["windows"][2], b.trials["windows"][1]
    b.trials["trials"][1]["sha256"] = label("forged head")
    b.seal()
    b.reject("REJECT_INCOMPLETE_LEDGER")


@pytest.mark.parametrize("status", ["UNMEASURED", "SKIPPED", None, "PASS"])
def test_submitted_pass_does_not_supply_unmeasured_gate(tmp_path, status):
    b = Bundle(tmp_path)
    b.gates["gates"]["markout_2s"]["status"] = status
    b.seal()
    b.reject("REJECT_UNMEASURED_GATE")


def test_replay_digest_and_binding_are_required(tmp_path):
    b = Bundle(tmp_path)
    b.replay["scenarios"][0]["net_c"] = 60
    write(b.bundle / "replay.json", b.replay)
    b.reject("REJECT_NONCANONICAL_REPLAY")
    b.seal()
    b.replay["verdict"]["evaluation"]["protocol_unbound"] = True
    b.seal()
    b.reject("REJECT_NONCANONICAL_REPLAY")


def test_approval_scope_and_full_grid(tmp_path):
    b = Bundle(tmp_path)
    b.reject("REJECT_UNTRUSTED_APPROVAL", trust=replace(b.trust, public_key=Ed25519PrivateKey.generate().public_key().public_bytes_raw()))
    b.reject("REJECT_NONCANONICAL_REPLAY", simulation_sha256=label("not the replay configuration"))
    b.replay["scenarios"].pop()
    b.seal()
    b.reject("REJECT_NONCANONICAL_REPLAY")


def test_synthetic_timing_and_wrong_trigger_fail_closed(tmp_path):
    b = Bundle(tmp_path, taker=True)
    b.gates["gates"]["taker_timing"]["trigger_source"] = "lead"
    b.seal()
    b.reject("REJECT_UNMEASURED_GATE")
    b.gates["gates"]["taker_timing"]["trigger_source"] = "fair"
    b.timing["source_kind"] = "synthetic"
    b.seal()
    b.reject("REJECT_UNMEASURED_GATE")
    b.timing["source_kind"] = "recorded"
    b.seal()
    assert b.admit()["gates"]["taker_timing"]["candidate_trigger_source"] == "fair"


@pytest.mark.parametrize("changes", [
    {"truth_markets": 9},
    {"truth": 19, "predicted": 19, "matched": 19},
    {"precision": 0.85, "recall": 0.85, "f1": 0.85, "matched": 17},
])
def test_timing_pass_label_cannot_override_benchmark_denominators(tmp_path, changes):
    b = Bundle(tmp_path, taker=True)
    b.timing["subjects"]["scripted_lead_taker"].update(changes)
    b.seal()
    b.reject("REJECT_UNMEASURED_GATE")


def test_memory_pass_label_cannot_override_peak_rss_measurement(tmp_path):
    b = Bundle(tmp_path, taker=True)
    b.timing["peak_rss_bytes"]["forecast"] = 1_500_000_000
    b.seal()
    b.reject("REJECT_UNMEASURED_GATE")


def test_active_set_expiry_and_no_short_horizon_edge(tmp_path):
    b = Bundle(tmp_path)
    b.reject("REJECT_UNMEASURED_GATE", trust=replace(b.trust, active_genomes=(label("unmeasured active genome"),)))
    b.gates["gates"]["markout_2s"]["value"] = -0.1
    b.seal()
    b.reject("REJECT_GATE_FAILED")
    b.approval["valid_until_ns"] = 1
    b.sign()
    b.reject("REJECT_UNTRUSTED_APPROVAL")


def test_taker_requires_actual_offshore_receipt_and_exact_benchmark_links(tmp_path):
    b = Bundle(tmp_path, taker=True)
    (b.bundle / "binance.json").unlink()
    b.reject("REJECT_UNMEASURED_GATE")
    b.seal()
    b.timing["source_receipts_sha256"]["binance"] = label("different recorded Binance receipt")
    write(b.bundle / "layer5b.json", b.timing)
    b.approval["files"]["layer5b.json"] = digest(encode(b.timing))
    b.gates["gates"]["taker_timing"]["source_sha256"] = b.approval["files"]["layer5b.json"]
    b.approval["files"]["gates.json"] = write(b.bundle / "gates.json", b.gates)
    b.sign()
    b.reject("REJECT_UNMEASURED_GATE")


def test_maker_guard_requires_offshore_and_structural_twap_uses_maker_gates(tmp_path):
    guarded = tmp_path / "guarded"
    guarded.mkdir()
    Bundle(guarded, offshore_guard=True).reject("REJECT_UNMEASURED_GATE")
    plain = tmp_path / "plain"
    plain.mkdir()
    result = Bundle(plain, maker_kind="structural_twap").admit()
    assert result["archetype"] == "structural_twap"
    assert result["gate_statuses"]["taker_timing"] == "NOT_APPLICABLE_ARCHETYPE"


def test_explicit_failure_and_statistic_tampering_are_rejected(tmp_path):
    b = Bundle(tmp_path)
    b.gates["gates"]["dsr"]["status"] = "MEASURED_FAIL"
    b.seal()
    b.reject("REJECT_GATE_FAILED")
    b.gates["gates"]["dsr"]["status"] = "MEASURED_PASS"
    b.approval["statistics"]["dsr"] -= .01
    b.seal()
    b.reject("REJECT_INCOMPLETE_LEDGER")


@pytest.mark.parametrize("v2", [False, True], ids=["v1", "v2-abstention"])
def test_promotion_cli_to_signed_maker_bundle_to_admission(tmp_path, v2):
    b = Bundle(tmp_path)
    if v2:
        b.enable_abstention()
    results = b.bundle
    report = tmp_path / "promotion"
    replay = results / "replay.json"
    ledger = results / "trials.json"
    # The reporting command consumes the same canonical replay later admitted.
    assert promotion.main(["--results", str(replay), "--trials", str(ledger), "--out", str(report)]) == 0
    (report / "plan.json").write_bytes((results / "plan.json").read_bytes())
    cuts = (b.approval["valid_from_ns"], b.approval["valid_until_ns"])
    product = build_shadow_bundle(report, replay, ledger, results / "gates.json",
                                  genome=b.genome, trust=b.trust, validity_ns=cuts)
    assert product == build_shadow_bundle(report, replay, ledger, results / "gates.json",
                                          genome=b.genome, trust=b.trust, validity_ns=cuts)
    assert product == replace(product, approval=encode(orjson.loads(product.approval)))
    output = tmp_path / "signed"
    genome = tmp_path / "candidate.json"
    write(genome, to_dict(b.genome))
    signature = tmp_path / "test-signature"
    signature.write_bytes(b.private.sign(SIGNATURE_DOMAIN + product.approval))
    signing = tmp_path / "non-root-signing.key"
    signing.touch(mode=0o600)
    signing.write_bytes(b.private.private_bytes_raw())
    if os.getuid() == 0:
        os.chown(signing, 65534, -1)
    with pytest.raises(ValueError, match="root-owned"):
        _local_signature(product, signing)
    assert cli.main(["promote", "bundle", "--promotion-dir", str(report), "--replay-artifact", str(replay),
                     "--trial-ledger", str(ledger), "--gate-results", str(results / "gates.json"), "--genome", str(genome),
                     "--registry-root", str(b.trust.registry_root), "--out", str(output), "--commit-sha", b.commit,
                     "--plan-sha256", b.trust.plan_sha256, "--public-key-hex", b.trust.public_key.hex(),
                     "--valid-from-ns", str(cuts[0]), "--valid-until-ns", str(cuts[1]), "--signature", str(signature)]) == 0
    assert (output / "approval.json").read_bytes() == product.approval
    receipt = admit_shadow(b.genome, output, b.trust, tmp_path / "live-owned-receipt",
                           simulation_sha256=simulation_digest(b.cfg))
    assert receipt["state"] == "SHADOW_ACTIVE"
    assert receipt["archetype"] == "maker" and receipt["n_trials"] == (3 if v2 else 2)
    if v2:
        assert receipt["trial_ledger_schema"] == promotion.ABSTENTION_LEDGER_SCHEMA
        assert receipt["gates"]["verified_abstentions"] == 1
        doc = orjson.loads((report / "promotion.json").read_bytes())
        assert doc["trials"]["padded_with_p1"] == 0
        assert doc["pbo"]["variants"] == 2 and doc["pbo"]["verified_abstentions"] == 1
        assert next(row["p"] for row in doc["family"]["members"]
                    if row["id"] == f"trial:{b.plan['attempts'][2]['trial_id']}") == 1.0
    else:
        assert "trial_ledger_schema" not in receipt and "verified_abstentions" not in receipt["gates"]
    assert receipt["gates"]["maker_queue_fill"]["verified_fills"] == 60
    assert receipt["gate_statuses"]["taker_timing"] == "NOT_APPLICABLE_ARCHETYPE"
    assert not (output / "layer5b.json").exists()


@pytest.mark.parametrize("field,value", [
    ("observed_windows", 47),
    ("entry_attempts", 1),
    ("entry_attempts", False),
    ("policy_sha256", label("unregistered policy")),
    ("windows_sha256", label("shorter coverage panel")),
    ("input_sha256", label("another snapshot")),
])
def test_signed_v2_abstention_must_prove_full_coverage_and_no_entry(tmp_path, field, value):
    b = Bundle(tmp_path)
    b.enable_abstention()
    b.trials["trials"][2]["abstention"][field] = value
    b.rehash_trials()
    b.seal()
    b.reject("REJECT_INCOMPLETE_LEDGER")


def test_v2_ledger_keeps_existing_guards(tmp_path):
    b = Bundle(tmp_path)
    b.enable_abstention()
    b.gates["gates"]["markout_2s"]["status"] = "UNMEASURED"
    b.seal()
    b.reject("REJECT_UNMEASURED_GATE")
    b.gates["gates"]["markout_2s"]["status"] = "MEASURED_PASS"
    b.seal()
    b.replay["scenarios"][0]["net_c"] = 42
    write(b.bundle / "replay.json", b.replay)
    b.reject("REJECT_NONCANONICAL_REPLAY")
    b.seal()  # The new signature cannot replace the exporter-pinned replay for this trial.
    b.reject("REJECT_INCOMPLETE_LEDGER")
    b.trials["trials"].pop()
    b.rehash_trials()
    b.seal()
    b.reject("REJECT_INCOMPLETE_LEDGER")


def test_v2_ledger_requires_signed_version_and_measured_rows(tmp_path):
    b = Bundle(tmp_path)
    b.enable_abstention()
    schema = b.approval.pop("trial_ledger_schema")
    b.sign()
    b.reject("REJECT_INCOMPLETE_LEDGER")
    b.approval["trial_ledger_schema"] = schema
    row = b.trials["trials"][2]
    row["returns_c"][0] = 0.0001
    b.rehash_trials()
    b.seal()
    b.reject("REJECT_INCOMPLETE_LEDGER")
    row.update(disposition="ERROR", returns_c=None)
    row.pop("abstention")
    b.rehash_trials()
    b.seal()
    b.reject("REJECT_INCOMPLETE_LEDGER")


def test_watchdog_admission_requires_a_valid_bound_probability_before_receipt(tmp_path):
    b = Bundle(tmp_path)
    receipt_dir = tmp_path / "active"
    receipt_path = receipt_dir / b.genome.id / "admission_receipt.json"

    def live():
        return admit_shadow(b.genome, b.bundle, b.trust, receipt_dir,
                            simulation_sha256=simulation_digest(b.cfg), require_probability=True)

    del b.approval["files"]["probability.json"]
    b.sign()
    with pytest.raises(AdmissionRejected, match="signed candidate probability"):
        live()
    assert not receipt_path.exists()
    model = {"schema": "doppel.shadow-probability/v1", "genome_id": b.genome.id, "offset_s": 30,
             "fit_end_ns": (b.start - 1) * 10**9, "fit_sha256": label("held development fit"),
             "intercept": 0, "weights": {"realized_y": 1}}
    b.approval["files"]["probability.json"] = write(b.bundle / "probability.json", model)
    b.sign()
    with pytest.raises(AdmissionRejected, match="invalid candidate probability"):
        live()
    assert not receipt_path.exists()
    model["weights"] = {"spread_c": 1}
    digest = write(b.bundle / "probability.json", model)
    b.approval["files"]["probability.json"] = digest
    b.sign()
    actual = live()
    assert actual["probability_sha256"] == digest
    assert actual["replay_start_ns"] == b.start * 10**9
    assert receipt_path.is_file()


@pytest.mark.parametrize("section,field", [
    ("dsr", "dsr"), ("pbo", "pbo"), ("fdr", "bh_q"), ("hac", "t"),
    ("hac", "p_one_sided"), ("bootstrap", "p_one_sided"),
])
def test_signed_report_with_drifting_statistics_is_rejected(tmp_path, section, field):
    b = Bundle(tmp_path)
    b.report_statistics[section][field] += .01
    b.seal()
    b.reject("REJECT_NONCANONICAL_REPLAY")


def test_taker_gate_digests_and_values_bind_the_measurement_artifact(tmp_path):
    b = Bundle(tmp_path, taker=True)
    name = "taker-measurements.json"
    path = b.bundle / name
    measurements = orjson.loads(path.read_bytes())
    path.unlink()
    b.reject("REJECT_UNMEASURED_GATE")
    write(path, measurements)
    b.gates["gates"]["markout_2s"]["value"] += 0.01
    b.approval["files"]["gates.json"] = write(b.bundle / "gates.json", b.gates)
    b.sign()
    b.reject("REJECT_UNMEASURED_GATE")


def test_canonical_report_applies_cross_trial_dsr_penalty(tmp_path):
    g, other = label("candidate"), label("alternative")
    returns = [.55 + ((i * 37) % 17 - 8) / 4 for i in range(48)]
    values = [returns, [r - .7 for r in returns]]
    candidate = {"schema": "doppel.shadow-replay/v1", "genome_id": g,
                 "windows": [{"eligible": True, "start": i, "end": i + 1, "net_c": v}
                             for i, v in enumerate(returns)],
                 "verdict": {"decision": "PASS", "p_value": .01, "evaluation": {"range": [0, 48]}}}
    ledger = {"schema": "doppel.shadow-trial-ledger/v1",
              "trials": [{"trial_id": label(f"trial-{i}"), "genome_id": gid, "returns_c": rows}
                         for i, (gid, rows) in enumerate(zip((g, other), values, strict=True))]}
    replay_path, trials_path, out = tmp_path / "replay", tmp_path / "ledger", tmp_path / "promotion"
    write(replay_path, candidate)
    write(trials_path, ledger)
    assert promotion.main(["--results", str(replay_path), "--trials", str(trials_path), "--out", str(out)]) == 0
    report = orjson.loads((out / "promotion.json").read_bytes())["candidates"][0]
    expected = _statistics(0, values)
    assert promotion.deflated_sharpe(returns, 2)["dsr"] > promotion.DSR_MIN > expected["dsr"]
    assert report["dsr"]["dsr"] == expected["dsr"]
    assert report["decision"] == "HOLD"
