"""Pooled verdict for the Layer 5 rerun, exactly as preregistered (evidence/prereg/2026-11-29-layer5-exam-rerun.md).

Usage: python pool_scores.py RERUN_OUT_DIR  (holds <seed>-<subject>/out/scorecard.json)
"""

import json
import sys
from pathlib import Path

SEEDS = (549472, 555836, 563344)
RECOVERABLE = "abcd"
DECOYS = {"e": "random_taker", "f": "hidden_signal"}


def main(root):
    cards = {}
    for s in SEEDS:
        for x in "abcdef":
            p = root / f"{s}-{x}" / "out" / "scorecard.json"
            cards[(s, x)] = json.loads(p.read_text()) if p.exists() else None
    missing = [f"{s}-{x}" for (s, x), c in cards.items() if c is None]
    claims = wrong = 0
    recovered, abstained, per_seed = [], [], {s: {"claims": 0, "wrong": 0, "recovered": 0, "abstained": 0} for s in SEEDS}
    for (s, x), c in cards.items():
        if c is None:
            continue
        t = c["totals"]
        k, w = t["confident_claims"], t["categories"].get("wrongly_confident", 0)
        claims, wrong = claims + k, wrong + w
        per_seed[s]["claims"] += k
        per_seed[s]["wrong"] += w
        cells = next(iter(c["cells"].values()))
        if x in RECOVERABLE:
            ok = (cells["price_reference"]["category"] == "correct" and cells["ladder"]["category"] == "correct"
                  and all(v.get("category") != "wrongly_confident" for v in cells.values() if isinstance(v, dict)))
            if ok:
                recovered.append(f"{s}-{x}")
                per_seed[s]["recovered"] += 1
        else:
            hd = c["hidden_and_decoy"][DECOYS[x]]
            if hd["confident_but_wrong_rule"] is False and hd.get("rulefit_says_explained") is not True:
                abstained.append(f"{s}-{x}")
                per_seed[s]["abstained"] += 1
    precision = None if claims == 0 else 1 - wrong / claims
    n_rec, n_dec = len(SEEDS) * len(RECOVERABLE), len(SEEDS) * len(DECOYS)
    t1 = precision is not None and precision >= 0.90
    t2 = len(recovered) >= 8
    t3 = len(abstained) == n_dec
    verdict = "PASS" if (t1 and t2 and t3 and not missing) else "FAIL"
    out = {"verdict": verdict, "missing_scorecards": missing,
           "t1_precision": {"value": precision, "claims": claims, "wrongly_confident": wrong, "pass": t1},
           "t2_recovery": {"recovered": recovered, "of": n_rec, "need": 8, "pass": t2},
           "t3_abstention": {"abstained": abstained, "of": n_dec, "pass": t3},
           "t4_taker_timing": "n/a by design (no recoverable taker subject)", "per_seed": per_seed}
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
