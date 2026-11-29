from dataclasses import asdict, replace
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from doppel.lab import pmus_adaptation as pmus
from doppel.lab.xvenue import API_COEF, API_REBATE, pmus_fee
from doppel.strategy.genome import Condition, Genome, MakerRule, Source, TakerRule, Universe
from doppel.strategy.shadow_admission import AdmissionRejected, AdmissionTrust, _canon, _sha
from doppel.tape.universe import pmus_slug

NS = pmus.NS
DEV = (1_800_000_000, 1_800_006_000)
HOLDOUT = (DEV[1] + 300, DEV[1] + 3900)
TERMS = pmus.VenueTerms(0.01, 1, 2, 275_000_000, "a" * 64, "b" * 64, "c" * 64)
TRIAL = "1" * 64


def intl(mode="maker"):
    return Genome("candidate", Universe("intl_sim"), mode, Source("manual"),
                  maker=MakerRule(size=25.9) if mode == "maker" else None,
                  taker=(TakerRule("up", (Condition("fair_up", ">", 0.6),), 25.9),)
                  if mode == "taker" else (), created_tw=1)


def panel(period, stream, *, flip=False, mid=50.0):
    for i, start in enumerate(range(*period, 300)):
        decision = (start + 5) * NS
        yield pmus.Sample("btc", "5m", start, decision, decision - 1, decision - NS,
                          (start + 300) * NS, stream,
                          {"fair_up": 0.85 if i % 2 else 0.15, "mid_up_c": mid}, (i % 2) ^ flip)


@pytest.fixture
def sealed(tmp_path):
    key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    freeze = tmp_path / "frozen"
    genome = pmus.freeze_candidate(intl(), TERMS, panel(DEV, "clob_btc_5m"),
                                   dev_range=DEV, holdout_range=HOLDOUT, offset_s=5,
                                   features=("fair_up",), destination=freeze, signer=key)
    attempt = {"trial_id": TRIAL, "genome_id": genome.id, "subject_id": "2" * 64, "variant_id": "3" * 64}
    plan = tmp_path / "plan.json"
    plan.write_bytes(_canon({"schema": "doppel.shadow-trial-plan/v2", "family": "pinned",
                             "frozen_ns": (HOLDOUT[0] - 1) * NS, "abstentions": {},
                             "attempts": [attempt, {**attempt, "trial_id": "7" * 64, "genome_id": "8" * 64}]}))
    trust = AdmissionTrust(key.public_key().public_bytes_raw(), tmp_path, "4" * 40, _sha(plan.read_bytes()), ())
    return freeze, trust, plan, genome


def validate(tmp_path, sealed, loader):
    freeze, trust, plan, _ = sealed
    return pmus.validate_holdout(freeze, trust, tmp_path / "attempts", plan_file=plan, family="pinned",
                                 trial_id=TRIAL, read_holdout=loader)


def test_fixed_projection_preserves_strategy_and_uses_recorded_terms():
    src = intl("taker")
    mapped = pmus.adapt_genome(src, TERMS)
    assert mapped.universe.venue == "pmus"
    assert mapped.taker == (replace(src.taker[0], size=25),)
    assert mapped.fair == src.fair and mapped.risk == src.risk and mapped.exit == src.exit
    assert pmus.adapt_genome(intl(), TERMS).maker == replace(intl().maker, size=25)
    start = HOLDOUT[0]
    slug = pmus_slug("btc", "5m", start)
    args = dict(asset="btc", horizon="5m", start_s=start, markets={slug}, quote=0.507,
                quantity=25.9, decision_ns=(start + 5) * NS)
    buy = pmus.project_action(TERMS, side="buy", passive=False, **args)
    sell = pmus.project_action(TERMS, side="sell", passive=True, **args)
    assert (buy.market, buy.price, buy.size, buy.land_ns) == (slug, 0.50, 25, args["decision_ns"] + 275_000_000)
    assert buy.fees_usd["api_live_rebated"] == pmus_fee(0.50, 25, coef=API_COEF, rebate=API_REBATE)
    assert buy.fees_usd["api_live_rebated"] < buy.fees_usd["api_base_0695"] < buy.fees_usd["gateway_0095"]
    assert sell.price == 0.51 and set(sell.fees_usd.values()) == {0}
    assert pmus.project_action(TERMS, side="buy", passive=False, **{**args, "markets": set()}) is None
    with pytest.raises(ValueError, match="below venue minimum"):
        pmus.adapt_genome(src, replace(TERMS, minimum_size=26))
    with pytest.raises(ValueError, match="Layer 5b latency"):
        replace(TERMS, latency_upper_ns=0)


