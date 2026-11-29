import hashlib
import math

import orjson
import pytest

from doppel.strategy.genome import Genome, MakerRule, Source, Universe
from doppel.strategy.shadow_probability import SCHEMA, SCHEMA_V2, load_probability, parse_probability


@pytest.fixture
def model_document():
    genome = Genome(name="shadow probability fixture", universe=Universe(venue="pmus"),
                    mode="maker", source=Source(kind="manual"), maker=MakerRule())
    doc = {"schema": SCHEMA_V2, "genome_id": genome.id, "fit_end_ns": 100, "fit_sha256": "a" * 64,
           "intercept": -1, "weights": {"spread_c": 1, "tau_s": .1, "tte_s": -.01}}
    return genome, doc


def test_probability_v2_loads_and_predicts_at_fractional_market_times(tmp_path, model_document):
    genome, doc = model_document
    raw = orjson.dumps(doc, option=orjson.OPT_SORT_KEYS) + b"\n"
    path = tmp_path / "probability.json"
    path.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    model = load_probability(path, digest, genome, before_ns=101)
    assert model.offset_s is None
    inputs = {"spread_c": 1.5, "tau_s": -1, "tte_s": -1}
    assert model.predict_at(inputs, 10.5, 289.5) == pytest.approx(1 / (1 + math.exp(1.345)))
    assert model.predict_at(inputs, 11.5, 288.5) > model.predict_at(inputs, 10.5, 289.5)
    assert inputs == {"spread_c": 1.5, "tau_s": -1, "tte_s": -1}
    assert model.predict_at({}, 10.5, 289.5) is None
    assert model.predict_at(inputs, float("nan"), 289.5) is None
    assert model.predict_at(inputs, 10.5, -1) is None


def test_probability_v1_retains_its_fixed_offset_and_feature_contract(model_document):
    genome, doc = model_document
    doc.update(schema=SCHEMA, offset_s=30)
    with pytest.raises(ValueError, match="supported public features"):
        parse_probability(doc, "b" * 64, genome, before_ns=101)
    doc["weights"] = {"spread_c": .5}
    model = parse_probability(doc, "b" * 64, genome, before_ns=101)
    assert model.offset_s == 30
    inputs = {"spread_c": 2}
    assert model.predict(inputs) == model.predict_at(inputs, 30, 270) == .5
    assert model.predict_at(inputs, 30.5, 269.5) is None
    del doc["offset_s"]
    with pytest.raises(ValueError, match="schema"):
        parse_probability(doc, "b" * 64, genome, before_ns=101)


@pytest.mark.parametrize("invalid", [{"fit_end_ns": 101}, {"offset_s": 300}, {"offset_s": None}])
def test_probability_v2_preserves_fit_and_optional_offset_bounds(model_document, invalid):
    genome, doc = model_document
    with pytest.raises(ValueError, match="fitting receipt or a valid market cutoff"):
        parse_probability({**doc, **invalid}, "b" * 64, genome, before_ns=101)
