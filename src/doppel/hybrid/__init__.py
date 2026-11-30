"""Hybrid (maker + taker) genome schema v2 and a decision sketch. Research code, not wired anywhere.

Renamed from ``doppel.v2`` (audit H4): it is not the preregistered evaluator v2.

Kept strictly separate from frozen v1 (`strategy/genome.py` and `twin/engine.py`)
so all 21 preregistered v1 genomes retain exact replay continuity under
`code_sha256() == c2d01f50...` while v2 hybrid / Meta-Oracle genomes run under
`PROTOCOL_VERSION = 2` with their own digest (`code_sha256_v2()`).
"""

from .decision import (
    PROTOCOL_NAME,
    PROTOCOL_VERSION,
    code_sha256_hybrid,
    evaluate_v2_decision,
    exclusion_v2,
    protocol_sketch,
)
from .genome_v2 import (
    SCHEMA_VERSION_V2,
    FairModelV2,
    GenomeV2,
    MakerRuleV2,
    from_dict_v2,
    to_dict_v2,
    validate_v2,
)

__all__ = [
    "PROTOCOL_NAME",
    "PROTOCOL_VERSION",
    "SCHEMA_VERSION_V2",
    "FairModelV2",
    "GenomeV2",
    "MakerRuleV2",
    "code_sha256_hybrid",
    "evaluate_v2_decision",
    "exclusion_v2",
    "from_dict_v2",
    "protocol_sketch",
    "to_dict_v2",
    "validate_v2",
]