@pytest.mark.parametrize("artifact", ["fit.sig", "probability.json", "genome.json"])
def test_unsigned_or_tampered_freeze_fails_before_holdout(tmp_path, sealed, artifact):
    path = sealed[0] / artifact
    if artifact == "fit.sig":
        path.unlink()
    else:
        path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="unsigned or hash-mismatched"):
        validate(tmp_path, sealed, lambda *_: pytest.fail("holdout opened before verification"))
    assert not (tmp_path / "attempts").exists()


def test_development_only_and_decision_receipt_checks(tmp_path, sealed):
    genome, model, _, _ = pmus._read_freeze(sealed[0], sealed[1].public_key)
    rows = list(panel(HOLDOUT, "pmus_ws_5m"))
    with pytest.raises(ValueError, match="violates the decision clock"):
        pmus.score_probability(model, genome, [replace(rows[0], book_received_ns=rows[0].decision_ns), *rows[1:]],
                               HOLDOUT)
    with pytest.raises(ValueError, match="out of scope"):
        pmus.freeze_candidate(intl(), TERMS, rows, dev_range=DEV, holdout_range=HOLDOUT, offset_s=5,
                              features=("fair_up",), destination=tmp_path / "leaked",
                              signer=Ed25519PrivateKey.generate())


def gate_stub(monkeypatch, sealed, rows, *, reject=False, bad_hash=False):
    freeze, trust, _, genome = sealed
    hashes = {name: _sha((freeze / name).read_bytes()) for name in ("genome.json", "probability.json")}
    observations = _sha(_canon([asdict(row) for row in rows]))
    protocol = {"name": "received-raw-opening", "version": 2, "params_sha256": "c" * 64}
    monkeypatch.setattr(pmus, "_evaluator_v2", lambda: {**protocol, "code_sha256": "a" * 64})

    def verify(candidate, bundle, used_trust, cfg, *, scoring_sha256):
        assert (candidate, used_trust, cfg, scoring_sha256) == (genome, trust, "b" * 64, "a" * 64)
        if reject:
            raise AdmissionRejected("REJECT_GATE_FAILED", "existing gate failed")
        return ({"candidate_trial_id": TRIAL, "files": {**hashes, "trials.json": "e" * 64}}, None,
                {"replay.json": {"verdict": {"evaluation": {"range": list(HOLDOUT), "protocol": protocol,
                    "code_sha256": "a" * 64,
                    "pmus_adaptation_freeze_sha256": _sha((freeze / "fit.json").read_bytes()),
                    "pmus_observations_sha256": "0" * 64 if bad_hash else observations}},
                    "windows": [{"start": row.start_s, "end": row.end_s, "eligible": True} for row in rows]}},
                None, None, None, {"trial_count": 2})

    monkeypatch.setattr(pmus, "_verify_shadow", verify)


@pytest.mark.parametrize("case", ["positive", "negative", "zero"])
def test_one_shot_ci_and_never_refits(tmp_path, monkeypatch, sealed, case):
    rows = list(panel(HOLDOUT, "pmus_ws_5m", flip=case == "negative"))
    gate_stub(monkeypatch, sealed, rows)
    original = (sealed[0] / "probability.json").read_bytes()
    monkeypatch.setattr(pmus, "_fit", lambda *_: pytest.fail("refitting is prohibited"))
    if case == "zero":
        monkeypatch.setattr(pmus, "block_bootstrap_ci", lambda *_, **__: (0.0, 0.2))
    calls = []

    def load(genome, period):
        assert period == HOLDOUT
        assert (tmp_path / "attempts" / genome.id / "started.json").exists()
        calls.append(period)
        return pmus.HeldOutReplay(rows, Path("signed-fixture"), "b" * 64)

    result = validate(tmp_path, sealed, load)
    assert result["status"] == ("MEASURED_PASS" if case == "positive" else "MEASURED_FAIL")
    assert (result["probability"]["ci95"][0] > 0) is (case == "positive")
    assert result["n_trials"] == 2
    assert original == (sealed[0] / "probability.json").read_bytes()
    with pytest.raises(FileExistsError):
        validate(tmp_path, sealed, load)
    assert calls == [HOLDOUT]


