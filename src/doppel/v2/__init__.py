"""DOPPEL v4 Versioned Evaluator v2 & Genome v2 package.

Kept strictly separate from frozen v1 (`strategy/genome.py` and `twin/engine.py`)
so all 21 preregistered v1 genomes retain exact replay continuity under
`code_sha256() == c2d01f50...` while v2 hybrid / Meta-Oracle genomes run under
`PROTOCOL_VERSION = 2` with their own digest (`code_sha256_v2()`).
"""

from .evaluator_v2 import (
    PROTOCOL_NAME_V2,
    PROTOCOL_VERSION_V2,
    code_sha256_v2,
    evaluate_v2_decision,
    exclusion_v2,
    protocol_v2,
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
    "PROTOCOL_NAME_V2",
    "PROTOCOL_VERSION_V2",
    "SCHEMA_VERSION_V2",
    "FairModelV2",
    "GenomeV2",
    "MakerRuleV2",
    "code_sha256_v2",
    "evaluate_v2_decision",
    "exclusion_v2",
    "from_dict_v2",
    "protocol_v2",
    "to_dict_v2",
    "validate_v2",
]
