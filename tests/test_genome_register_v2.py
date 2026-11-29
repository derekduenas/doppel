from pathlib import Path
from types import SimpleNamespace

import orjson
import pytest

from doppel import evaluator_v2
from doppel.strategy import cli
from doppel.strategy.genome import Genome, MakerRule, Source, Universe, to_dict
from doppel.strategy.registry import Registry
from doppel.twin.cli import code_sha256

H4_CLOSE = 1796083200
FROZEN_SHA = "c2d01f506f6dcb32ab935df3632e500b798bab5444779c910a7a683e0f3d25e4"
WINDOW = ("2026-12-03T00:00:00Z", "2026-12-04T00:00:00Z")


@pytest.fixture
def staged(tmp_path, monkeypatch):
    now = H4_CLOSE + 1
    t = SimpleNamespace(value=now)
    monkeypatch.setattr(cli, "time", SimpleNamespace(time=lambda: t.value, time_ns=lambda: int(t.value * 1e9)))
    reg = Registry(tmp_path, now=lambda: t.value)
    canonical = Path(__file__).resolve().parents[1] / "registry" / "genomes.jsonl"
    reg.path.parent.mkdir()
    reg.path.write_bytes(b"".join(canonical.read_bytes().splitlines(keepends=True)[:25]))
    assert not reg.verify()
    h4 = reg.records()[24]
    assert h4["hash"] == cli.H4_BINDING_SHA256
    genome = Genome(name="post-h4-pmus", universe=Universe(venue="pmus"), mode="maker",
                    source=Source(kind="manual"), maker=MakerRule(), created_tw=0)
    genome_path = tmp_path / "candidate.json"
    genome_path.write_bytes(orjson.dumps(to_dict(genome)))
    args = ["register-v2", "--root", str(tmp_path), "--genome", str(genome_path), "--family", "pmus-v2",
            "--hypothesis", "outperforms the frozen baseline", "--start", WINDOW[0], "--end", WINDOW[1]]
    return reg, h4, genome.id, args, t


def score_h4(reg, h4, *, limit=4, p_source="twin-replay"):
    binding = h4["protocol"]
    for genome_id in h4["genome_ids"][:limit]:
        window = reg.registration(genome_id)["eval_window"]
        span = (window["start_s"], window["end_s"])
        evaluation = {**binding["params"], "code_sha256": binding["code_sha256"],
                      "protocol": {k: binding[k] for k in ("name", "version", "params_sha256")},
                      "range": list(span), "protocol_unbound": False, "input_sha256": "a" * 64}
        reg.record_result(genome_id, {"p_source": p_source, "evaluation": evaluation, "p_value": 0.5}, span)


def test_register_v2_verified_h4_pins_installed_protocol_and_is_idempotent(staged):
    reg, h4, gid, args, _ = staged
    score_h4(reg, h4)
    before = reg.path.read_bytes()
    assert cli.main(args) == 0
    after = reg.path.read_bytes()
    assert after.startswith(before)
    assert len(after.splitlines()) == len(before.splitlines()) + 2
    assert reg.registration(gid)["evaluation_protocol"] == evaluator_v2.protocol()
    assert reg.protocol_binding(gid) == evaluator_v2.protocol_binding()
    assert not reg.verify() and code_sha256() == FROZEN_SHA
    assert cli.main(args) == 0
    assert reg.path.read_bytes() == after


@pytest.mark.parametrize(("limit", "p_source"), [(0, "twin-replay"), (3, "twin-replay"), (4, "imported")])
def test_register_v2_refuses_before_all_binding_h4_scores(staged, capsys, limit, p_source):
    reg, h4, gid, args, _ = staged
    score_h4(reg, h4, limit=limit, p_source=p_source)
    before = reg.path.read_bytes()
    assert cli.main(args) == 2
    assert "canonical frozen H4 scoring results" in capsys.readouterr().err
    assert reg.path.read_bytes() == before and reg.registration(gid) is None


def test_register_v2_cannot_change_a_frozen_family(staged, capsys):
    reg, h4, _, args, _ = staged
    score_h4(reg, h4)
    args[args.index("--family") + 1] = h4["family"]
    before = reg.path.read_bytes()
    assert cli.main(args) == 2
    assert "different evaluation protocol" in capsys.readouterr().err
    assert reg.path.read_bytes() == before


def test_register_v2_resumes_prior_matching_unbound_registration(staged):
    from doppel.strategy.genome import from_dict

    reg, h4, gid, args, _ = staged
    score_h4(reg, h4)
    genome = from_dict(orjson.loads(Path(args[args.index("--genome") + 1]).read_bytes()))
    reg.register(genome, "pmus-v2", "outperforms the frozen baseline", WINDOW,
                 evaluation_protocol=evaluator_v2.protocol())
    before = reg.path.read_bytes()
    assert cli.main(args) == 0
    after = reg.path.read_bytes()
    assert after.startswith(before) and len(after.splitlines()) == len(before.splitlines()) + 1
    assert reg.protocol_binding(gid) == evaluator_v2.protocol_binding()


def test_register_v2_refuses_to_bind_after_the_window_opens(staged, capsys):
    reg, h4, _, args, t = staged
    score_h4(reg, h4)
    t.value = H4_CLOSE + 2 * 86400
    before = reg.path.read_bytes()
    assert cli.main(args) == 2
    assert "before the evaluation window starts" in capsys.readouterr().err
    assert reg.path.read_bytes() == before