@pytest.mark.parametrize("mode", ["existing gate failed", "holdout windows must match"])
def test_happy_scorer_cannot_override_existing_gate_or_replay_binding(tmp_path, monkeypatch, sealed, mode):
    rows = list(panel(HOLDOUT, "pmus_ws_5m"))
    gate_stub(monkeypatch, sealed, rows, reject=mode == "existing gate failed", bad_hash=mode != "existing gate failed")
    with pytest.raises(ValueError, match=mode):
        validate(tmp_path, sealed, lambda *_: pmus.HeldOutReplay(rows, Path("signed-fixture"), "b" * 64))
    with pytest.raises(FileExistsError):
        validate(tmp_path, sealed, lambda *_: pytest.fail("replayed a failed holdout"))


def test_adapted_genome_cannot_use_v1_admission(tmp_path, sealed):
    from doppel.strategy.shadow_admission import admit_shadow

    _, trust, _, genome = sealed
    with pytest.raises(AdmissionRejected, match="requires the v2 admission path"):
        admit_shadow(genome, tmp_path / "v1-bundle", trust, tmp_path / "receipts", simulation_sha256="0" * 64)
    assert not (tmp_path / "receipts").exists()


def test_holdout_observer_ignores_book_at_decision_and_later(sealed):
    from doppel.twin.engine import SimConfig
    from doppel.twin.features import WindowRef
    from doppel.twin.tape import Book, WindowTape

    start, end = HOLDOUT[0], HOLDOUT[0] + 300
    when = (start + 5) * NS
    tape = WindowTape(pmus_slug("btc", "5m", start), "btc", "5m", start, end,
                      source="ws", stream="pmus_ws_5m",
                      books=[Book(when + 1, ((0.65, 2),), ((0.75, 2),)),
                             Book(when, ((0.55, 2),), ((0.65, 2),)),
                             Book(when - 1, ((0.45, 2),), ((0.55, 2),))])
    ref = WindowRef("btc", start, end, None, None)
    def observe():
        return pmus.observe_pmus_window(sealed[3], tape, ref, SimConfig(), offset_s=5,
                                        settlement_received_ns=end * NS + 1, outcome=1)
    row = observe()
    assert (row.features["mid_up_c"], row.book_received_ns, row.reference_cutoff_ns) == (50.0, when - 1, when - NS)
    tape.gaps = [when - 1]
    assert observe() is None


def test_export_reserves_the_signed_freeze_before_reading_holdout(tmp_path, monkeypatch, sealed):
    from doppel import evaluator_v2 as v2
    from doppel.lab import shadow_replay_export as exporter
    from doppel.twin.engine import SimConfig

    freeze, trust, _, genome = sealed
    registry = object()
    monkeypatch.setattr(exporter, "_registration", lambda *args: (
        genome, {}, v2.protocol_binding(), SimConfig(opening="received_raw"),
    ))
    digest = exporter._digest(freeze / "fit.json")
    spec = {"forward_range_s": list(HOLDOUT), "scoring_sha256": v2.code_sha256(), "plan_sha256": trust.plan_sha256}
    plan = {"attempts": [{"trial_id": TRIAL, "genome_id": genome.id}], "abstentions": {}}
    source = {"freeze": {"path": freeze.name, "sha256": digest}}
    journal = tmp_path / "market-replay-journal"
    args = (spec, "a" * 64, tmp_path, registry, [], plan, [source], trust.public_key, journal)
    sources = exporter._reserve_v2(*args)
    claim = sources[genome.id]["claim"]
    assert not claim.exists()
    reserved = pmus._json(claim.with_name("replay.reserved.json").read_bytes())
    assert (reserved["freeze_sha256"], reserved["holdout_range"], reserved["trial_id"]) == (
        digest, list(HOLDOUT), TRIAL,
    )
    assert exporter._reserve_v2(*args) == sources
    claim_hash = v2.consume_replay_claim(claim, reserved)
    assert claim_hash == exporter._digest(claim)
    with pytest.raises(FileExistsError):
        v2.consume_replay_claim(claim, reserved)
    with pytest.raises(ValueError, match="different sealed run"):
        exporter._reserve_v2(spec, "b" * 64, *args[2:])
